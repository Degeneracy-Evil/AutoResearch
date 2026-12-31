"""Run a research brief directly or manage a local queue of research projects."""

import argparse
import fcntl
import json
import re
import shutil
import signal
import sqlite3
import subprocess
import sys
import unicodedata
from collections.abc import Callable, Iterator
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, wait
from contextlib import ExitStack, closing, contextmanager
from dataclasses import replace
from pathlib import Path
from time import sleep, time
from typing import Any
from uuid import uuid4

import controller
import direction
import questions
import usage
from agents import SUMMARY, ResumeError, ServiceError, decide
from evidence import (
    brief,
    highlights,
    phase,
    refresh,
    responsibility,
    review_error,
    transcript,
    write_intent,
    write_summary,
)
from runner import Limits, cleanup, execute, freeze, publish, remove_session

Agent = Callable[[str, str, Path], dict[str, Any]]
Runner = Callable[[Path], tuple[int, str]]
ERRORS = (OSError, ValueError, RuntimeError, sqlite3.Error, subprocess.SubprocessError)
QUEUE = Path(".lab/projects")


@contextmanager
def database(root: Path) -> Iterator[sqlite3.Connection]:
    with closing(sqlite3.connect(root / "state.db")) as db:
        db.row_factory = sqlite3.Row
        yield db


def schema(db: sqlite3.Connection) -> None:
    direction.setup(db)
    questions.setup(db)
    usage.setup(db)
    db.execute("""CREATE TABLE IF NOT EXISTS faults(
        turn INTEGER PRIMARY KEY, category TEXT, attempt INTEGER, retry_at REAL)""")
    db.execute(
        "CREATE TABLE IF NOT EXISTS decisions (turn INTEGER PRIMARY KEY, refs TEXT, addresses TEXT, summary TEXT)"
    )
    db.execute("CREATE TABLE IF NOT EXISTS recovery (turn INTEGER PRIMARY KEY, after_failure INTEGER, expired INTEGER)")


def reset_recovery(db: sqlite3.Connection) -> None:
    """Start a fresh reconciliation window without losing the previous errors."""
    db.execute("UPDATE faults SET retry_at=NULL WHERE retry_at IS NOT NULL")
    if project(db)["error"]:
        db.execute("""INSERT OR REPLACE INTO recovery
                      SELECT turn,max(rowid),0 FROM failures WHERE turn=(SELECT max(id) FROM turns) GROUP BY turn""")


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
        schema(db)
        last = latest(db)
        state = "closed" if last and last["action"] == "accept" else "active"
        db.execute("INSERT OR IGNORE INTO project(id,state,budget) VALUES(1,?,?)", (state, limit))
        reset_recovery(db)
        db.execute("UPDATE project SET budget=?", (limit,))
        db.execute("UPDATE project SET state='active',error='' WHERE state!='closed'")
        questions.sync_wait(db)
        write_intent(db, root)
        write_summary(db, root)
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
        schema(db)
        if row and row["action"] == "calling":
            db.execute("INSERT INTO faults VALUES(?,'控制器中断',1,NULL)", (row["id"],))
            usage.finish(db, root / f"run-{row['id']}", interrupted=True)
        db.execute("CREATE TABLE IF NOT EXISTS notebook (turn INTEGER PRIMARY KEY,body TEXT)")
        db.execute("UPDATE turns SET action='interrupted', note='Session interrupted' WHERE action='calling'")
        db.execute("CREATE TABLE IF NOT EXISTS failures (turn INTEGER, recorded TEXT, message TEXT)")
        db.execute("""UPDATE project SET state='paused' WHERE state='closed'
                    AND (SELECT action FROM turns ORDER BY id DESC LIMIT 1)='park'""")
    refresh(db, root)


