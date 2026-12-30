"""Single-project research loop. Each completed turn is a durable checkpoint."""

import argparse
import fcntl
import json
import sqlite3
import subprocess
from collections.abc import Callable
from contextlib import closing
from pathlib import Path

from agents import decide
from evidence import ready, transcript
from runner import execute

Agent = Callable[[str, str, Path], dict[str, str]]
Runner = Callable[[Path], tuple[int, str]]


def history(db: sqlite3.Connection) -> list[sqlite3.Row]:
    return db.execute("SELECT * FROM turns ORDER BY id").fetchall()


def advance(db: sqlite3.Connection, root: Path, agent: Agent, runner: Runner) -> None:
    rows = history(db)
    completed = [row for row in rows if row["action"] != "interrupted"]
    role = "review" if completed and completed[-1]["action"] == "review" else "research"
    brief = (root / "idea.md").read_text()
    with db:
        cursor = db.execute("INSERT INTO turns(role, action, note) VALUES (?, 'interrupted', 'unfinished')", (role,))
        turn = cursor.lastrowid
    folder = root / f"run-{turn}"
    folder.mkdir()
    prompt, _ = transcript(brief, rows)
    reply = agent(role, prompt, folder)
    (folder / "action.json").write_text(json.dumps(reply, ensure_ascii=False, indent=2))
    action, note, code = reply["action"], reply["note"], reply["code"]
    status, output = None, None
    if action == "experiment":
        (folder / "experiment.py").write_text(code)
        status, output = runner(folder)
        (folder / "output.txt").write_text(output)
    elif action == "review":
        _, evidence = transcript(brief, history(db))
        if not ready(rows, evidence):
            action, note = (
                "retry",
                "Run a successful follow-up. Need two distinct scripts with complete, concise output.",
            )
    with db:
        db.execute(
            "UPDATE turns SET action=?, note=?, code=?, status=?, output=? WHERE id=?",
            (action, note, code, status, output, turn),
        )
    print(f"{turn} {role} {action} {note}", flush=True)


def run(root: Path, brief: str, limit: int, agent: Agent = decide, runner: Runner = execute) -> None:
    if not brief.strip() or limit < 1:
        raise ValueError("provide a nonempty idea and a positive total turn limit")
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    with (root / "lock").open("w") as lock, closing(sqlite3.connect(root / "state.db")) as db:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        idea = root / "idea.md"
        if idea.exists() and idea.read_text() != brief:
            raise ValueError("idea changed, use a new project directory")
        if not idea.exists():
            idea.write_text(brief)
        db.row_factory = sqlite3.Row
        db.execute(
            "CREATE TABLE IF NOT EXISTS turns (id INTEGER PRIMARY KEY, role TEXT, action TEXT, "
            "note TEXT, code TEXT, status INTEGER, output TEXT)"
        )
        while True:
            rows = history(db)
            if rows and rows[-1]["action"] in {"accept", "park"}:
                break
            if len(rows) >= limit:
                print("Turn budget exhausted. Raise --turns to continue.")
                break
            advance(db, root, agent, runner)
        summary = [f"## {r['id']} · {r['role']} · {r['action']}\n\n{r['note']}" for r in rows]
        (root / "report.md").write_text("\n\n".join(summary) + "\n")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("idea", type=Path, nargs="?")
    parser.add_argument("--project", type=Path, help="default: .lab/<idea stem>")
    parser.add_argument("--turns", type=int, default=10, help="total session cap, including previous runs")
    args = parser.parse_args()
    if args.idea is None:
        parser.print_help()
        return
    try:
        run(args.project or Path(".lab") / args.idea.stem, args.idea.read_text(), args.turns)
    except (OSError, ValueError, RuntimeError, sqlite3.Error, subprocess.SubprocessError) as exc:
        parser.exit(1, f"lab: {exc}\n")


if __name__ == "__main__":
    main()
