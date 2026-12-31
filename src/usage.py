"""Per-turn accounting. A resumed Codex thread reports cumulative counters."""

import json
import os
import sqlite3
from collections.abc import Iterator
from datetime import datetime
from pathlib import Path
from time import time
from typing import Any
from uuid import UUID

from runner import Limits, disk_usage

KEYS = ("input_tokens", "cached_input_tokens", "output_tokens", "reasoning_output_tokens")


def setup(db: sqlite3.Connection) -> None:
    db.execute("""CREATE TABLE IF NOT EXISTS calls(
        turn INTEGER PRIMARY KEY, stage TEXT, started REAL, ended REAL, resume TEXT, thread TEXT,
        model_seconds REAL, job_seconds REAL, disk INTEGER, model_cpu REAL, model_peak INTEGER,
        job_cpu REAL, job_peak INTEGER, partial INTEGER DEFAULT 0)""")
    db.execute("""CREATE TABLE IF NOT EXISTS tokens(
        turn INTEGER, thread TEXT, totals TEXT, input INTEGER, cached INTEGER, output INTEGER,
        reasoning INTEGER, PRIMARY KEY(turn,thread))""")


def events(path: Path) -> Iterator[dict[str, Any]]:
    if path.exists():
        with path.open(errors="replace") as f:
            for line in f:
                try:
                    yield json.loads(line)
                except json.JSONDecodeError:
                    if line.endswith("\n"):
                        raise
                    # Controller or CLI killed while writing the last line.
                    break


def counters(path: Path) -> tuple[str | None, dict[str, int], set[str]]:
    thread = None
    totals: dict[str, int] = {}
    children: set[str] = set()
    for event in events(path):
        if event["type"] == "thread.started":
            thread = event["thread_id"]
        elif event["type"] == "turn.completed":
            totals = event.get("usage") or {}
        item = event.get("item", {})
        if item.get("type") == "collab_tool_call" and item.get("tool") in {
            "spawn_agent",
            "send_input",
            "followup_task",
        }:
            children.update(item.get("receiver_thread_ids", []))
    if thread:
        children.discard(thread)
    return thread, totals, children


def child_usage(parent: str, child: str) -> dict[str, int]:
    """Only use counters after a matching, locally persisted child session header."""
    home = Path(os.environ.get("CODEX_HOME", Path.home() / ".codex"))
    result = {}
    for path in (home / "sessions").glob(f"*/*/*/*-{UUID(child)}.jsonl"):
        stream = events(path)
        header = next(stream, {}).get("payload", {})
        if header.get("id") != child or header.get("forked_from_id") != parent:
            continue
        # A fork can contain the parent header as part of its inherited history.
        for event in stream:
            p = event["payload"]
            if p.get("type") == "token_count" and p.get("info"):
                result = p["info"]["total_token_usage"]
    return result


def add_tokens(db: sqlite3.Connection, turn: int, thread: str, values: dict[str, int]) -> None:
    prev = db.execute(
        "SELECT totals FROM tokens WHERE thread=? AND turn<? ORDER BY turn DESC LIMIT 1", (thread, turn)
    ).fetchone()
    base = json.loads(prev[0]) if prev else {}
    delta = [values[k] - base.get(k, 0) if k in values else None for k in KEYS]
    if any(n is None or n < 0 for n in delta):
        db.execute("UPDATE calls SET partial=1 WHERE turn=?", (turn,))
        return
    db.execute("INSERT OR REPLACE INTO tokens VALUES(?,?,?,?,?,?,?)", (turn, thread, json.dumps(values), *delta))


def sample(folder: Path, kind: str) -> tuple[float | None, int | None]:
    path = folder / f"{kind}-cgroup.json"
    if not path.exists():
        return None, None
    try:
        data = json.loads(path.read_text())
        return float(data["cpu"]), int(data["peak"])
    except (ValueError, KeyError, TypeError):
        # Never let malformed instrumentation hide a job's real exit code.
        return None, None


