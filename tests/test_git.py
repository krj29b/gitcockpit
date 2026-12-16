import asyncio
from pathlib import Path

import pytest

from gitcockpit.git import AsyncGitHelper


@pytest.fixture(autouse=True)
def git_identity(monkeypatch: pytest.MonkeyPatch) -> None:
    for var, value in {
        "GIT_AUTHOR_NAME": "Test",
        "GIT_AUTHOR_EMAIL": "test@example.com",
        "GIT_COMMITTER_NAME": "Test",
        "GIT_COMMITTER_EMAIL": "test@example.com",
    }.items():
        monkeypatch.setenv(var, value)


def test_repo_detection_and_name(repo: Path, tmp_path: Path) -> None:
    async def scenario() -> None:
        git = AsyncGitHelper(str(repo))
        assert await git.is_git_repo()
        assert await git.get_repo_name() == "demo"
        assert await git.get_current_branch() == "main"
        assert not await AsyncGitHelper(str(tmp_path)).is_git_repo()
        assert await AsyncGitHelper(str(tmp_path / "missing")).get_repo_name() == "missing"

    asyncio.run(scenario())


def test_run_git_failure_returns_error_text(repo: Path) -> None:
    async def scenario() -> None:
        ok, out = await AsyncGitHelper(str(repo)).run_git("not-a-command")
        assert not ok
        assert out

    asyncio.run(scenario())


def test_commits_and_diff(repo: Path) -> None:
    async def scenario() -> None:
        git = AsyncGitHelper(str(repo))
        commits = await git.get_commits(10)
        assert [c["subject"] for c in commits] == ["second", "first"]
        diff = await git.get_commit_diff(commits[0]["hash"])
        assert "+two" in diff
        assert "Error loading commit" in await git.get_commit_diff("deadbeef")

    asyncio.run(scenario())


def test_status_diff_and_stage_toggle(repo: Path) -> None:
    async def scenario() -> None:
        git = AsyncGitHelper(str(repo))
        files = {f["path"]: f["status"] for f in await git.get_status_files()}
        assert files == {"a.txt": " M", "new.txt": "??"}

        assert "+three" in await git.get_file_diff("a.txt")
        assert "Untracked File" in await git.get_file_diff("new.txt")
        assert await git.get_file_diff("nope.txt") == "No diff available."

        ok, msg = await git.toggle_stage(" M", "a.txt")
        assert ok
        assert msg == "Staged a.txt"
        ok, msg = await git.toggle_stage("M ", "a.txt")
        assert ok
        assert msg == "Unstaged a.txt"

    asyncio.run(scenario())


def test_commit_flow(repo: Path) -> None:
    async def scenario() -> None:
        git = AsyncGitHelper(str(repo))
        await git.toggle_stage(" M", "a.txt")
        ok, _ = await git.commit("third")
        assert ok
        assert (await git.get_commits(1))[0]["subject"] == "third"
        ok, _ = await git.commit("nothing staged")
        assert not ok

    asyncio.run(scenario())


def test_branch_lifecycle(repo: Path) -> None:
    async def scenario() -> None:
        git = AsyncGitHelper(str(repo))
        ok, _ = await git.create_branch("feature/x")
        assert ok
        assert await git.get_current_branch() == "feature/x"

        branches = await git.get_branches()
        assert {b["name"] for b in branches} == {"main", "feature/x"}
        assert next(b for b in branches if b["name"] == "feature/x")["current"]

        ok, _ = await git.switch_branch("main")
        assert ok
        ok, _ = await git.delete_branch("feature/x")
        assert ok
        assert not (await git.switch_branch("origin/HEAD"))[0]
        assert not (await git.delete_branch("missing", force=True))[0]

    asyncio.run(scenario())


def test_pull_push_without_remote_fail_cleanly(repo: Path) -> None:
    async def scenario() -> None:
        git = AsyncGitHelper(str(repo))
        assert not (await git.pull())[0]
        assert not (await git.push())[0]

    asyncio.run(scenario())
