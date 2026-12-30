"""Exercise the loop offline, including a rejected comparison and a restart."""

from pathlib import Path

from main import run


def test_loop(tmp_path: Path) -> None:
    replies = iter(
        [
            ("experiment", "baseline", "print(10)"),
            ("experiment", "candidate", "print(8)"),
            ("review", "20% gain", ""),
            ("revise", "unequal inputs", ""),
            ("experiment", "paired samples", "print(10, 11)"),
            ("review", "no gain", ""),
            ("accept", "supported", ""),
        ]
    )
    roles = []

    def agent(role: str, context: str, folder: Path) -> dict[str, str]:
        assert folder.is_dir()
        roles.append(role)
        action, note, code = next(replies)
        if note == "paired samples":
            assert "unequal inputs" in context
        ids = "run-1,run-2" if folder.name == "run-3" else "run-5"
        return {"action": action, "note": note, "command": code, "references": ids}

    def runner(folder: Path) -> tuple[int, str]:
        return 0, (folder.parent / "library" / folder.name / "command.sh").read_text()[6:-1]

    run(tmp_path, "test", 3, agent, runner)
    run(tmp_path, "test", 10, agent, runner)
    run(tmp_path, "test", 10, agent, runner)
    assert roles == ["research", "research", "research", "review", "research", "research", "review"]
    assert "supported" in (tmp_path / "report.md").read_text()


def test_review_requires_valid_run_references(tmp_path: Path) -> None:
    scripts = iter(["print(1)", "# changed\nprint(1)", "", "print(2)", "", "print(3)", "", "print(4)", "", ""])
    results = iter([(0, "first"), (0, "first"), (7, "ticket 42"), (0, "x" * 30000), (0, "last")])
    roles = []

    def agent(role: str, context: str, folder: Path) -> dict[str, str]:
        roles.append(role)
        if folder.name == "run-5":
            assert "ticket 42" in context and '"status": 7' in context
        if folder.name == "run-7":
            assert '"incomplete": true' in context
        code = next(scripts)
        action = "accept" if role == "review" else "experiment" if code else "review"
        refs = {"run-3": "", "run-5": "run-1,run-4", "run-7": "run-99"}.get(folder.name, "run-6,run-8")
        return {"action": action, "note": "case", "command": code, "references": refs}

    run(tmp_path, "test", 10, agent, lambda _: next(results))
    assert roles == ["research"] * 9 + ["review"]
    assert (tmp_path / "run-6/output.txt").read_text() == "x" * 30000
    assert (tmp_path / "library/run-6/output.txt").read_text() == "x" * 30000


def test_overlapping_projects(tmp_path: Path) -> None:
    from threading import Event

    from main import database, prepare, schedule

    for name in ("a", "b"):
        prepare(tmp_path / name, name, 1, new=True)
    running = Event()
    other_session = Event()

    def agent(_role: str, _context: str, folder: Path) -> dict[str, str]:
        if folder.parent.name == "b":
            assert running.wait(5)
            other_session.set()
            return {"action": "park", "note": "blocked", "command": ""}
        return {"action": "experiment", "note": "long experiment", "command": "print(1)"}

    def runner(_folder: Path) -> tuple[int, str]:
        running.set()
        assert other_session.wait(5)
        return 0, "done"

    schedule(tmp_path, agent=agent, runner=runner)
    schedule(tmp_path, agent=agent, runner=runner)
    with database(tmp_path / "a") as db:
        assert db.execute("SELECT COUNT(*),output FROM turns").fetchone()[:] == (1, "done")
    with database(tmp_path / "b") as db:
        assert db.execute("SELECT state FROM project").fetchone()[0] == "paused"


def test_recover_unsettled_job(tmp_path: Path) -> None:
    import pytest

    from main import database

    attempts = []

    def agent(_role: str, _context: str, _folder: Path) -> dict[str, str]:
        return {"action": "experiment", "note": "run", "command": "print(1)"}

    def runner(folder: Path) -> tuple[int, str]:
        attempts.append((folder / "job.txt").read_text())
        if len(attempts) == 1:
            raise RuntimeError("Docker unavailable")
        return 0, "collected"

    with pytest.raises(RuntimeError, match="Docker unavailable"):
        run(tmp_path, "test", 1, agent, runner)
    run(tmp_path, "test", 1, agent, runner)
    assert len(attempts) == 2 and attempts[0] == attempts[1]
    with database(tmp_path) as db:
        assert db.execute("SELECT COUNT(*),status FROM turns").fetchone()[:] == (1, 0)


