"""Run a research brief directly or manage a local queue of research projects."""

import argparse
import fcntl
import json
import signal
import sqlite3
import subprocess
import sys
from collections.abc import Callable, Iterator
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from contextlib import ExitStack, closing, contextmanager
from dataclasses import replace
from pathlib import Path
from time import sleep, time
from uuid import uuid4

from agents import decide
from evidence import refresh, supported, transcript
from runner import Limits, cleanup, execute, freeze, publish, remove_session

Agent = Callable[[str, str, Path], dict[str, str]]
Runner = Callable[[Path], tuple[int, str]]
ERRORS = (OSError, ValueError, RuntimeError, sqlite3.Error, subprocess.SubprocessError)
QUEUE = Path(".lab/projects")


@contextmanager
def database(root: Path) -> Iterator[sqlite3.Connection]:
    with closing(sqlite3.connect(root / "state.db")) as db:
        db.row_factory = sqlite3.Row
        yield db


def prepare(root: Path, brief: str, limit: int, *, new: bool = False, limits: Limits | None = None) -> None:
    if not brief.strip() or limit < 1:
        raise ValueError("provide a nonempty idea and a positive total turn limit")
    root.mkdir(parents=True, exist_ok=not new, mode=0o700)
    if (root / "submitted").exists():
        raise ValueError("use resume for queued projects")
    with (root / "lock").open("a") as lock, database(root) as db, db:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        idea = root / "idea.md"
        if idea.exists() and idea.read_text() != brief:
            raise ValueError("idea changed, use a new project directory")
        if not idea.exists():
            publish(idea, brief)
        if limits or not (root / "resources.json").exists():
            (limits or Limits()).save(root)
        db.execute(
            "CREATE TABLE IF NOT EXISTS turns (id INTEGER PRIMARY KEY, role TEXT, action TEXT, "
            "note TEXT, code TEXT, status INTEGER, output TEXT)"
        )
        db.execute(
            "CREATE TABLE IF NOT EXISTS project (id INTEGER PRIMARY KEY CHECK(id=1), state TEXT, budget INTEGER, "
            "job TEXT, cancel INTEGER DEFAULT 0, cleanup INTEGER, error TEXT DEFAULT '')"
        )
        db.execute("CREATE TABLE IF NOT EXISTS guidance (id INTEGER PRIMARY KEY, after_turn INTEGER, note TEXT)")
        last = latest(db)
        state = "closed" if last and last["action"] == "accept" else "active"
        db.execute("INSERT OR IGNORE INTO project(id,state,budget) VALUES(1,?,?)", (state, limit))
        db.execute("UPDATE project SET budget=?", (limit,))
        db.execute("UPDATE project SET state='active',error='' WHERE state!='closed'")
    if new:
        (root / "submitted").touch()


def latest(db: sqlite3.Connection) -> sqlite3.Row | None:
    row: sqlite3.Row | None = db.execute("SELECT * FROM turns ORDER BY id DESC LIMIT 1").fetchone()
    return row


def project(db: sqlite3.Connection) -> sqlite3.Row:
    row: sqlite3.Row | None = db.execute("SELECT * FROM project").fetchone()
    if row is None:
        raise RuntimeError("missing project settings")
    return row


def recover(db: sqlite3.Connection, root: Path) -> None:
    for name in ("work", "env", "library"):
        (root / name).mkdir(exist_ok=True)
    row = latest(db)
    if row and row["action"] == "calling":
        remove_session(root / f"run-{row['id']}")
    with db:
        db.execute("CREATE TABLE IF NOT EXISTS notebook (turn INTEGER PRIMARY KEY,body TEXT)")
        db.execute("UPDATE turns SET action='interrupted', note='Session interrupted' WHERE action='calling'")
        db.execute("CREATE TABLE IF NOT EXISTS failures (turn INTEGER, recorded TEXT, message TEXT)")
        db.execute("""UPDATE project SET state='paused' WHERE state='closed'
                    AND (SELECT action FROM turns ORDER BY id DESC LIMIT 1)='park'""")
    refresh(db, root)


