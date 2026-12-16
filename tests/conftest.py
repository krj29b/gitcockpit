import subprocess
from pathlib import Path

import pytest

GIT_ENV_ARGS = [
    "-c",
    "user.name=Test",
    "-c",
    "user.email=test@example.com",
    "-c",
    "commit.gpgsign=false",
]


def run_git(repo: Path, *args: str) -> None:
    subprocess.run(["git", *GIT_ENV_ARGS, "-C", str(repo), *args], check=True, capture_output=True)


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    """A real git repo with two commits and one modified + one untracked file."""
    path = tmp_path / "demo"
    path.mkdir()
    run_git(path, "init", "-b", "main")
    (path / "a.txt").write_text("one\n", encoding="utf-8")
    run_git(path, "add", "a.txt")
    run_git(path, "commit", "-m", "first")
    (path / "a.txt").write_text("one\ntwo\n", encoding="utf-8")
    run_git(path, "commit", "-am", "second")
    (path / "a.txt").write_text("one\ntwo\nthree\n", encoding="utf-8")
    (path / "new.txt").write_text("untracked\n", encoding="utf-8")
    return path