def model(db: sqlite3.Connection, root: Path, agent: Agent, director: Agent | None) -> None:
    with db:
        db.execute("BEGIN IMMEDIATE")
        info = project(db)
        if info["state"] != "active" or usage.effective(db) >= info["budget"]:
            return
        if usage.budget(db, Limits.load(root)) or direction.reserve(db):
            return
        revision = db.execute("SELECT count(*) FROM guidance").fetchone()[0]
        role, reason = direction.route(db, director is not None)
        plan = direction.latest(db)
        if plan and not director:
            raise ValueError("managed projects require a director")
        stage = plan["stage"] if plan else "exploration"
        resume, since = direction.session(db, role)
        turn = db.execute("INSERT INTO turns(role,action,note) VALUES(?,'calling','')", (role,)).lastrowid
        db.execute("INSERT INTO calls(turn,stage,started,resume) VALUES(?,?,?,?)", (turn, stage, time(), resume))
        write_summary(db, root)
    folder = root / f"run-{turn}"
    folder.mkdir()
    assert turn is not None
    context = transcript(db, root, turn, resume=resume, since=since, reason=reason)
    controller.event(root.name, f"run-{turn}", role, f"stage={stage}", reason, "续接" if resume else "新会话")
    actor = director if role == "director" and director else agent
    reply = actor(role, context, folder)
    publish(folder / "action.json", json.dumps(reply, ensure_ascii=False, indent=2))
    action, note, command = reply["action"], reply["note"], reply.get("command", "")
    new = reply.get("questions", [])
    if any(q["kind"] == "blocking" for q in new):
        # Keep an independent demand for new evidence even when a reviewer needs input.
        if action != "retest":
            action, command = "wait", ""
    elif action == "wait":
        action = "revise" if role == "review" else "continue"
    job = None
    refs = ",".join(x.strip() for x in reply.get("references", "").split(","))
    addresses = ",".join(x.strip() for x in reply.get("addresses", "").split(","))
    rejected = False
    if action in {"accept", "review"} and (reason := review_error(db, action, refs)):
        if actor is decide:
            raise ValueError(reason)
        action = "revise" if role == "review" else "retry"
        note = reason
        rejected = True
    if action == "close" and (role != "director" or reason != "verdict"):
        raise ValueError("only director may close after accepted review")
    if action == "accept" and role != "review":
        raise ValueError("only reviewer may accept evidence")
    if action == "experiment":
        if role != "research":
            raise ValueError("only researcher may submit experiments")
        limits = Limits.load(root)
        estimate = reply.get("estimate_seconds", 0)
        approved = direction.approved(db, plan)
        if limits.job_seconds and limits.job_seconds - usage.spent(db)[1] < 1:
            action, command = "park", ""
            note = "实验时间预算已用尽。用 resume --job-seconds 调整总秒数。" + note
        elif director and estimate >= limits.consult_seconds and estimate > approved:
            action, command = "consult", ""
            note = f"Estimated {estimate}s. Decide on a cheaper pilot or approve this proposal. " + note
        elif len(command.encode()) > 45000 or "\0" in command:
            raise ValueError("Use a short Bash entry point in /work.")
        else:
            job = f"lab-{uuid4().hex}"
            if limits.job_seconds:
                remaining = int(limits.job_seconds - usage.spent(db)[1])
                limits = replace(limits, seconds=min(limits.seconds, remaining))
            freeze(folder, command, limits)
            publish(folder / "job.txt", job)
            action = "queued"
    with db:
        db.execute("BEGIN IMMEDIATE")
        usage.finish(db, folder)
        if db.execute("SELECT count(*) FROM guidance").fetchone()[0] != revision:
            action, job = "superseded", None
            note = "New guidance received during session. Reconsider before acting. Original note: " + note
        else:
            db.execute(
                "INSERT INTO archive VALUES(?,?,?,?,?,?)",
                (
                    turn,
                    reply.get("intent", ""),
                    reply.get("literature", ""),
                    reply.get("open_questions", ""),
                    reply.get("headline", ""),
                    reply.get("final_report", "") if action == "close" else "",
                ),
            )
            if role == "director":
                direction.record(
                    db,
                    turn,
                    reply["stage"] if action in {"proceed", "pivot"} else stage,
                    reply["candidate"],
                    reply["reset_researcher"] or action == "pivot",
                    reply["approved_seconds"] if action in {"proceed", "pivot"} else 0,
                )
            questions.record(
                db, turn, new, reply.get("resolutions", []), "reviewed" if action == "accept" and director else action
            )
            if role == "research" and (body := reply.get("memory", "").strip()):
                db.execute("INSERT INTO notebook VALUES (?,?)", (turn, body))
            fields = {k: reply[k].strip() for k in SUMMARY if reply.get(k, "").strip()}
            summary = json.dumps(fields, ensure_ascii=False) if fields and not rejected and role != "director" else None
            db.execute("INSERT INTO decisions VALUES (?,?,?,?)", (turn, refs, addresses, summary))
        db.execute("UPDATE turns SET action=?,note=?,code=? WHERE id=?", (action, note, command, turn))
        db.execute("UPDATE project SET job=?,cancel=0", (job,))
        if action == "close" or (action == "accept" and director is None):
            db.execute("UPDATE project SET state='closed'")
        elif action == "park":
            db.execute("UPDATE project SET state='paused'")
    detail = reply.get("headline") or reply.get("进展") or note
    if action == "superseded":
        detail = "新增指导已使决定失效"
    elif action in {"queued", "continue", "assess", "consult"} and reply.get("下一步"):
        detail += " " + reply["下一步"]
    if action != "superseded" and reply.get("需协助"):
        detail += " " + reply["需协助"]
    controller.event(root.name, f"run-{turn}", role, action, questions.overview(db)[0], brief(detail, 320))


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
        write_summary(db, root)
    folder = root / f"run-{turn}"
    archive = root / "library" / folder.name
    if (folder / "job.txt").read_text() != info["job"] or (archive / "command.sh").read_text() != row["code"]:
        raise RuntimeError("Job files changed after submission")
    controller.event(root.name, f"run-{turn}", "Docker", info["job"], "执行或接管")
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
        usage.job(db, folder, turn)
        db.execute("UPDATE turns SET action='experiment',status=?,output=? WHERE id=?", (status, output, turn))
        db.execute("UPDATE project SET job=NULL, cancel=0, cleanup=?,error=''", (turn,))
    controller.event(root.name, f"run-{turn}", "Docker exit", status)


