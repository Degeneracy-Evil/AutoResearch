"""Project-local human decisions and portable Markdown answer sheets."""

import re
import sqlite3
from collections.abc import Iterable, Mapping
from pathlib import Path
from uuid import uuid4

FIELDS = ("kind", "question", "background", "options", "recommendation", "assumption")
RESOLUTION = ("id", "reason")


def setup(db: sqlite3.Connection) -> None:
    db.execute("""CREATE TABLE IF NOT EXISTS questions (
        id TEXT PRIMARY KEY, turn INTEGER NOT NULL, asked TEXT DEFAULT CURRENT_TIMESTAMP,
        kind TEXT NOT NULL, question TEXT NOT NULL, background TEXT, options TEXT,
        recommendation TEXT, assumption TEXT, status TEXT DEFAULT 'open',
        response TEXT, finished TEXT, finished_turn INTEGER)""")


def available(db: sqlite3.Connection) -> bool:
    return db.execute("SELECT 1 FROM sqlite_master WHERE name='questions' AND type='table'").fetchone() is not None


def history(db: sqlite3.Connection, *, pending: bool = False) -> list[sqlite3.Row]:
    if not available(db):
        return []
    return db.execute(
        """SELECT q.*,t.role FROM questions q JOIN turns t ON t.id=q.turn
                         WHERE NOT ? OR q.status='open' ORDER BY q.rowid""",
        (pending,),
    ).fetchall()


def sync_wait(db: sqlite3.Connection) -> None:
    # Manual pauses, faults and parked projects take precedence over the question queue.
    db.execute("""UPDATE project SET state=CASE WHEN EXISTS(
        SELECT 1 FROM questions WHERE kind='blocking' AND status='open')
        THEN 'waiting' ELSE 'active' END WHERE state IN ('active','waiting')""")


def record(
    db: sqlite3.Connection, turn: int, new: list[dict[str, str]], resolved: list[dict[str, str]], action: str
) -> None:
    for item in resolved:
        reason = item["reason"].strip()
        if not reason:
            raise ValueError("a self-resolution requires a reason")
        changed = db.execute(
            """UPDATE questions SET status='resolved',response=?,finished=CURRENT_TIMESTAMP,
                             finished_turn=? WHERE id=? AND status='open'""",
            (reason, turn, item["id"]),
        )
        if not changed.rowcount:
            raise ValueError(f"not an open question: {item['id']}")
    for item in new:
        kind = item["kind"]
        if kind not in ("blocking", "optional") or not item["question"].strip():
            raise ValueError("invalid human question")
        if kind == "optional" and not (item["recommendation"].strip() and item["assumption"].strip()):
            raise ValueError("optional questions require a recommendation and current assumption")
        db.execute(
            """INSERT INTO questions(id,turn,kind,question,background,options,recommendation,assumption)
                      VALUES(?,?,?,?,?,?,?,?)""",
            ("Q" + uuid4().hex[:16], turn, *(item[k].strip() for k in FIELDS)),
        )
    if action in {"accept", "close"}:
        db.execute(
            """UPDATE questions SET status='archived',finished=CURRENT_TIMESTAMP,finished_turn=?
                      WHERE status='open' AND kind='optional'""",
            (turn,),
        )
    sync_wait(db)


def answer(db: sqlite3.Connection, answers: Mapping[str, str]) -> int:
    """Called under BEGIN IMMEDIATE. Replay identical answers without advancing guidance."""
    turn = db.execute("SELECT coalesce(max(id),0) FROM turns").fetchone()[0]
    count = 0
    for key, raw in answers.items():
        text = raw.strip()
        if not text:
            raise ValueError(f"empty answer for {key}")
        row = db.execute("SELECT * FROM questions WHERE id=?", (key,)).fetchone()
        if not row:
            raise ValueError(f"unknown question: {key}")
        if row["status"] == "answered" and row["response"] == text:
            continue
        if row["status"] != "open":
            raise ValueError(f"{key} already {row['status']}. Use guide for corrections on open projects.")
        db.execute(
            """UPDATE questions SET status='answered',response=?,finished=CURRENT_TIMESTAMP,
                      finished_turn=? WHERE id=?""",
            (text, turn, key),
        )
        note = f"{key} {row['question']}\nUser answer: {text}"
        db.execute("INSERT INTO guidance(after_turn,note) VALUES(?,?)", (turn, note))
        count += 1
    if count:
        sync_wait(db)
    return count


def unprocessed_answer(db: sqlite3.Connection) -> bool:
    return (
        available(db)
        and db.execute("""SELECT 1 FROM questions
        WHERE status='answered' AND finished_turn >= (SELECT coalesce(max(turn),0) FROM decisions)
        LIMIT 1""").fetchone()
        is not None
    )


def overview(db: sqlite3.Connection) -> tuple[str, str]:
    rows = history(db, pending=True)
    blocking = [r for r in rows if r["kind"] == "blocking"]
    return f"待答 {len(rows)} · 阻塞 {len(blocking)}", blocking[0]["question"] if blocking else ""


def describe(name: str, row: sqlite3.Row) -> str:
    kind = "阻塞" if row["kind"] == "blocking" else "非阻塞"
    lines = [
        f"## {row['id']} · {kind} · {name} · run-{row['turn']} · {row['role']} · {row['status']}",
        f"{row['asked']} UTC",
        row["question"],
    ]
    for key, label in (
        ("background", "背景"),
        ("options", "选项"),
        ("recommendation", "建议"),
        ("assumption", "当前假设"),
    ):
        if row[key]:
            lines.append(f"**{label}** {row[key]}")
    if row["finished"]:
        lines.append(f"{row['finished']} UTC · run-{row['finished_turn']} · {row['response'] or '结题归档'}")
    return "\n\n".join(lines)


def export_sheet(path: Path, items: Iterable[tuple[Path, sqlite3.Row]]) -> None:
    # Exclusive creation also protects edits made outside this process.
    with path.open("x") as file:
        file.write("# 待回答问题\n\n在每对注释之间填写回答。可多行。留空跳过。\n")
        for root, row in items:
            # Keep generated text outside the trusted answer delimiters.
            body = describe(root.name, row).replace("<!--", "&lt;!--")
            file.write(f"\n{body}\n\n<!-- answer {row['id']} -->\n\n<!-- end -->\n")


def read_sheet(path: Path) -> dict[str, str]:
    answers = {}
    key = ""
    lines: list[str] = []
    for line in path.read_text().splitlines():
        if match := re.fullmatch(r"<!-- answer (Q[0-9a-f]{16}) -->", line.strip()):
            if key or match[1] in answers:
                raise ValueError("nested or duplicate answer")
            key = match[1]
            lines = []
        elif line.strip() == "<!-- end -->":
            if not key:
                raise ValueError("unexpected end marker")
            answers[key] = "\n".join(lines).strip()
            key = ""
        elif key:
            lines.append(line)
    if key or not answers:
        raise ValueError("incomplete or empty sheet")
    return {k: v for k, v in answers.items() if v}
