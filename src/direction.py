"""Project-level research decisions, evidence boundaries and session selection."""

import sqlite3

STAGES = {
    "exploration": "Use the cheapest discriminating pilot first. Small samples, coarse bounds and negative findings are valid. Review only the scoped claim, do not demand publication-level controls.",
    "research": "Test a mechanism or novel alternative against a fair baseline. Target the uncertainty identified in the pilot, assess practical benefit and check robustness where it changes a decision.",
    "publication": "Seek reproducible evidence for publication. Check novelty, ablations, baselines, statistical uncertainty and replication. Identify remaining gaps.",
}


def setup(db: sqlite3.Connection) -> None:
    db.execute("""CREATE TABLE IF NOT EXISTS directions(
        turn INTEGER PRIMARY KEY, stage TEXT, candidate TEXT, reset INTEGER, approved INTEGER)""")


def latest(db: sqlite3.Connection) -> sqlite3.Row | None:
    if not db.execute("SELECT 1 FROM sqlite_master WHERE name='directions'").fetchone():
        return None
    row: sqlite3.Row | None = db.execute("""SELECT d.*,t.note FROM directions d JOIN turns t ON t.id=d.turn
        ORDER BY turn DESC LIMIT 1""").fetchone()
    return row


def route(db: sqlite3.Connection, managed: bool = True) -> tuple[str, str]:
    guided = db.execute("SELECT coalesce(max(after_turn),0) FROM guidance").fetchone()[0]
    rows = db.execute("""SELECT id,role,action,status FROM turns WHERE action NOT IN ('interrupted','resume_failed')
                       ORDER BY id DESC LIMIT 3""").fetchall()
    last = rows[0] if rows else None
    if last and guided < last["id"] and last["action"] in {"review", "challenge"}:
        return "review", "audit"
    if managed:
        if last and last["action"] == "accept" and last["role"] == "review" and guided < last["id"]:
            return "director", "verdict"
        if not latest(db):
            return "director", "start"
        if last and last["action"] == "consult":
            return "director", "consult"
        if last and last["role"] == "director" and last["action"] in {"wait", "park", "superseded"}:
            return "director", "replan"
        if len(rows) == 3 and all(
            r["action"] in {"retry", "continue", "revise", "retest"} or r["status"] for r in rows
        ):
            return "director", "stalled"
        if last and db.execute("SELECT budget FROM project").fetchone()[0] - last["id"] == 3:
            return "research", "wrap_up"
    return "research", "investigate"


def reserve(db: sqlite3.Connection) -> str:
    """A final review needs one additional director call. Do not strand an accepted result."""
    if not latest(db):
        return ""
    budget, used = db.execute("SELECT budget,(SELECT coalesce(max(id),0) FROM turns) FROM project").fetchone()
    if budget - used == 1 and route(db)[0] == "review":
        return "需预留评审和主管各一轮"
    return ""


def session(db: sqlite3.Connection, role: str) -> tuple[str | None, int]:
    if role == "review":
        return None, 0
    row = db.execute(
        """SELECT t.id,t.action,c.thread,c.partial FROM turns t JOIN calls c ON c.turn=t.id
                   WHERE role=? ORDER BY t.id DESC LIMIT 1""",
        (role,),
    ).fetchone()
    if (
        not row
        or not row["thread"]
        or row["partial"]
        or row["action"] in {"superseded", "interrupted", "resume_failed", "retry"}
    ):
        return None, 0
    if role == "research" and db.execute("SELECT 1 FROM directions WHERE reset AND turn>?", (row["id"],)).fetchone():
        return None, 0
    return row["thread"], row["id"]


def record(db: sqlite3.Connection, turn: int, stage: str, candidate: str, reset: bool, approved: int) -> None:
    if stage not in STAGES or approved < 0:
        raise ValueError("invalid director decision")
    db.execute("INSERT INTO directions VALUES (?,?,?,?,?)", (turn, stage, candidate.strip(), reset, approved))