def model_fault(db: sqlite3.Connection, root: Path, turn: int, exc: Exception) -> str:
    if isinstance(exc, ResumeError):
        category = "续接失败"
    elif isinstance(exc, (ServiceError, TimeoutError, ConnectionError)):
        category = "模型服务或网络"
    elif isinstance(exc, ValueError):
        category = "输出协议"
    else:
        category = "基础设施"
    last = db.execute("SELECT attempt FROM faults WHERE turn=? AND retry_at IS NOT NULL", (turn - 1,)).fetchone()
    attempt = last[0] + 1 if last else 1
    retry = (
        attempt <= 2
        and not isinstance(exc, (FileNotFoundError, PermissionError, sqlite3.Error))
        and "disk budget" not in str(exc)
    )
    delay = 5 * 2 ** (attempt - 1)
    message = f"{category} · {exc}" + (f" · {delay}s 后重试" if retry else " · 已暂停")
    db.execute("INSERT INTO faults VALUES(?,?,?,?)", (turn, category, attempt, time() + delay if retry else None))
    usage.finish(db, root / f"run-{turn}")
    action = "resume_failed" if isinstance(exc, ResumeError) else "interrupted"
    db.execute("UPDATE turns SET action=?,note=? WHERE id=?", (action, message, turn))
    if not retry:
        db.execute("UPDATE project SET state='paused',error=?", (message,))
    return message