def finish(db: sqlite3.Connection, folder: Path, *, interrupted: bool = False) -> None:
    turn = int(folder.name.split("-")[1])
    row = db.execute("SELECT * FROM calls WHERE turn=? AND ended IS NULL", (turn,)).fetchone()
    if not row:
        return
    try:
        thread, totals, children = counters(folder / "events.jsonl")
    except (KeyError, ValueError, TypeError):
        thread, totals, children = None, {}, set()
    cpu, peak = sample(folder, "model")
    end = time()
    db.execute(
        """UPDATE calls SET thread=?,ended=?,model_seconds=?,disk=?,model_cpu=?,model_peak=?,partial=?
                  WHERE turn=?""",
        (
            thread,
            end,
            None if interrupted else end - row["started"],
            disk_usage(folder.parent),
            cpu,
            peak,
            not totals,
            turn,
        ),
    )
    if thread:
        add_tokens(db, turn, thread, totals)
        for child in children:
            try:
                add_tokens(db, turn, child, child_usage(thread, child))
            except (KeyError, ValueError, TypeError, OSError):
                db.execute("UPDATE calls SET partial=1 WHERE turn=?", (turn,))


def duration(folder: Path) -> float | None:
    state = folder / "state.json"
    if not state.exists():
        return None
    data = json.loads(state.read_text())
    start, end = (datetime.fromisoformat(data[k]) for k in ("StartedAt", "FinishedAt"))
    return (end - start).total_seconds() if start.year > 1 and end >= start else None


def job(db: sqlite3.Connection, folder: Path, turn: int) -> None:
    db.execute(
        """UPDATE calls SET job_seconds=?,job_cpu=?,job_peak=?,disk=?,ended=? WHERE turn=?""",
        (duration(folder), *sample(folder, "job"), disk_usage(folder.parent), time(), turn),
    )


def retry_at(db: sqlite3.Connection, turn: int) -> float:
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='faults'").fetchone():
        return 0
    row = db.execute("SELECT retry_at FROM faults WHERE turn=?", (turn,)).fetchone()
    return row[0] if row and row[0] else 0.0


def effective(db: sqlite3.Connection) -> int:
    return int(
        db.execute("""SELECT count(*) FROM turns
        WHERE action NOT IN ('calling','interrupted','resume_failed')""").fetchone()[0]
    )


def available(db: sqlite3.Connection) -> bool:
    return db.execute("SELECT 1 FROM sqlite_master WHERE name='calls'").fetchone() is not None


def spent(db: sqlite3.Connection) -> tuple[int, float]:
    if not available(db):
        return 0, 0
    tokens = db.execute("SELECT sum(input-cached+output) FROM tokens").fetchone()[0]
    seconds = db.execute("SELECT sum(job_seconds) FROM calls").fetchone()[0]
    return tokens or 0, seconds or 0


def budget(db: sqlite3.Connection, limits: Limits) -> str:
    used, _ = spent(db)
    if limits.tokens and used >= limits.tokens:
        return "Token 预算用尽"
    return ""


def brief(db: sqlite3.Connection, limits: Limits) -> str:
    if not available(db):
        return ""
    used, seconds = spent(db)
    total, cached = db.execute("SELECT sum(input),sum(cached) FROM tokens").fetchone()
    ratio = f"{cached / total:.0%}" if total else "—"
    missing = db.execute("SELECT 1 FROM calls WHERE partial LIMIT 1").fetchone()
    return f"T {used}/{limits.tokens or '∞'} · 缓存 {ratio} · 实验 {seconds:.1f}/{limits.job_seconds or '∞'}s" + (
        " · 部分" if missing else ""
    )