def model(db: sqlite3.Connection, root: Path, agent: Agent) -> None:
    with db:
        db.execute("BEGIN IMMEDIATE")
        info = project(db)
        last = latest(db)
        if info["state"] != "active" or (last and last["id"] >= info["budget"]):
            return
        previous = db.execute(
            "SELECT id,action FROM turns WHERE action!='interrupted' ORDER BY id DESC LIMIT 1"
        ).fetchone()
        revision, guided = db.execute("SELECT count(*),max(after_turn) FROM guidance").fetchone()
        reviewing = previous and previous["action"] == "review" and (guided or 0) < previous["id"]
        role = "review" if reviewing else "research"
        turn = db.execute("INSERT INTO turns(role,action,note) VALUES(?,'calling','')", (role,)).lastrowid
    folder = root / f"run-{turn}"
    folder.mkdir()
    assert turn is not None
    reply = agent(role, transcript(db, root, turn), folder)
    publish(folder / "action.json", json.dumps(reply, ensure_ascii=False, indent=2))
    action, note, command = reply["action"], reply["note"], reply["command"]
    job = None
    if action in {"accept", "review"} and not supported(db, reply.get("references", "")):
        action = "revise" if role == "review" else "retry"
        note = "Cite successful experiments (run-N). Prior reviewer revisions are optional. See /library/index.md."
    if action == "experiment":
        if len(command.encode()) > 45000 or "\0" in command:
            action, note, command = "retry", "Use a short Bash entry point in /work.", ""
        else:
            job = f"lab-{uuid4().hex}"
            freeze(folder, command)
            publish(folder / "job.txt", job)
            action = "queued"
    with db:
        db.execute("BEGIN IMMEDIATE")
        if db.execute("SELECT count(*) FROM guidance").fetchone()[0] != revision:
            action, job = "superseded", None
            note = "New guidance received during session. Reconsider before acting. Original note: " + note
        elif role == "research" and (body := reply.get("memory", "").strip()):
            db.execute("INSERT INTO notebook VALUES (?,?)", (turn, body))
        db.execute("UPDATE turns SET action=?,note=?,code=? WHERE id=?", (action, note, command, turn))
        db.execute("UPDATE project SET job=?,cancel=0", (job,))
        if action == "accept":
            db.execute("UPDATE project SET state='closed'")
        elif action == "park":
            db.execute("UPDATE project SET state='paused'")
    print(root.name, turn, role, action, note, flush=True)


def experiment(db: sqlite3.Connection, root: Path, runner: Runner | None) -> None:
    with db:
        db.execute("BEGIN IMMEDIATE")
        info = project(db)
        row = latest(db)
        assert row is not None
        if row["action"] == "queued" and info["state"] != "active" and not info["cancel"]:
            return
        turn = row["id"]
        db.execute("UPDATE turns SET action='running' WHERE id=?", (turn,))
    folder = root / f"run-{turn}"
    archive = root / "library" / folder.name
    if (folder / "job.txt").read_text() != info["job"] or (archive / "command.sh").read_text() != row["code"]:
        raise RuntimeError("Job files changed after submission")
    if runner is None:
        status, output = execute(folder, lambda: bool(project(db)["cancel"]))
    else:
        status, output = runner(folder)
    with db:
        db.execute("BEGIN IMMEDIATE")
        if project(db)["cancel"]:
            status = 130
            if not output.endswith("Cancelled"):
                output += "\nCancelled"
        publish(folder / "output.txt", output)
        publish(archive / "output.txt", output)
        publish(archive / "exit.txt", str(status))
        if (folder / "state.json").exists():
            publish(archive / "state.json", (folder / "state.json").read_bytes())
        db.execute("UPDATE turns SET action='experiment',status=?,output=? WHERE id=?", (status, output, turn))
        db.execute("UPDATE project SET job=NULL, cancel=0, cleanup=?,error=''", (turn,))
    print(root.name, turn, "exit", status, flush=True)


def step(root: Path, task: str, agent: Agent, runner: Runner | None) -> None:
    with database(root) as db:
        try:
            if task == "model":
                model(db, root, agent)
            elif task == "job":
                experiment(db, root, runner)
            else:
                cleanup(root / f"run-{project(db)['cleanup']}")
                with db:
                    db.execute("UPDATE project SET cleanup=NULL")
        except ERRORS as exc:
            message = f"{type(exc).__name__}: {exc}"
            with db:
                db.execute("INSERT INTO failures SELECT max(id),datetime('now'),? FROM turns", (message,))
                row = latest(db)
                retrying = row and row["action"] == "running" and (root / f"run-{row['id']}/container.txt").exists()
                if retrying:
                    db.execute("UPDATE project SET error=?", (message,))
                else:
                    db.execute("UPDATE project SET state='paused', error=?", (message,))
                db.execute("UPDATE turns SET action='interrupted',note=? WHERE action='calling'", (message,))
            print(root, message, file=sys.stderr, flush=True)
        if task != "cleanup":
            refresh(db, root)