def step(root: Path, task: str, agent: Agent, runner: Runner | None, director: Agent | None) -> None:
    with database(root) as db:
        try:
            if task == "model":
                model(db, root, agent, director)
            elif task == "job":
                experiment(db, root, runner)
            else:
                cleanup(root / f"run-{project(db)['cleanup']}")
                with db:
                    db.execute("UPDATE project SET cleanup=NULL")
        except ERRORS as exc:
            message = f"{type(exc).__name__}: {exc}"
            with db:
                db.execute("BEGIN IMMEDIATE")
                row = latest(db)
                if row and row["action"] == "calling":
                    message = model_fault(db, root, row["id"], exc)
                elif row and row["action"] == "running" and (root / f"run-{row['id']}/container.txt").exists():
                    db.execute("UPDATE project SET error=?", (message,))
                else:
                    db.execute("UPDATE project SET state='paused', error=?", (message,))
                db.execute("INSERT INTO failures SELECT max(id),datetime('now'),? FROM turns", (message,))
            controller.event(root.name, task, message)
        if task != "cleanup":
            refresh(db, root)


def reconcile(root: Path, db: sqlite3.Connection, turn: int, error: str) -> str | None:
    folder = root / f"run-{turn}"
    if not (folder / "container.txt").exists():
        return None
    window = db.execute("SELECT * FROM recovery WHERE turn=?", (turn,)).fetchone()
    if window and window["expired"]:
        return None
    first, last = db.execute(
        """SELECT unixepoch(min(recorded)),unixepoch(max(recorded))
           FROM failures WHERE turn=? AND rowid>?""",
        (turn, window["after_failure"] if window else 0),
    ).fetchone()
    now = time()
    if first is not None and now - first >= Limits.load(root / "library" / folder.name).seconds + 60:
        message = f"run-{turn} 容器状态恢复超时。{error}"
        with db:
            changed = db.execute("UPDATE project SET state='paused',error=? WHERE error=?", (message, error))
            if changed.rowcount:
                db.execute("INSERT INTO failures VALUES(?,datetime('now'),?)", (turn, message))
                db.execute("INSERT OR REPLACE INTO recovery VALUES(?,0,1)", (turn,))
                write_summary(db, root)
                controller.event(root.name, "Docker", message)
        return None
    return "reserved" if last is not None and now - last < 15 else "recover"


def pending(root: Path, db: sqlite3.Connection) -> str | None:
    info = project(db)
    row = db.execute("SELECT id,action FROM turns ORDER BY id DESC LIMIT 1").fetchone()
    if info["error"]:
        if row and row["action"] == "running":
            return reconcile(root, db, row["id"], info["error"])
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
    if usage.effective(db) >= info["budget"]:
        return None
    if usage.budget(db, Limits.load(root)) or direction.reserve(db):
        return None
    if row and usage.retry_at(db, row["id"]) > time():
        return "backoff"
    return "model"


def schedule(
    directory: Path,
    *,
    single: bool = False,
    watch: bool = False,
    models: int = 1,
    jobs: int = 1,
    agent: Agent | None = None,
    director: Agent | None = None,
    runner: Runner | None = None,
) -> None:
    # Embedded two-role clients can still supply their original agent without a director.
    if agent is None:
        agent = decide
        director = director or decide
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
        if directory == QUEUE and not single:
            stack.enter_context(controller.recording(models, jobs))
        pool = stack.enter_context(ThreadPoolExecutor(models + jobs))
        active: dict[Path, tuple[str, Future[None]]] = {}
        # Dispatch moves a project to the end. Closed projects need no open handles.
        projects: dict[Path, bool] = {}
        retired: set[Path] = set()
        errors: dict[Path, str] = {}
        while True:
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
                            if project(db)["state"] == "closed" and db.execute(
                                "SELECT action FROM turns ORDER BY id DESC LIMIT 1"
                            ).fetchone()[0] in {"close", "accept"}:
                                if (
                                    not (root / "report.md").exists()
                                    and db.execute("SELECT 1 FROM sqlite_master WHERE name='archive'").fetchone()
                                ):
                                    refresh(db, root)
                                retired.add(root)
                                del projects[root]
                                continue
                            recover(db, root)
                            projects[root] = True
                        task = pending(root, db)
                        info = project(db)
                    if info["error"]:
                        errors[root] = info["error"]
                    else:
                        errors.pop(root, None)
                    if task == "backoff":
                        reconciling = True
                    elif task == "reserved":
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
                    controller.event(root.name, "异常", exc)
            # Account for all live containers before dispatching fresh work.
            for root, task in sorted(tasks.items(), key=lambda item: item[1] != "recover"):
                kind = "model" if task == "model" else "job"
                if stopping:
                    break
                if slots[kind] > 0 or task == "recover":
                    slots[kind] -= 1
                    if task == "recover":
                        task = "job"
                    active[root] = kind, pool.submit(step, root, task, agent, runner, director)
                    projects[root] = projects.pop(root)
            if stopping:
                break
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
    agent: Agent | None = None,
    runner: Runner | None = None,
    *,
    director: Agent | None = None,
    limits: Limits | None = None,
) -> None:
    prepare(root, brief, limit, limits=limits)
    schedule(root, single=True, agent=agent, runner=runner, director=director)


