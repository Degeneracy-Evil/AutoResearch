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
        return {"action": action, "note": note, "code": code}

    def runner(folder: Path) -> tuple[int, str]:
        return 0, (folder / "experiment.py").read_text()[6:-1]

    run(tmp_path, "test", 3, agent, runner)
    run(tmp_path, "test", 10, agent, runner)
    run(tmp_path, "test", 10, agent, runner)
    assert roles == ["research", "research", "research", "review", "research", "research", "review"]
    assert "supported" in (tmp_path / "report.md").read_text()


def test_review_requires_visible_distinct_successes(tmp_path: Path) -> None:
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
        return {"action": action, "note": "case", "code": code}

    run(tmp_path, "test", 10, agent, lambda _: next(results))
    assert roles == ["research"] * 9 + ["review"]
    assert (tmp_path / "run-6/output.txt").read_text() == "x" * 30000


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
            return {"action": "park", "note": "blocked", "code": ""}
        return {"action": "experiment", "note": "long experiment", "code": "print(1)"}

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
        return {"action": "experiment", "note": "run", "code": "print(1)"}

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
        return {"action": "park", "note": "finished", "code": ""}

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
        return {"action": "park", "note": "need input", "code": ""}

    run(tmp_path, "test", 3, agent)
    with database(tmp_path) as db:
        assert project(db)["state"] == "paused"
        assert [r[0] for r in db.execute("SELECT action FROM turns")] == ["superseded", "park"]
    run(tmp_path, "test", 3, agent)
    assert (tmp_path / "run-3").exists()
