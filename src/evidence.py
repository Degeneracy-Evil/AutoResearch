"""Durable notebook, searchable archive and claim-to-run checks."""

import json
import re
import sqlite3
from pathlib import Path
from typing import TypedDict

import questions
from agents import SUMMARY
from runner import Limits, publish


def refresh(db: sqlite3.Connection, root: Path) -> None:
    """Rebuild the human and agent views from committed decisions, including failures."""
    with db:
        if not db.in_transaction:
            db.execute("BEGIN IMMEDIATE")
        write_summary(db, root)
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
    for row in db.execute("""SELECT t.id,t.role,t.action,t.note,t.status,d.refs,d.addresses
                          FROM turns t LEFT JOIN decisions d ON d.turn=t.id ORDER BY t.id"""):
        turn = row["id"]
        title = f"## run-{turn} · {row['role']} · {row['action']}"
        if row["status"] is not None:
            title += f" · exit {row['status']}"
        if row["addresses"] and row["action"] in {"experiment", "queued", "running"}:
            title += f" · 补测回应 {row['addresses']}"
        if row["refs"] and row["action"] in {"review", "accept"}:
            title += f" · 引用 {row['refs']}"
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
    for row in db.execute(
        """SELECT t.*,d.refs,d.addresses FROM turns t LEFT JOIN decisions d ON t.id=d.turn
                         WHERE t.id<? ORDER BY t.id DESC LIMIT 6""",
        (turn,),
    ):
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
            "human_questions": [dict(q) for q in questions.history(db)],
            "memory": current[0] if current else "",
            "turn": turn,
            "retests": requests(db),
            "prior_summary": latest_summary(db),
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
        elif row["role"] != "review" or row["action"] not in {"revise", "retest"}:
            return False
    return measured


class Requirement(TypedDict):
    request: str
    successful: list[str]


def requests(db: sqlite3.Connection) -> dict[str, Requirement]:
    """Keep requirements across restarts, editorial revisions, challenges and pauses."""
    required: dict[str, Requirement] = {}
    for row in db.execute("SELECT id,note FROM turns WHERE role='review' AND action='retest'"):
        key = f"run-{row['id']}"
        runs = db.execute(
            """SELECT t.id FROM turns t JOIN decisions d ON t.id=d.turn
               WHERE t.action='experiment' AND t.status=0 AND t.id>?
               AND instr(','||d.addresses||',', ','||?||',') > 0""",
            (row["id"], key),
        )
        required[key] = {"request": row["note"], "successful": [f"run-{r[0]}" for r in runs]}
    return required


def review_error(db: sqlite3.Connection, action: str, references: str) -> str:
    if not supported(db, references):
        return "Cite successful experiments using run-N references."
    cited = set(references.split(","))
    if action == "accept":
        last = db.execute("""SELECT t.action,d.refs FROM turns t LEFT JOIN decisions d ON t.id=d.turn
                            WHERE t.action NOT IN ('calling','interrupted') ORDER BY t.id DESC LIMIT 1""").fetchone()
        if not last or last["action"] != "review":
            return "A challenge is for discussion only. Address the objection before resubmission."
        if last["refs"] is not None:
            cited.intersection_update(last["refs"].split(","))
    for key, requirement in requests(db).items():
        if not cited.intersection(requirement["successful"]):
            return f"Cite a successful follow-up experiment explicitly addressing {key}, or challenge its design."
    return ""


def latest_summary(db: sqlite3.Connection) -> dict[str, str]:
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='decisions'").fetchone():
        return {}
    row = db.execute("SELECT summary FROM decisions WHERE summary IS NOT NULL ORDER BY turn DESC LIMIT 1").fetchone()
    return dict(json.loads(row[0])) if row else {}


def phase(info: sqlite3.Row, row: sqlite3.Row | None) -> str:
    if info["error"]:
        return "异常暂停" if info["state"] == "paused" else "恢复中"
    if info["state"] == "waiting":
        return "等待回答"
    if info["state"] == "closed":
        return "评审通过"
    if info["state"] == "paused":
        return "已搁置" if row and row["action"] == "park" else "已暂停"
    if not row:
        return "待启动"
    action = row["action"]
    if action == "calling":
        return "评审中" if row["role"] == "review" else "研究中"
    if action == "running":
        return "实验中"
    if action == "queued":
        return "实验排队"
    if row["id"] >= info["budget"]:
        return "预算用尽"
    return {
        "review": "待评审",
        "challenge": "异议待复核",
        "revise": "待修改",
        "retest": "待补测",
        "superseded": "待处理指导",
    }.get(action, "研究中")


def brief(text: str, limit: int) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def highlights(db: sqlite3.Connection, root: Path, row: sqlite3.Row | None) -> dict[str, str]:
    turn = row["id"] if row else 0
    fields = latest_summary(db)
    if not fields.get("研究问题"):
        fields["研究问题"] = (root / "idea.md").read_text()
    if not fields.get("进展"):
        fields["进展"] = "尚未开展实验" if not row else "尚无模型摘要。详见 report.md"
    if questions.unprocessed_answer(db):
        fields["进展"] = "已收到回答。待研究员结合新指导更新计划"
        fields.pop("需协助", None)
        fields.pop("下一步", None)
    if row and row["status"] is not None:
        result = "运行成功。待分析" if row["status"] == 0 else f"退出码 {row['status']}。待排查"
        fields["进展"] = f"run-{turn} {result}"
    if row and row["action"] == "superseded":
        fields["进展"] = "新增指导已使上一轮决定失效。等待重新判断"
    if row and row["action"] == "calling" and turn == 1:
        fields["进展"] = "首次会话进行中"
    if row and row["action"] == "accept" and fields.get("发现"):
        refs = db.execute("SELECT refs FROM decisions WHERE turn=?", (turn,)).fetchone()
        if refs and refs[0] and not re.search(r"run-\d+", fields["发现"]):
            fields["发现"] = f"{refs[0]} · {fields['发现']}"
    return fields


def write_summary(db: sqlite3.Connection, root: Path) -> None:
    """Publish while holding the project write transaction, including for CLI changes."""
    info = db.execute("SELECT * FROM project").fetchone()
    row = db.execute("SELECT id,role,action,status FROM turns ORDER BY id DESC LIMIT 1").fetchone()
    turn = row["id"] if row else 0
    state = phase(info, row)
    fields = highlights(db, root, row)
    if state == "恢复中":
        fields["进展"] = f"run-{turn} 正在重新核对容器状态"
    if state == "预算用尽":
        fields["需协助"] = "继续研究需提高总轮数"
    if state == "异常暂停":
        fields["需协助"] = brief(info["error"], 65) + "。排查后用 resume 恢复"
    if state == "评审通过":
        fields["下一步"] = "已结题"
    counts, reason = questions.overview(db)
    if reason:
        fields["需协助"] = reason
    title = f"# {state} · {turn}/{info['budget']} 轮 · {counts}"
    values = {k: " ".join(fields[k].split()) for k in SUMMARY if fields.get(k)}
    values.setdefault("需协助", "暂无")
    available = 499 - len(title) - sum(len(k) + 7 for k in values)
    # Share unused space with longer fields before truncating any one of them.
    for i, key in enumerate(sorted(values, key=lambda k: len(values[k]))):
        values[key] = brief(values[key], available // (len(values) - i))
        available -= len(values[key])
    publish(root / "summary.md", title + "".join(f"\n\n**{k}** {v}" for k, v in values.items()) + "\n")