def fit(text: str, width: int) -> str:
    text = re.sub(r"\[([^]]+)\]\([^)]+\)", r"\1", " ".join(text.split()))
    for i, ch in enumerate(text):
        width -= 2 if unicodedata.east_asian_width(ch) in "WF" else 1
        if width < 1:
            return text[:i] + "…"
    return text


def overview(show_all: bool) -> None:
    print(controller.worker_info())
    groups = ("进行中", "等待回答", "异常", "排队", "暂停或搁置", "已完成")
    rows: list[tuple[int, float, str, str, str]] = []
    running = jobs = 0
    width = shutil.get_terminal_size().columns
    for marker in QUEUE.glob("*/submitted"):
        root = marker.parent
        try:
            if not (root / "state.db").is_file():
                raise ValueError("缺少项目数据库")
            with database(root) as db, db:
                db.execute("BEGIN")
                info = project(db)
                row = db.execute("SELECT id,action,role,status FROM turns ORDER BY id DESC LIMIT 1").fetchone()
                action = row["action"] if row else ""
                state = phase(db, info, row)
                counts, reason = questions.overview(db)
                fields = highlights(db, root, row)
                exhausted = usage.budget(db, Limits.load(root)) or direction.reserve(db)
                if info["error"]:
                    group = 2
                elif action in {"calling", "running"}:
                    group = 0
                    running += action == "calling"
                    jobs += action == "running"
                    if info["state"] == "paused":
                        state = "暂停收尾"
                elif info["state"] == "waiting":
                    group = 1
                elif info["state"] == "closed":
                    group = 5
                elif info["state"] == "paused" or (action != "queued" and (exhausted or state == "预算用尽")):
                    group = 4
                    state = exhausted or state
                else:
                    group = 3
                    if state == "研究中":
                        state = "待调度"
                label = f"{root.name}  {state} · {responsibility(db, info, row)} · {usage.effective(db)}/{info['budget']} 轮"
                if counts != "待答 0 · 阻塞 0":
                    label += " · " + counts
                help_needed = fields.get("需协助", "") if group != 5 else ""
                detail = (
                    info["error"] or reason or help_needed or fields.get("发现") or fields.get("主管") or fields["进展"]
                )
                if state == "预算用尽" and not help_needed:
                    detail = "提高总轮数后可继续。" + detail
                if state == "等待重试" and row:
                    detail = db.execute("SELECT note FROM turns WHERE id=?", (row["id"],)).fetchone()[0]
                rows.append((group, -(root / "state.db").stat().st_mtime, root.name, label, detail))
        except ERRORS as exc:
            rows.append((2, 0, root.name, root.name, str(exc)))
    print(f"项目 {len(rows)} · 模型 {running} · 实验 {jobs}")
    previous = -1
    closed = 0
    for group, _, _, label, detail in sorted(rows):
        if group == 5:
            closed += 1
            if not show_all and closed > 3:
                continue
        if group != previous:
            print(f"\n{groups[group]}")
            previous = group
        print("  " + label)
        print("    " + fit(detail, width - 4))
    if closed > 3 and not show_all:
        print(f"另有 {closed - 3} 个已完成项目。用 lab status --all 查看")


