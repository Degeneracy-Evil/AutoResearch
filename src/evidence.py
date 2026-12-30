"""Durable notebook, searchable archive and claim-to-run checks."""

import json
import re
import sqlite3
from pathlib import Path

from runner import Limits, publish


def refresh(db: sqlite3.Connection, root: Path) -> None:
    """Rebuild the human and agent views from committed decisions, including failures."""
    library = root / "library"
    notes = library / "notes"
    notes.mkdir(exist_ok=True)
    current = None
    for row in db.execute("SELECT turn,body FROM notebook ORDER BY turn"):
        version = notes / f"run-{row['turn']}.md"
        current = row["body"]
        if not version.exists():
            publish(version, current)
    if current:
        publish(library / "notebook.md", current)
    guidance = db.execute("SELECT * FROM guidance ORDER BY id")
    index = [(root / "idea.md").read_text(), "## Guidance"]
    index.extend(f"After run-{g['after_turn']}: {g['note']}" for g in guidance)
    index.append("## Ledger")
    report = []
    for row in db.execute("SELECT id,role,action,note,status FROM turns ORDER BY id"):
        turn = row["id"]
        title = f"## run-{turn} · {row['role']} · {row['action']}"
        if row["status"] is not None:
            title += f" · exit {row['status']}"
        index.append(f"{title}\n\n{row['note']}")
        if row["status"] is not None:
            title += f" · [output](run-{turn}/output.txt)"
            if (library / f"run-{turn}").exists():
                title += f" · [evidence](library/run-{turn}/)"
        report.append(f"{title}\n\n{row['note']}")
    publish(library / "index.md", "\n\n".join(index))
    publish(root / "report.md", "\n\n".join(report) + "\n")


def transcript(db: sqlite3.Connection, root: Path, turn: int) -> str:
    guidance = [dict(r) for r in db.execute("SELECT * FROM guidance ORDER BY id")]
    current = db.execute("SELECT body FROM notebook ORDER BY turn DESC LIMIT 1").fetchone()
    recent = []
    for row in db.execute("SELECT * FROM turns WHERE id<? ORDER BY id DESC LIMIT 6", (turn,)):
        record = dict(row)
        record["command"] = record.pop("code")
        output = record["output"] or ""
        if len(output) > 24000:
            record["output"] = output[:2000] + "\n[see full output in /library]\n" + output[-2000:]
            record["incomplete"] = True
        recent.append(record)
    return json.dumps(
        {
            "goal": (root / "idea.md").read_text(),
            "guidance": guidance,
            "memory": current[0] if current else "",
            "turn": turn,
            "limits": vars(Limits.load(root)),
            "recent": recent[::-1],
        },
        ensure_ascii=False,
    )


def supported(db: sqlite3.Connection, references: str) -> bool:
    """Verify citations, leaving scientific sufficiency to an independent reviewer."""
    measured = False
    for name in references.split(","):
        match = re.fullmatch(r"run-([1-9][0-9]*)", name.strip())
        if not match:
            return False
        row = db.execute("SELECT role,action,status FROM turns WHERE id=?", (match[1],)).fetchone()
        if not row:
            return False
        if row["action"] == "experiment" and row["status"] == 0:
            measured = True
        elif row["role"] != "review" or row["action"] != "revise":
            return False
    return measured
