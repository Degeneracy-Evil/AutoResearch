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