def pending(root: Path, db: sqlite3.Connection) -> str | None:
    info = project(db)
    row = db.execute("SELECT id,action FROM turns ORDER BY id DESC LIMIT 1").fetchone()
    if info["error"]:
        if row and row["action"] == "running":
            folder = root / f"run-{row['id']}"
            marker = folder / "container.txt"
            if marker.exists():
                first, last = db.execute(
                    "SELECT unixepoch(min(recorded)),unixepoch(max(recorded)) FROM failures WHERE turn=?", (row["id"],)
                ).fetchone()
                # Reconcile in-flight jobs even while paused. A failed lookup must not reserve a
                # slot forever. The in-container watchdog bounds execution without the controller.
                now = time()
                if not last or now - last >= 15:
                    if first and now - first > Limits.load(root / "library" / folder.name).seconds + 60:
                        return None
                    return "recover"
                return "reserved"
        return None
    if info["cleanup"]:
        return "cleanup"
    if row and row["action"] == "running":
        return "recover"
    if row and info["cancel"]:
        return "job"
    if info["state"] != "active":
        return None
    if row and row["action"] == "queued":
        return "job"
    if row and row["id"] >= info["budget"]:
        return None
    return "model"


def schedule(
    directory: Path,
    *,
    single: bool = False,
    watch: bool = False,
    models: int = 1,
    jobs: int = 1,
    agent: Agent = decide,
    runner: Runner | None = None,
) -> None:
    stopping = False

    def stop(_signum: int, _frame: object) -> None:
        nonlocal stopping
        stopping = True

    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    with ExitStack() as stack:
        if watch:
            for sig in (signal.SIGTERM, signal.SIGINT):
                stack.callback(signal.signal, sig, signal.signal(sig, stop))
        owner = stack.enter_context((directory / ("lock" if single else "worker.lock")).open("a"))
        fcntl.flock(owner, fcntl.LOCK_EX | fcntl.LOCK_NB)
        pool = stack.enter_context(ThreadPoolExecutor(models + jobs))
        active: dict[Path, tuple[str, Future[None]]] = {}
        # Dispatch moves a project to the end. Closed projects need no open handles.
        projects: dict[Path, bool] = {}
        retired: set[Path] = set()
        errors: dict[Path, str] = {}
        while not stopping:
            slots = {"model": models, "job": jobs}
            tasks: dict[Path, str] = {}
            reconciling = False
            for root in [directory] if single else sorted(p.parent for p in directory.glob("*/submitted")):
                if root not in retired:
                    projects.setdefault(root, False)
            for root in list(projects):
                try:
                    if root in active:
                        kind, future = active[root]
                        if not future.done():
                            slots[kind] -= 1
                            continue
                        del active[root]
                        future.result()
                    with database(root) as db:
                        if not projects[root]:
                            recover(db, root)
                            projects[root] = True
                        info = project(db)
                        task = pending(root, db)
                    if info["error"]:
                        errors[root] = info["error"]
                    else:
                        errors.pop(root, None)
                    if task == "reserved":
                        reconciling = True
                        slots["job"] -= 1
                    elif task:
                        tasks[root] = task
                    elif info["state"] == "closed":
                        retired.add(root)
                        del projects[root]
                except ERRORS as exc:
                    retired.add(root)
                    del projects[root]
                    errors[root] = str(exc)
                    print(root, exc, file=sys.stderr, flush=True)
            # Account for all live containers before dispatching fresh work.
            for root, task in sorted(tasks.items(), key=lambda item: item[1] != "recover"):
                kind = "model" if task == "model" else "job"
                if slots[kind] > 0 or task == "recover":
                    slots[kind] -= 1
                    if task == "recover":
                        task = "job"
                    active[root] = kind, pool.submit(step, root, task, agent, runner)
                    projects[root] = projects.pop(root)
            if not active and not watch and not reconciling:
                if errors:
                    raise RuntimeError("\n".join(f"{root}: {error}" for root, error in errors.items()))
                break
            if active:
                wait([future for _, future in active.values()], timeout=1, return_when=FIRST_COMPLETED)
            else:
                sleep(1)
        for _, future in active.values():
            future.result()


def run(
    root: Path,
    brief: str,
    limit: int,
    agent: Agent = decide,
    runner: Runner | None = None,
    *,
    limits: Limits | None = None,
) -> None:
    prepare(root, brief, limit, limits=limits)
    schedule(root, single=True, agent=agent, runner=runner)


