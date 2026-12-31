"""Durable notebook, searchable archive and claim-to-run checks."""

import json
import re
import sqlite3
from pathlib import Path
from time import time
from typing import TypedDict

import direction
import questions
import usage
from agents import SUMMARY
from runner import Limits, publish


def refresh(db: sqlite3.Connection, root: Path) -> None:
    """Rebuild the human and agent views from committed decisions, including failures."""
    with db:
        if not db.in_transaction:
            db.execute("BEGIN IMMEDIATE")
        write_summary(db, root)
        write_intent(db, root)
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
    for key in ("literature", "open_questions"):
        entries = sections(db, key)
        if entries:
            publish(library / f"{key}.md", entries)
    guidance = db.execute("SELECT * FROM guidance ORDER BY id")
    index = [(root / "idea.md").read_text(), "## Guidance"]
    index.extend(f"After run-{g['after_turn']}: {g['note']}" for g in guidance)
    index.append("## Ledger")
    report = []
    for row in db.execute("""SELECT t.id,t.role,t.action,t.note,t.status,d.refs,d.addresses,p.stage
                          FROM turns t LEFT JOIN decisions d ON d.turn=t.id LEFT JOIN directions p ON p.turn=t.id ORDER BY t.id"""):
        turn = row["id"]
        title = f"## run-{turn} · {row['role']} · {row['action']}"
        if row["stage"]:
            title += f" · {row['stage']}"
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
    if direction.latest(db):
        ideas = [
            f"- run-{r[0]} · {r[1]}"
            for r in db.execute("SELECT turn,candidate FROM directions WHERE candidate!='' ORDER BY turn")
        ]
        if ideas:
            publish(root / "candidates.md", "\n".join(ideas) + "\n")
    timeline = "\n\n".join(report) + "\n"
    publish(root / "timeline.md", timeline)
    target = root / "report.md"
    final = db.execute("SELECT final_report FROM archive WHERE final_report!='' ORDER BY turn DESC LIMIT 1").fetchone()
    if final:
        if target.exists() and target.read_text() != final[0] and not (root / "report.legacy.md").exists():
            publish(root / "report.legacy.md", target.read_bytes())
        publish(target, final[0])
    elif not direction.latest(db) and db.execute("SELECT 1 FROM turns WHERE role='research'").fetchone():
        # Embedded two-role clients historically read the ledger here.
        if not target.exists() or (
            target.read_text().startswith("## run-") and db.execute("SELECT 1 FROM archive").fetchone()
        ):
            publish(target, timeline)


def sections(db: sqlite3.Connection, key: str, since: int = 0) -> str:
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='archive'").fetchone():
        return ""
    rows = db.execute("SELECT * FROM archive WHERE turn>? ORDER BY turn DESC", (since,))
    entries = []
    for row in rows:
        if row[key]:
            entries.append(f"## run-{row['turn']}\n\n{row[key]}")
            if key != "literature":
                break
    return "\n\n".join(entries[::-1])


def write_intent(db: sqlite3.Connection, root: Path) -> None:
    library = root / "library"
    library.mkdir(exist_ok=True)
    entries = ["# Original brief", (root / "idea.md").read_text(), "# User guidance"]
    entries.extend(f"After run-{r[0]}: {r[1]}" for r in db.execute("SELECT after_turn,note FROM guidance ORDER BY id"))
    entries.extend(["# Director interpretation (inferred unless confirmed)", sections(db, "intent")])
    publish(library / "intent.md", "\n\n".join(entries))