def control(root: Path, command: str, args: argparse.Namespace) -> None:
    if not (root / "submitted").is_file():
        raise ValueError(f"找不到项目: {root}")
    with database(root) as db, db:
        db.execute("BEGIN" if command == "status" else "BEGIN IMMEDIATE")
        if command != "status":
            schema(db)
        info = project(db)
        row = db.execute("SELECT id,role,action,status FROM turns ORDER BY id DESC LIMIT 1").fetchone()
        turn = row["id"] if row else 0
        if command == "pause":
            db.execute("UPDATE project SET state='paused' WHERE state IN ('active','waiting')")
        elif command == "resume":
            if info["state"] == "closed":
                raise ValueError("项目已结题")
            if args.turns:
                if args.turns < usage.effective(db):
                    raise ValueError(f"已经使用 {usage.effective(db)} 轮")
                db.execute("UPDATE project SET budget=?", (args.turns,))
            reset_recovery(db)
            configure(root, args).save(root)
            db.execute("UPDATE project SET state='active',error=''")
            questions.sync_wait(db)
        elif command == "guide":
            if info["state"] == "closed":
                raise ValueError("项目已结题")
            if not args.note.strip() or len(args.note) > 2000:
                raise ValueError("指导需为 1 至 2000 字符")
            db.execute("INSERT INTO guidance(after_turn,note) VALUES(?,?)", (turn, args.note))
        elif command == "cancel":
            if info["job"] != args.job:
                raise ValueError("实验编号与当前作业不符")
            reset_recovery(db)
            db.execute("UPDATE project SET cancel=1,error=''")
        if command != "status":
            write_intent(db, root)
            write_summary(db, root)
            info = project(db)
        fields = highlights(db, root, row)
        print(
            f"{root.name}  {info['state']} · {phase(db, info, row)}  {usage.effective(db)}/{info['budget']} 轮",
            info["job"] or "",
        )
        print(" ", responsibility(db, info, row), direction.reserve(db))
        counts, reason = questions.overview(db)
        print(" ", counts, reason)
        attempts = db.execute("SELECT count(*) FROM turns").fetchone()[0]
        print(f"  调度 {attempts} 次", f"· run-{turn} {row['action']}" if row else "")
        limits = Limits.load(root)
        if usage.available(db):
            print(" ", usage.brief(db, limits), usage.budget(db, limits))
            if info["state"] != "closed":
                used, elapsed = usage.spent(db)
                remaining = [f"{max(0, info['budget'] - usage.effective(db))} 轮"]
                if limits.tokens:
                    remaining.append(f"{max(0, limits.tokens - used)} T")
                if limits.job_seconds:
                    remaining.append(f"实验 {max(0, limits.job_seconds - elapsed):.1f}s")
                print("  剩余", " · ".join(remaining))
        if info["error"]:
            print("  ", info["error"])
        print("  进展", fields["进展"])
        finding = fields.get("发现") or fields.get("结论与可信度")
        if not finding and row and row["action"] == "accept":
            finding = db.execute("SELECT note FROM turns WHERE id=?", (turn,)).fetchone()[0]
        print("  发现", finding or "暂无")
        for key in ("主管", "候选方向"):
            if key in fields:
                print("  " + key, fields[key])
        if fields.get("下一步") and info["state"] != "closed":
            print("  下一步", fields["下一步"])
        if fields.get("需协助"):
            print("  需协助", fields["需协助"])


def project_path(name: str) -> Path:
    if not name or name in {".", ".."} or Path(name).name != name:
        raise ValueError("provide a project name without path separators")
    return QUEUE / name


def submit(args: argparse.Namespace) -> None:
    if args.name is not None and len(args.idea) != 1:
        raise ValueError("--name requires a single idea")
    batch = {}
    for path in args.idea:
        root = project_path(args.name if args.name is not None else path.stem)
        idea = path.read_text()
        if root in batch or root.exists():
            raise ValueError(f"项目名称重复或已存在: {root.name}")
        if not idea.strip():
            raise ValueError(f"empty idea: {path}")
        batch[root] = idea
    for root, idea in batch.items():
        prepare(root, idea, args.turns, new=True, limits=configure(root, args))
        print(root.name, "已提交", flush=True)