def control(root: Path, command: str, args: argparse.Namespace) -> None:
    if not (root / "submitted").is_file():
        raise ValueError(f"unknown project: {root}")
    with database(root) as db, db:
        if command != "status":
            db.execute("BEGIN IMMEDIATE")
        info = project(db)
        row = latest(db)
        turn = row["id"] if row else 0
        if command == "pause":
            db.execute("UPDATE project SET state='paused' WHERE state='active'")
        elif command == "resume":
            if info["state"] == "closed":
                raise ValueError("project is closed")
            if args.turns:
                if args.turns < info["budget"]:
                    raise ValueError("cannot reduce the total budget")
                db.execute("UPDATE project SET budget=?", (args.turns,))
            configure(root, args).save(root)
            db.execute("UPDATE project SET state='active',error=''")
        elif command == "guide":
            if info["state"] == "closed":
                raise ValueError("project already accepted")
            if not args.note.strip() or len(args.note) > 2000:
                raise ValueError("provide 1-2000 characters")
            db.execute("INSERT INTO guidance(after_turn,note) VALUES(?,?)", (turn, args.note))
        elif command == "cancel":
            if info["job"] != args.job:
                raise ValueError("job no longer current")
            db.execute("UPDATE project SET cancel=1,error=''")
        info = project(db)
        print(
            root.name,
            info["state"],
            f"{turn}/{info['budget']}",
            row["action"] if row else "new",
            "budget exhausted"
            if info["state"] == "active"
            and turn >= info["budget"]
            and not info["job"]
            and row
            and row["action"] != "calling"
            else "",
            info["job"] or "",
            info["error"] or "",
        )


def positive(value: str) -> int:
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError("must be positive")
    return number


def resource_flags(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--cpus", type=float)
    parser.add_argument("--memory", type=positive, help="MiB per container")
    parser.add_argument("--disk", type=positive, help="project MiB")
    parser.add_argument("--seconds", type=positive, help="job duration")
    parser.add_argument("--session", type=positive, help="model session seconds")
    parser.add_argument("--image", help="local research image")


def configure(root: Path, args: argparse.Namespace) -> Limits:
    current = Limits.load(root)
    changes = {k: v for k, v in vars(args).items() if k in vars(current) and v is not None}
    limits = replace(current, **changes)
    if not 0 < limits.cpus < float("inf"):
        raise ValueError("cpus must be positive and finite")
    return limits


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command")
    for command in ("run", "submit"):
        sub = commands.add_parser(command)
        sub.add_argument("idea", type=Path)
        resource_flags(sub)
        sub.add_argument("--turns", type=positive, default=10, help="total model turn cap")
        if command == "run":
            sub.add_argument("--project", type=Path)
        else:
            sub.add_argument("--name")
    work = commands.add_parser("work", help="watch the project queue and run eligible work")
    work.add_argument("--models", type=positive, default=1)
    work.add_argument("--jobs", type=positive, default=1)
    work.add_argument("--drain", action="store_true", help="exit when idle")
    for command in ("status", "pause", "resume", "guide", "cancel"):
        sub = commands.add_parser(command)
        sub.add_argument("name", nargs="?" if command == "status" else None)
        if command == "resume":
            resource_flags(sub)
            sub.add_argument("--turns", type=positive)
        if command == "guide":
            sub.add_argument("note")
        if command == "cancel":
            sub.add_argument("job")
    argv = sys.argv[1:]
    if argv and argv[0] not in {"-h", "--help"} and argv[0] not in commands.choices:
        argv.insert(0, "run")
    args = parser.parse_args(argv)
    try:
        if not args.command:
            parser.print_help()
        elif args.command == "run":
            root = args.project or Path(".lab") / args.idea.stem
            run(root, args.idea.read_text(), args.turns, limits=configure(root, args))
        elif args.command == "work":
            schedule(QUEUE, watch=not args.drain, models=args.models, jobs=args.jobs)
        elif args.command == "status" and not args.name:
            for path in sorted(QUEUE.glob("*/submitted")):
                try:
                    control(path.parent, "status", args)
                except ERRORS as exc:
                    print(path.parent.name, "unavailable", exc, file=sys.stderr)
        else:
            name = args.name or (args.idea.stem if args.command == "submit" else "")
            if not name or name in {".", ".."} or Path(name).name != name:
                raise ValueError("provide a project name without path separators")
            if args.command == "submit":
                prepare(QUEUE / name, args.idea.read_text(), args.turns, new=True, limits=configure(QUEUE / name, args))
            else:
                control(QUEUE / name, args.command, args)
    except ERRORS as exc:
        parser.exit(1, f"lab: {exc}\n")


if __name__ == "__main__":
    main()
