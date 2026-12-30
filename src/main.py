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
from pathlib import Path
from time import sleep
from uuid import uuid4

from agents import decide
from evidence import ready, transcript
from runner import cleanup, execute, publish

Agent = Callable[[str, str, Path], dict[str, str]]
Runner = Callable[[Path], tuple[int, str]]
ERRORS = (OSError, ValueError, RuntimeError, sqlite3.Error, subprocess.SubprocessError)
QUEUE = Path(".lab/projects")


@contextmanager
def database(root: Path) -> Iterator[sqlite3.Connection]:
    with closing(sqlite3.connect(root / "state.db")) as db:
        db.row_factory = sqlite3.Row
        yield db


def prepare(root: Path, brief: str, limit: int, *, new: bool = False) -> None:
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
        state = "closed" if last and last["action"] in {"accept", "park"} else "active"
        db.execute("INSERT OR IGNORE INTO project(id,state,budget) VALUES(1,?,?)", (state, limit))
        db.execute("UPDATE project SET budget=?", (limit,))
        db.execute("UPDATE project SET state='active',error='' WHERE state='paused'")
    if new:
        (root / "submitted").touch()


def latest(db: sqlite3.Connection) -> sqlite3.Row | None:
    row: sqlite3.Row | None = db.execute("SELECT * FROM turns ORDER BY id DESC LIMIT 1").fetchone()
    return row


def project(db: sqlite3.Connection) -> sqlite3.Row:
    row: sqlite3.Row = db.execute("SELECT * FROM project").fetchone()
    return row


def report(db: sqlite3.Connection, root: Path) -> None:
    parts = []
    for row in db.execute("SELECT id,role,action,note,status FROM turns ORDER BY id"):
        turn = row["id"]
        title = f"## run-{turn} · {row['role']} · {row['action']}"
        if row["status"] is not None:
            title += f" · exit {row['status']} · [code](run-{turn}/experiment.py) · [output](run-{turn}/output.txt)"
        parts.append(f"{title}\n\n{row['note']}")
    publish(root / "report.md", "\n\n".join(parts) + "\n")


def recover(db: sqlite3.Connection, root: Path) -> None:
    with db:
        db.execute("UPDATE turns SET action='interrupted', note='Session interrupted' WHERE action='calling'")
    report(db, root)


def model(db: sqlite3.Connection, root: Path, agent: Agent) -> None:
    with db:
        db.execute("BEGIN IMMEDIATE")
        info = project(db)
        last = latest(db)
        if info["state"] != "active" or (last and last["id"] >= info["budget"]):
            return
        previous = db.execute(
            "SELECT action FROM turns WHERE action!='interrupted' ORDER BY id DESC LIMIT 1"
        ).fetchone()
        role = "review" if previous and previous["action"] == "review" else "research"
        rows = db.execute("SELECT * FROM turns ORDER BY id DESC LIMIT 64").fetchall()[::-1]
        guidance = db.execute("SELECT note FROM guidance ORDER BY id DESC LIMIT 10").fetchall()
        turn = db.execute("INSERT INTO turns(role,action,note) VALUES(?,'calling','')", (role,)).lastrowid
    folder = root / f"run-{turn}"
    folder.mkdir()
    brief = (root / "idea.md").read_text()
    prompt, evidence = transcript(brief, rows, "\n".join(g["note"] for g in reversed(guidance)))
    reply = agent(role, prompt, folder)
    publish(folder / "action.json", json.dumps(reply, ensure_ascii=False, indent=2))
    action, note, code = reply["action"], reply["note"], reply["code"]
    job = None
    if action == "accept" and len(evidence) < 2:
        action, note = "revise", "Insufficient complete evidence in review context. Rerun concisely."
    if action == "experiment":
        if len(code.encode()) > 45000 or "\0" in code:
            action, note = "retry", "Provide a valid script under 45000 UTF-8 bytes."
            code = ""
        else:
            job = f"lab-{uuid4().hex}"
            publish(folder / "experiment.py", code)
            publish(folder / "job.txt", job)
            action = "queued"
    elif action == "review" and not ready(rows, evidence):
        action, note = "retry", "Need a successful follow-up and two distinct scripts with complete, concise output."
    with db:
        db.execute("UPDATE turns SET action=?,note=?,code=? WHERE id=?", (action, note, code, turn))
        db.execute("UPDATE project SET job=?,cancel=0", (job,))
        if action in {"accept", "park"}:
            db.execute("UPDATE project SET state='closed'")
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
    if (folder / "job.txt").read_text() != info["job"] or (folder / "experiment.py").read_text() != row["code"]:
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
        db.execute("UPDATE turns SET action='experiment',status=?,output=? WHERE id=?", (status, output, turn))
        db.execute("UPDATE project SET job=NULL, cancel=0, cleanup=?", (turn,))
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
                db.execute("UPDATE project SET state='paused', error=?", (message,))
                db.execute("UPDATE turns SET action='interrupted',note=? WHERE action='calling'", (message,))
            print(root, message, file=sys.stderr, flush=True)
        if task != "cleanup":
            report(db, root)