def question_command(args: argparse.Namespace) -> None:
    listing = args.command == "questions"
    if args.project:
        if listing and args.name:
            raise ValueError("choose a queue name or --project path")
        roots = [args.project]
    elif listing and args.name:
        roots = [project_path(args.name)]
        if not (roots[0] / "submitted").exists():
            raise ValueError("找不到队列项目")
    else:
        roots = sorted(p.parent for p in QUEUE.glob("*/submitted"))
    items: list[tuple[Path, sqlite3.Row]] = []
    for root in roots:
        try:
            if not (root / "state.db").is_file():
                raise ValueError(f"missing project database: {root}")
            with database(root) as db:
                items.extend((root, row) for row in questions.history(db, pending=listing and not args.all))
        except ERRORS as exc:
            if len(roots) == 1:
                raise
            print(root, exc, file=sys.stderr)
    if listing:
        items.sort(key=lambda pair: (pair[1]["kind"] != "blocking", pair[1]["asked"]))
        if args.export:
            if args.all:
                raise ValueError("export only open questions")
            if items:
                questions.export_sheet(args.export, items)
                print(args.export)
        else:
            for root, row in items:
                print(questions.describe(root.name, row), end="\n\n")
        if not items:
            print("暂无问题")
        return
    if args.sheet and args.id is None:
        answers = questions.read_sheet(args.sheet)
    elif not args.sheet and args.id and args.text:
        answers = {args.id: args.text}
    else:
        raise ValueError("请提供问题 ID 与回答或 --import 文件")
    grouped: dict[Path, dict[str, str]] = {}
    missing = set(answers)
    for root, row in items:
        key = row["id"]
        if key in answers:
            if key not in missing:
                raise ValueError(f"ambiguous question ID: {key}")
            missing.remove(key)
            grouped.setdefault(root, {})[key] = answers[key]
    if missing:
        raise ValueError(f"unknown question IDs: {sorted(missing)}")
    if not grouped:
        print("未填写回答")
    for root, batch in grouped.items():
        with database(root) as db, db:
            db.execute("BEGIN IMMEDIATE")
            count = questions.answer(db, batch)
            if count:
                write_intent(db, root)
                write_summary(db, root)
        print(root.name, "新增回答", count)


def positive(value: str) -> int:
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError("请提供正整数")
    return number


