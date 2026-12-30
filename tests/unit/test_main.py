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