def pending(db: sqlite3.Connection) -> str | None:
    info = project(db)
    if info["error"]:
        return None
    if info["cleanup"]:
        return "cleanup"
    row = db.execute("SELECT id,action FROM turns ORDER BY id DESC LIMIT 1").fetchone()
    if row and (row["action"] == "running" or info["cancel"]):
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
        if not single:
            owner = stack.enter_context((directory / "worker.lock").open("a"))
            fcntl.flock(owner, fcntl.LOCK_EX | fcntl.LOCK_NB)
        pool = stack.enter_context(ThreadPoolExecutor(models + jobs))
        active: dict[Path, tuple[str, Future[None]]] = {}
        projects: dict[Path, sqlite3.Connection] = {}
        while not stopping:
            for root, (_, future) in list(active.items()):
                if future.done():
                    del active[root]
                    future.result()
            for root in [directory] if single else sorted(p.parent for p in directory.glob("*/submitted")):
                if root not in projects:
                    lock = stack.enter_context((root / "lock").open("a"))
                    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    projects[root] = stack.enter_context(database(root))
                    recover(projects[root], root)
            slots = {"model": models, "job": jobs}
            for kind, _ in active.values():
                slots[kind] -= 1
            for root, db in list(projects.items()):
                if root in active:
                    continue
                task = pending(db)
                if task is None:
                    continue
                kind = "model" if task == "model" else "job"
                if slots[kind] > 0:
                    slots[kind] -= 1
                    active[root] = kind, pool.submit(step, root, task, agent, runner)
                    projects[root] = projects.pop(root)
            if not active and not watch:
                for root, db in projects.items():
                    if error := project(db)["error"]:
                        raise RuntimeError(f"{root}: {error}")
                break
            if active:
                wait([future for _, future in active.values()], timeout=1, return_when=FIRST_COMPLETED)
            else:
                sleep(1)
        for _, future in active.values():
            future.result()


def run(root: Path, brief: str, limit: int, agent: Agent = decide, runner: Runner | None = None) -> None:
    prepare(root, brief, limit)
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
            db.execute("UPDATE project SET state='active',error='' WHERE state='paused'")
        elif command == "guide":
            if not args.note.strip() or len(args.note) > 2000:
                raise ValueError("provide 1-2000 characters")
            db.execute("INSERT INTO guidance(after_turn,note) VALUES(?,?)", (turn, args.note))
        elif command == "cancel":
            if info["job"] != args.job:
                raise ValueError("job no longer current")
            db.execute("UPDATE project SET cancel=1")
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


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command")
    for command in ("run", "submit"):
        sub = commands.add_parser(command)
        sub.add_argument("idea", type=Path)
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
            sub.add_argument("--turns", type=positive)
        if command == "guide":
            sub.add_argument("note")
        if command == "cancel":
            sub.add_argument("job")
    argv = sys.argv[1:]
    if argv and not argv[0].startswith("-") and argv[0] not in commands.choices:
        argv.insert(0, "run")
    args = parser.parse_args(argv)
    try:
        if not args.command:
            parser.print_help()
        elif args.command == "run":
            run(args.project or Path(".lab") / args.idea.stem, args.idea.read_text(), args.turns)
        elif args.command == "work":
            schedule(QUEUE, watch=not args.drain, models=args.models, jobs=args.jobs)
        elif args.command == "status" and not args.name:
            for path in sorted(QUEUE.glob("*/submitted")):
                control(path.parent, "status", args)
        else:
            name = args.name or (args.idea.stem if args.command == "submit" else "")
            if not name or name in {".", ".."} or Path(name).name != name:
                raise ValueError("provide a project name without path separators")
            if args.command == "submit":
                prepare(QUEUE / name, args.idea.read_text(), args.turns, new=True)
            else:
                control(QUEUE / name, args.command, args)
    except ERRORS as exc:
        parser.exit(1, f"lab: {exc}\n")


if __name__ == "__main__":
    main()