def resource_flags(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("--tokens", type=int, help="累计非缓存输入加输出。0 表示不限")
    parser.add_argument("--job-seconds", type=int, help="累计实验秒数。0 表示不限")
    parser.add_argument("--consult-seconds", type=positive, help="需要主管评估的预计实验秒数")
    parser.add_argument("--cpus", type=float)
    parser.add_argument("--memory", type=positive, help="单个容器内存 MiB")
    parser.add_argument("--disk", type=positive, help="项目磁盘 MiB")
    parser.add_argument("--seconds", type=positive, help="单次实验秒数")
    parser.add_argument("--session", type=positive, help="单次模型会话秒数")
    parser.add_argument("--image", help="本地研究镜像")


def configure(root: Path, args: argparse.Namespace) -> Limits:
    current = Limits.load(root)
    changes = {k: v for k, v in vars(args).items() if k in vars(current) and v is not None}
    limits = replace(current, **changes)
    if not 0 < limits.cpus < float("inf"):
        raise ValueError("cpus 请提供正整数 and finite")
    if limits.tokens < 0 or limits.job_seconds < 0:
        raise ValueError("budgets must be nonnegative")
    return limits


def main() -> None:
    parser = argparse.ArgumentParser(description="本机自主研究队列与实验管理")
    commands = parser.add_subparsers(dest="command")
    for command, help_text in (("start", "启动后台控制器"), ("restart", "重启并沿用原并发配置")):
        sub = commands.add_parser(command, help=help_text)
        sub.add_argument("--models", type=positive)
        sub.add_argument("--jobs", type=positive)
    commands.add_parser("stop", help="停止派发并等待在途工作结束")
    logs = commands.add_parser("logs", help="查看控制器或单个项目日志")
    logs.add_argument("name", nargs="?")
    logs.add_argument("-f", "--follow", action="store_true")
    logs.add_argument("-n", "--lines", type=positive, default=40)
    for command in ("run", "submit"):
        sub = commands.add_parser(command, help="直接运行" if command == "run" else "批量提交研究方向")
        sub.add_argument("idea", type=Path, nargs="+" if command == "submit" else None)
        resource_flags(sub)
        sub.add_argument("--turns", type=positive, default=10, help="有效研究轮次上限")
        if command == "run":
            sub.add_argument("--project", type=Path)
        else:
            sub.add_argument("--name")
    work = commands.add_parser("work", help="前台处理项目队列")
    work.add_argument("--models", type=positive, default=1)
    work.add_argument("--jobs", type=positive, default=1)
    work.add_argument("--drain", action="store_true", help="空闲时退出")
    for command in ("status", "pause", "resume", "guide", "cancel"):
        sub = commands.add_parser(
            command,
            help={
                "status": "项目总览或详情",
                "pause": "暂停项目",
                "resume": "恢复或调整预算",
                "guide": "追加指导",
                "cancel": "取消指定实验",
            }[command],
        )
        if command == "status":
            sub.add_argument("--all", action="store_true", help="包括全部历史项目")
        sub.add_argument("name", nargs="?" if command == "status" else None)
        if command == "resume":
            resource_flags(sub)
            sub.add_argument("--turns", type=positive)
        if command == "guide":
            sub.add_argument("note")
        if command == "cancel":
            sub.add_argument("job")
    listing = commands.add_parser("questions", help="查看待答问题或导出答题单")
    listing.add_argument("name", nargs="?")
    listing.add_argument("--all", action="store_true")
    listing.add_argument("--export", type=Path)
    answer = commands.add_parser("answer", help="回答问题或导入答题单")
    answer.add_argument("id", nargs="?")
    answer.add_argument("text", nargs="?")
    answer.add_argument("--import", dest="sheet", type=Path)
    for sub in (listing, answer):
        sub.add_argument("--project", type=Path, help="直接运行的项目目录")
    stats = commands.add_parser("usage", help="按运行编号、阶段或角色统计资源")
    stats.add_argument("name", nargs="?")
    stats.add_argument("--project", type=Path)
    stats.add_argument("--by", choices=["turn", "stage", "role"], default="role")
    argv = sys.argv[1:]
    if argv and argv[0] not in {"-h", "--help"} and argv[0] not in commands.choices:
        argv.insert(0, "run")
    args = parser.parse_args(argv)
    try:
        if not args.command:
            parser.print_help()
        elif args.command in {"start", "restart", "stop"}:
            controller.manage(args.command, getattr(args, "models", None), getattr(args, "jobs", None))
        elif args.command == "logs":
            if args.name and not (project_path(args.name) / "submitted").exists():
                raise ValueError("项目不存在")
            controller.logs(args.name, args.follow, args.lines)
        elif args.command == "usage":
            root = args.project or project_path(args.name)
            if not (root / "state.db").is_file():
                raise ValueError("找不到项目")
            with database(root) as db:
                usage.report(db, root, args.by)
        elif args.command in {"questions", "answer"}:
            question_command(args)
        elif args.command == "run":
            root = args.project or Path(".lab") / args.idea.stem
            run(root, args.idea.read_text(), args.turns, limits=configure(root, args))
        elif args.command == "work":
            schedule(QUEUE, watch=not args.drain, models=args.models, jobs=args.jobs)
        elif args.command == "status" and not args.name:
            overview(args.all)
        elif args.command == "submit":
            submit(args)
        else:
            control(project_path(args.name), args.command, args)
    except BlockingIOError:
        parser.exit(1, "lab: 队列或项目已被其他进程锁定。请查看 lab status\n")
    except ERRORS as exc:
        parser.exit(1, f"lab: {exc}\n")


if __name__ == "__main__":
    main()