def report(db: sqlite3.Connection, root: Path, by: str) -> None:
    # Older projects can be inspected without migrating their database or editing their files.
    if not available(db) or db.execute("SELECT 1 FROM turns WHERE id NOT IN (SELECT turn FROM calls)").fetchone():
        legacy = sqlite3.connect(":memory:")
        legacy.row_factory = sqlite3.Row
        db.backup(legacy)
        db = legacy
        setup(db)
    for row in db.execute("SELECT id FROM turns WHERE id NOT IN (SELECT turn FROM calls)"):
        turn = row[0]
        folder = root / f"run-{turn}"
        thread, values, children = counters(folder / "events.jsonl")
        db.execute(
            "INSERT INTO calls(turn,stage,thread,job_seconds,partial) VALUES(?,'legacy',?,?,?)",
            (turn, thread, duration(folder), not values or bool(children)),
        )
        action = folder / "action.json"
        if action.exists():
            db.execute("UPDATE calls SET ended=? WHERE turn=?", (action.stat().st_mtime, turn))
        if thread:
            add_tokens(db, turn, thread, values)
    groups: dict[str, list[sqlite3.Row]] = {}
    for row in db.execute("""SELECT c.*,t.role,t.action,u.* FROM calls c JOIN turns t ON c.turn=t.id
            LEFT JOIN (SELECT turn,sum(input) AS inp,sum(cached) AS cache,sum(output) AS outp,
                       sum(reasoning) AS reason,count(*) AS streams FROM tokens GROUP BY turn) u
            ON c.turn=u.turn ORDER BY c.turn"""):
        groups.setdefault(str(row[by]), []).append(row)
    all_rows = [r for rows in groups.values() for r in rows]
    groups["total"] = sorted(all_rows, key=lambda r: r["turn"])
    launched = {r["turn"] for r in all_rows if (root / f"run-{r['turn']}" / "events.jsonl").exists()}
    print(
        "group attempts calls threads children input cached uncached output reasoning hit model_s experiment_s CPU_h peak_MiB disk_MiB"
    )
    for key, rows in groups.items():
        measured = any(r["streams"] for r in rows)
        inp, cached, out, reason = (sum(r[k] or 0 for r in rows) for k in ("inp", "cache", "outp", "reason"))
        cpus = [r[k] for r in rows for k in ("model_cpu", "job_cpu") if r[k] is not None]
        peaks = [r[k] for r in rows for k in ("model_peak", "job_peak") if r[k] is not None]

        def seconds(field: str, rows: list[sqlite3.Row] = rows) -> str:
            data = [r[field] for r in rows if r[field] is not None]
            return f"{sum(data):.2f}" if data else "—"

        print(
            key,
            len(rows),
            sum(r["turn"] in launched for r in rows),
            len({r["thread"] for r in rows if r["thread"]}),
            sum(max(0, (r["streams"] or 0) - 1) for r in rows),
            *((inp, cached, inp - cached, out, reason) if measured else ("—",) * 5),
            f"{cached / inp:.1%}" if inp else "—",
            seconds("model_seconds"),
            seconds("job_seconds"),
            f"{sum(cpus) / 3600:.7f}" if cpus else "—",
            f"{max(peaks) / 2**20:.1f}" if peaks else "—",
            f"{rows[-1]['disk'] / 2**20:.1f}" if rows and rows[-1]["disk"] else "—",
            "*"
            if any(
                r["partial"]
                or not r["ended"]
                or r["model_cpu"] is None
                or (r["action"] == "experiment" and r["job_cpu"] is None)
                for r in rows
            )
            else "",
        )
    print(f"有效研究 {effective(db)} 轮 · 调度 {len(all_rows)} 次 · Codex 调用记录 {len(launched)} 条")
    if by == "turn":
        for row in db.execute("SELECT id,action,note FROM turns WHERE action IN ('interrupted','resume_failed')"):
            print(f"run-{row[0]} {row[1]} · {row[2]}")
    state = db.execute("SELECT state FROM project").fetchone()[0]
    end = max((r["ended"] or time() for r in all_rows), default=time()) if state == "closed" else time()
    print(
        f"项目墙钟 {end - (root / 'idea.md').stat().st_mtime:.1f}s · 当前磁盘 {disk_usage(root) / 2**20:.1f} MiB · * 部分指标缺失"
    )