def transcript(
    db: sqlite3.Connection,
    root: Path,
    turn: int,
    *,
    resume: str | None = None,
    since: int = 0,
    reason: str = "investigate",
) -> str:
    guidance = [dict(r) for r in db.execute("SELECT * FROM guidance WHERE after_turn>=? ORDER BY id", (since,))]
    plan = direction.latest(db)
    limits = Limits.load(root)
    approved = direction.approved(db, plan)
    used, seconds = usage.spent(db)
    budget = db.execute("SELECT budget FROM project").fetchone()[0]
    current = db.execute("SELECT body FROM notebook ORDER BY turn DESC LIMIT 1").fetchone()
    accepted = []
    if reason == "verdict":
        row = db.execute("""SELECT d.refs FROM decisions d JOIN turns t ON t.id=d.turn
            WHERE t.action='accept' ORDER BY d.turn DESC LIMIT 1""").fetchone()
        if row and row[0]:
            accepted = row[0].split(",")
    recent = []
    for row in db.execute(
        """SELECT t.*,d.refs,d.addresses FROM turns t LEFT JOIN decisions d ON t.id=d.turn
                         WHERE t.id<? AND t.id>=? ORDER BY t.id DESC LIMIT ?""",
        (turn, since, -1 if resume else 6),
    ):
        record = dict(row)
        if row["id"] == since and row["action"] != "experiment":
            continue
        record["command"] = record.pop("code")
        output = record["output"] or ""
        if len(output) > 24000:
            record["output"] = output[:2000] + "\n[see full output in /library]\n" + output[-2000:]
            record["incomplete"] = True
        recent.append(record)
    return json.dumps(
        {
            "resume": resume,
            "reason": reason,
            "accepted_references": accepted,
            "stage": plan["stage"] if plan else "exploration",
            "director": dict(plan) if plan and plan["turn"] > since else None,
            "budget": {
                "turns_including_now": budget - usage.effective(db),
                "uncached_plus_output_used": used,
                "job_seconds_used": seconds,
                "approved_seconds": approved,
                "last_turns": usage.brief(db, limits),
            },
            "goal": (root / "idea.md").read_text()
            if not resume or reason not in {"investigate", "audit"}
            else "(unchanged)",
            "archive_updates": {
                key: sections(db, key, since)
                for key in ("intent", "literature", "open_questions")
                if resume or key != "literature" or reason != "investigate"
            },
            "guidance": guidance,
            "human_questions": [
                dict(q)
                for q in questions.history(db)
                if q["status"] == "open" or q["turn"] >= since or (q["finished_turn"] or 0) >= since
            ],
            "memory": current[0] if current and not resume else "",
            "turn": turn,
            "retests": requests(db),
            "prior_summary": latest_summary(db) if not resume else {},
            "limits": vars(limits),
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
    cited = set(references.split(","))
    survey = all(re.fullmatch(r"lit-[1-9][0-9]{0,17}", ref) for ref in cited)
    if survey:
        if db.execute("SELECT 1 FROM turns WHERE action='experiment'").fetchone() or not all(
            db.execute("SELECT 1 FROM archive WHERE turn=? AND literature!=''", (ref[4:],)).fetchone() for ref in cited
        ):
            return "Literature-only claims require archived lit-N entries and no experiments."
    elif not supported(db, references):
        return "Cite successful experiments using run-N references."
    if action == "accept":
        last = db.execute("""SELECT t.action,d.refs FROM turns t LEFT JOIN decisions d ON t.id=d.turn
                            WHERE t.action NOT IN ('calling','interrupted','resume_failed') ORDER BY t.id DESC LIMIT 1""").fetchone()
        if not last or last["action"] != "review":
            return "A challenge is for discussion only. Address the objection before resubmission."
        if last["refs"] is not None:
            submitted = set(last["refs"].split(","))
            if survey and cited != submitted:
                return "Audit the submitted literature references."
            cited.intersection_update(submitted)
    for key, requirement in requests(db).items():
        if not cited.intersection(requirement["successful"]):
            return f"Cite a successful follow-up experiment explicitly addressing {key}, or challenge its design."
    return ""


def latest_summary(db: sqlite3.Connection) -> dict[str, str]:
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='decisions'").fetchone():
        return {}
    row = db.execute("SELECT summary FROM decisions WHERE summary IS NOT NULL ORDER BY turn DESC LIMIT 1").fetchone()
    return dict(json.loads(row[0])) if row else {}


def phase(db: sqlite3.Connection, info: sqlite3.Row, row: sqlite3.Row | None) -> str:
    if info["error"]:
        return "异常暂停" if info["state"] == "paused" else "恢复中"
    if info["state"] == "waiting":
        return "等待回答"
    if info["state"] == "closed":
        return "已结题"
    if info["state"] == "paused":
        return "已搁置" if row and row["action"] == "park" else "已暂停"
    if not row:
        return "待启动"
    action = row["action"]
    if usage.retry_at(db, row["id"]) > time():
        return "等待重试"
    if action == "calling":
        return {"director": "主管决策中", "review": "独立评审中", "research": "研究中"}[row["role"]]
    if action == "running":
        return "实验中"
    if action == "queued":
        return "实验排队"
    if usage.effective(db) >= info["budget"]:
        return "预算用尽"
    return {
        "accept": "评审通过。待主管决策",
        "assess": "待阶段评估",
        "consult": "待主管决策",
        "review": "待评审",
        "challenge": "异议待复核",
        "revise": "待修改",
        "retest": "待补测",
        "superseded": "待处理指导",
    }.get(action, "研究中")


def brief(text: str, limit: int) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def responsibility(db: sqlite3.Connection, info: sqlite3.Row, row: sqlite3.Row | None) -> str:
    plan = direction.latest(db)
    stage = plan["stage"] if plan else "exploration"
    if row and row["action"] in {"calling", "queued", "running"}:
        owner = row["role"] if row["action"] == "calling" else "Docker"
    elif info["state"] == "active" and (not row or usage.effective(db) < info["budget"]):
        owner = direction.route(db)[0]
    else:
        owner = "—"
    names = {"exploration": "初步探索", "research": "深入研究", "publication": "论文准备"}
    return f"{names[stage]} · {owner}"


def highlights(db: sqlite3.Connection, root: Path, row: sqlite3.Row | None) -> dict[str, str]:
    turn = row["id"] if row else 0
    fields = latest_summary(db)
    if not fields.get("研究问题"):
        fields["研究问题"] = (root / "idea.md").read_text()
    if not fields.get("进展"):
        history = "timeline.md" if (root / "timeline.md").exists() else "report.md"
        fields["进展"] = "尚未开展实验" if not row else f"尚无模型摘要。详见 {history}"
    if questions.unprocessed_answer(db):
        fields["进展"] = "已收到回答。待研究员结合新指导更新计划"
        fields.pop("需协助", None)
        fields.pop("下一步", None)
    plan = direction.latest(db)
    if plan:
        fields["主管"] = sections(db, "headline").partition("\n\n")[2] or plan["note"]
        if row and row["action"] in {"proceed", "pivot"}:
            fields["进展"] = "主管已确定本阶段目标"
            fields.pop("下一步", None)
        candidate = db.execute(
            "SELECT candidate FROM directions WHERE candidate!='' ORDER BY turn DESC LIMIT 1"
        ).fetchone()
        if candidate:
            fields["候选方向"] = candidate[0]
    latest_result = db.execute("""SELECT id,status FROM turns WHERE action NOT IN
          ('calling','interrupted','superseded','resume_failed','retry') ORDER BY id DESC LIMIT 1""").fetchone()
    if latest_result and latest_result["status"] is not None:
        code = latest_result["status"]
        result = "数据已归档。待分析" if code == 0 else f"退出码 {code}。待排查"
        fields["进展"] = f"run-{latest_result['id']} {result}"
        fields["发现"] = "本轮尚无分析结论。见对应 output.txt"
        fields.pop("结论与可信度", None)
        fields.pop("下一步", None)
    if row and row["action"] == "superseded":
        fields["进展"] = "新增指导已使上一轮决定失效。等待重新判断"
    if row and row["action"] == "calling" and turn == 1:
        fields["进展"] = "首次会话进行中"
    if row and row["action"] in {"accept", "close"} and fields.get("发现") and usage.available(db):
        refs = db.execute(
            "SELECT d.refs FROM decisions d JOIN turns t ON t.id=d.turn WHERE t.action='accept' ORDER BY t.id DESC LIMIT 1"
        ).fetchone()
        if refs and refs[0] and not re.search(r"(?:run|lit)-\d+", fields["发现"]):
            fields["发现"] = f"{refs[0]} · {fields['发现']}"
    return fields


def write_summary(db: sqlite3.Connection, root: Path) -> None:
    """Publish while holding the project write transaction, including for CLI changes."""
    info = db.execute("SELECT * FROM project").fetchone()
    row = db.execute("SELECT id,role,action,status FROM turns ORDER BY id DESC LIMIT 1").fetchone()
    turn = row["id"] if row else 0
    state = phase(db, info, row)
    fields = highlights(db, root, row)
    if state == "等待重试":
        fields["进展"] = db.execute("SELECT note FROM turns WHERE id=?", (turn,)).fetchone()[0]
    if state == "恢复中":
        fields["进展"] = f"run-{turn} 正在重新核对容器状态"
    if state == "预算用尽":
        fields["需协助"] = "继续研究需提高总轮数。" + fields.get("需协助", "")
    if state == "异常暂停":
        fields["需协助"] = info["error"] + "。排查后用 resume 恢复"
    if state == "已结题":
        fields["下一步"] = "已结题"
    counts, reason = questions.overview(db)
    if reason:
        fields["需协助"] = reason
    limits = Limits.load(root)
    if info["state"] == "active" and (exhausted := usage.budget(db, limits) or direction.reserve(db)):
        fields["需协助"] = exhausted + "。用 resume 调整。" + fields.get("需协助", "")
        if not row or row["action"] not in {"calling", "queued", "running"}:
            state = exhausted
    title = f"# {state} · {responsibility(db, info, row)} · {usage.effective(db)}/{info['budget']} 轮 · {counts}\n\n{usage.brief(db, limits)}"
    values = {k: " ".join(fields[k].split()) for k in (*SUMMARY, "主管", "候选方向") if fields.get(k)}
    values.setdefault("需协助", "暂无")
    publish(root / "summary.md", title + "".join(f"\n\n**{k}** {v}" for k, v in values.items()) + "\n")