def test_bad_project_does_not_stop_queue(tmp_path: Path) -> None:
    import pytest

    from main import prepare, schedule

    damaged = tmp_path / "a"
    damaged.mkdir()
    (damaged / "submitted").touch()
    (damaged / "state.db").write_bytes(b"invalid SQLite database")
    good = tmp_path / "b"
    prepare(good, "good", 1, new=True)

    def agent(_role: str, _context: str, folder: Path) -> dict[str, str]:
        assert folder.parent == good
        return {"action": "park", "note": "finished", "command": ""}

    with pytest.raises(RuntimeError, match="not a database"):
        schedule(tmp_path, agent=agent)
    assert "finished" in (good / "report.md").read_text()


def test_guidance_supersedes_park_and_park_can_resume(tmp_path: Path) -> None:
    from main import database, project

    def agent(_role: str, context: str, folder: Path) -> dict[str, str]:
        if folder.name == "run-1":
            with database(tmp_path) as db, db:
                db.execute("INSERT INTO guidance(after_turn,note) VALUES(1,'reconsider')")
        else:
            assert "reconsider" in context
        return {"action": "park", "note": "need input", "command": ""}

    run(tmp_path, "test", 3, agent)
    with database(tmp_path) as db:
        assert project(db)["state"] == "paused"
        assert [r[0] for r in db.execute("SELECT action FROM turns")] == ["superseded", "park"]
    run(tmp_path, "test", 3, agent)
    assert (tmp_path / "run-3").exists()


def test_new_guidance_invalidates_acceptance(tmp_path: Path) -> None:
    from main import database, project

    def agent(role: str, context: str, folder: Path) -> dict[str, str]:
        if folder.name == "run-1":
            (tmp_path / "work/method.R").write_text("first")
            return {"action": "experiment", "note": "collect", "command": "Rscript method.R", "memory": "open issue"}
        assert "open issue" in context
        if folder.name == "run-2":
            (tmp_path / "work/method.R").write_text("second")
            return {"action": "review", "note": "result", "command": "", "references": "run-1"}
        if role == "review":
            with database(tmp_path) as db, db:
                db.execute("INSERT INTO guidance(after_turn,note) VALUES(3,'measure variance')")
            return {"action": "accept", "note": "ok", "command": "", "references": "run-1"}
        assert "measure variance" in context
        return {"action": "continue", "note": "replan", "command": ""}

    run(tmp_path, "test", 4, agent, lambda _: (0, "measured"))
    with database(tmp_path) as db:
        assert project(db)["state"] == "active"
        assert [r[0] for r in db.execute("SELECT action FROM turns")] == [
            "experiment",
            "review",
            "superseded",
            "continue",
        ]
    assert (tmp_path / "library/run-1/source/method.R").read_text() == "first"


def test_inspection_error_is_reconciled(tmp_path: Path) -> None:
    from unittest.mock import patch

    from main import database, pending, prepare, recover

    prepare(tmp_path, "experiment", 1)
    folder = tmp_path / "run-1"
    folder.mkdir()
    (folder / "container.txt").write_text("recorded-id")
    with database(tmp_path) as db, db:
        recover(db, tmp_path)
        db.execute("INSERT INTO turns(role,action,note) VALUES('research','running','job')")
        db.execute("UPDATE project SET error='lost response'")
        db.execute("INSERT INTO failures VALUES(1,datetime(100, 'unixepoch'),'lost response')")
        with patch("main.time", return_value=101):
            assert pending(tmp_path, db) == "reserved"
        with patch("main.time", return_value=116):
            assert pending(tmp_path, db) == "recover"
        with patch("main.time", return_value=4000):
            assert pending(tmp_path, db) is None


def test_older_evidence_remains_searchable(tmp_path: Path) -> None:
    from evidence import refresh, transcript
    from main import database, prepare, recover

    prepare(tmp_path, "initial direction", 100)
    with database(tmp_path) as db, db:
        recover(db, tmp_path)
        db.execute("INSERT INTO turns(role,action,note) VALUES('research','continue','early negative finding')")
        db.execute("INSERT INTO notebook VALUES(1, 'Retry only with a longer series')")
        db.execute("INSERT INTO guidance(after_turn,note) VALUES (1,'avoid leakage')")
        db.executemany(
            "INSERT INTO turns(role,action,note) VALUES('research','continue',?)", [(str(i),) for i in range(80)]
        )
        refresh(db, tmp_path)
        context = transcript(db, tmp_path, 82)
        assert "Retry only" in context and "avoid leakage" in context
        assert "early negative finding" in (tmp_path / "library/index.md").read_text()
        assert "Retry only" in (tmp_path / "library/notes/run-1.md").read_text()


def test_methods_review_is_context_not_a_measurement(tmp_path: Path) -> None:
    from evidence import supported
    from main import database, prepare

    prepare(tmp_path, "study", 8)
    with database(tmp_path) as db, db:
        db.executemany(
            "INSERT INTO turns(role,action,status) VALUES(?,?,?)",
            [("research", "experiment", 0), ("review", "revise", None), ("research", "experiment", 7)],
        )
        assert supported(db, "run-1,run-2")
        assert not supported(db, "run-2")
        assert not supported(db, "run-1,run-2,run-3")


