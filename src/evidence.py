"""Select complete recent evidence for fresh model sessions."""

import ast
import json
import sqlite3
from collections.abc import Sequence

MAX_TRANSCRIPT = 96_000
MAX_OUTPUT_CHARS = 24_000


def transcript(brief: str, rows: Sequence[sqlite3.Row], guidance: str = "") -> tuple[str, list[sqlite3.Row]]:
    history = []
    evidence = []
    remaining = MAX_TRANSCRIPT
    for row in reversed(rows):
        record = dict(row)
        output = record["output"] or ""
        if len(output) > MAX_OUTPUT_CHARS:
            record["output"] = output[:2000] + "\n[... omitted ...]\n" + output[-2000:]
            record["incomplete"] = True
        size = len(json.dumps(record, ensure_ascii=False))
        if size > remaining:
            history.append({"omitted_through_run": row["id"]})
            break
        remaining -= size
        history.append(record)
        if row["status"] == 0 and not record.get("incomplete"):
            evidence.append(row)
    else:
        if rows and rows[0]["id"] > 1:
            history.append({"omitted_through_run": rows[0]["id"] - 1})
    payload = {"idea": brief, "guidance": guidance, "history": history[::-1]}
    return json.dumps(payload, ensure_ascii=False), evidence


def distinct(evidence: list[sqlite3.Row]) -> bool:
    scripts = set()
    for row in evidence:
        try:
            scripts.add(ast.dump(ast.parse(row["code"])))
        except (SyntaxError, ValueError, RecursionError):
            return False
    return len(scripts) >= 2