def test_blocking_questions_survive_restart_and_manual_pause(tmp_path: Path) -> None:
    from argparse import Namespace

    import questions
    from main import control, database, pending, prepare, project, schedule

    root = tmp_path / "study"
    prepare(root, "unclear", 3, new=True)
    calls = []

    def ask(role: str, context: str, folder: Path) -> dict[str, object]:
        calls.append(role)
        if folder.name == "run-1":
            prompts = [
                dict.fromkeys(questions.FIELDS, "") | {"kind": "blocking", "question": q} for q in ("goal", "data")
            ]
            return {"action": "wait", "command": "", "note": "need input", "questions": prompts}
        assert "intent" in context and "dataset" in context
        return {"action": "park", "command": "", "note": "done"}

    schedule(tmp_path, agent=ask)
    schedule(tmp_path, agent=ask)
    with database(root) as db, db:
        assert project(db)["state"] == "waiting" and calls == ["research"]
        first, second = questions.history(db)
        assert questions.answer(db, {first["id"]: "intent"}) == 1
        assert pending(root, db) is None
    control(root, "pause", Namespace())
    with database(root) as db, db:
        assert questions.answer(db, {second["id"]: "dataset"}) == 1
        assert project(db)["state"] == "paused"
        assert pending(root, db) is None
    control(root, "resume", Namespace(turns=None))
    schedule(tmp_path, agent=ask)
    assert calls == ["research", "research"]


def test_answer_during_review_and_self_resolution(tmp_path: Path) -> None:
    import json

    import questions
    from main import database, project

    def agent(role: str, context: str, folder: Path) -> dict[str, object]:
        items = json.loads(context)["human_questions"]
        if folder.name == "run-1":
            prompts = [
                dict.fromkeys(questions.FIELDS, "")
                | {"kind": "optional", "question": q, "recommendation": "A", "assumption": "A"}
                for q in ("scope", "unit", "audience")
            ]
            return {"action": "experiment", "note": "measure", "command": "echo A", "questions": prompts}
        if folder.name == "run-3":
            assert role == "review"
            with database(tmp_path) as db, db:
                questions.answer(db, {items[0]["id"]: "B"})
            return {"action": "accept", "note": "old", "references": "run-1", "command": ""}
        if folder.name == "run-4":
            assert role == "research" and items[0]["response"] == "B" and "superseded" in context
            return {
                "action": "review",
                "note": "updated",
                "references": "run-1",
                "command": "",
                "resolutions": [{"id": items[1]["id"], "reason": "unit in metadata"}],
            }
        return {
            "action": "accept" if role == "review" else "review",
            "note": "ok",
            "references": "run-1",
            "command": "",
        }

    run(tmp_path, "experiment", 6, agent, lambda _: (0, "observed"))
    with database(tmp_path) as db:
        assert project(db)["state"] == "closed"
        assert [q["status"] for q in questions.history(db)] == ["answered", "resolved", "archived"]
        assert db.execute("SELECT count(*) FROM turns").fetchone()[0] == 5


def test_review_wait_and_batch_replay(tmp_path: Path) -> None:
    import sys
    from unittest.mock import patch

    import pytest

    import questions
    from main import database, main, pending, prepare, project, schedule

    queue = tmp_path / "queue"
    for name in ("first", "second"):
        prepare(queue / name, "measure", 5, new=True)

    def ask(role: str, _context: str, folder: Path) -> dict[str, object]:
        if role == "review":
            q = dict.fromkeys(questions.FIELDS, "") | {"kind": "blocking", "question": "Which target?"}
            return {"action": "wait", "command": "", "note": "target unknown", "questions": [q]}
        if folder.name == "run-1":
            return {"action": "experiment", "command": "echo 1", "note": "measure"}
        return {"action": "review", "command": "", "references": "run-1", "note": "measured"}

    def cli(*args: str) -> None:
        with patch("main.QUEUE", queue), patch.object(sys, "argv", ["lab", *args]):
            main()

    schedule(queue, agent=ask, runner=lambda _: (0, "1"))
    sheet = tmp_path / "sheet.md"
    cli("questions", "--export", str(sheet))
    text = sheet.read_text()
    assert text.count("· review · open") == 2
    filled = text.replace("\n\n<!-- end -->", "\n目标 A\n按天计算\n<!-- end -->")
    sheet.write_text(filled)
    with pytest.raises(SystemExit):
        cli("questions", "--export", str(sheet))
    assert sheet.read_text() == filled
    for _ in range(2):
        cli("answer", "--import", str(sheet))
    for name in ("first", "second"):
        with database(queue / name) as db:
            assert project(db)["state"] == "active"
            assert pending(queue / name, db) == "model"
            assert questions.history(db)[0]["response"] == "目标 A\n按天计算"
            assert db.execute("SELECT count(*) FROM guidance").fetchone()[0] == 1
