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


def test_bulk_stage_discard_and_amend(repo: Path) -> None:
    async def scenario() -> None:
        git = AsyncGitHelper(str(repo))
        assert (await git.stage_all())[0]
        files = {f["path"]: f["status"] for f in await git.get_status_files()}
        assert files == {"a.txt": "M ", "new.txt": "A "}
        assert (await git.unstage_all())[0]
        files = {f["path"]: f["status"] for f in await git.get_status_files()}
        assert files == {"a.txt": " M", "new.txt": "??"}

        assert (await git.discard(" M", "a.txt"))[0]
        assert (await git.discard("??", "new.txt"))[0]
        assert await git.get_status_files() == []
        assert not (await git.discard("M ", "a.txt"))[0]
        ok, _ = await git.commit("amended", amend=True)
        assert ok
        commits = await git.get_commits(5)
        assert [c["subject"] for c in commits] == ["amended", "first"]
        assert (await git.get_last_commit_message()).strip() == "amended"

    asyncio.run(scenario())


def test_stash_lifecycle(repo: Path) -> None:
    async def scenario() -> None:
        git = AsyncGitHelper(str(repo))
        assert await git.get_stashes() == []
        assert (await git.stash_push("wip one"))[0]
        stashes = await git.get_stashes()
        assert len(stashes) == 1
        assert stashes[0]["ref"] == "stash@{0}"
        assert "wip one" in stashes[0]["message"]
        assert "+three" in await git.stash_show("stash@{0}")
        assert "Error loading" in await git.stash_show("stash@{9}")

        assert (await git.stash_apply("stash@{0}"))[0]
        assert (await git.stash_drop("stash@{0}"))[0]
        assert await git.get_stashes() == []
        assert (await git.stash_push())[0]
        assert (await git.stash_pop("stash@{0}"))[0]
        assert await git.get_stashes() == []

    asyncio.run(scenario())


def test_push_sets_upstream_and_fetch(repo: Path, tmp_path: Path) -> None:
    from conftest import run_git

    remote = tmp_path / "remote.git"
    remote.mkdir()
    run_git(remote, "init", "--bare", "-b", "main")
    run_git(repo, "remote", "add", "origin", str(remote))

    async def scenario() -> None:
        git = AsyncGitHelper(str(repo))
        assert (await git.create_branch("feature/up"))[0]
        ok, out = await git.push()
        assert ok, out
        ok, upstream = await git.run_git(
            "for-each-ref", "--format=%(upstream:short)", "refs/heads/feature/up"
        )
        assert ok
        assert upstream == "origin/feature/up"
        assert (await git.fetch())[0]

    asyncio.run(scenario())


def test_branch_sync_counters(repo: Path, tmp_path: Path) -> None:
    from conftest import run_git

    remote = tmp_path / "remote.git"
    remote.mkdir()
    run_git(remote, "init", "--bare", "-b", "main")
    run_git(repo, "remote", "add", "origin", str(remote))
    run_git(repo, "push", "-u", "origin", "main")
    run_git(repo, "stash", "-u")
    (repo / "b.txt").write_text("b\n", encoding="utf-8")
    run_git(repo, "add", "b.txt")
    run_git(repo, "commit", "-m", "local only")

    async def scenario() -> None:
        git = AsyncGitHelper(str(repo))
        main = next(b for b in await git.get_branches() if b["name"] == "main")
        assert main["sync"] == "ahead 1"
        assert main["subject"] == "local only"

    asyncio.run(scenario())


def test_cherry_pick_and_revert(repo: Path) -> None:
    from conftest import run_git

    run_git(repo, "switch", "-c", "feature")
    (repo / "b.txt").write_text("b\n", encoding="utf-8")
    run_git(repo, "add", "b.txt")
    run_git(repo, "commit", "-m", "add b")
    run_git(repo, "switch", "main")

    async def scenario() -> None:
        git = AsyncGitHelper(str(repo))
        ok, out = await git.run_git("rev-parse", "--short", "feature")
        assert ok
        ok, out = await git.cherry_pick(out)
        assert ok, out
        assert (repo / "b.txt").exists()
        ok, out = await git.revert("HEAD")
        assert ok, out
        assert not (repo / "b.txt").exists()

        # a.txt has local edits that the revert would overwrite -> fails and aborts cleanly
        ok, out = await git.revert("HEAD~2")
        assert not ok
        assert "aborted" in out
        assert (await git.run_git("status", "--porcelain"))[1].count("a.txt") == 1

    asyncio.run(scenario())


def test_blame_and_file_history(repo: Path) -> None:
    async def scenario() -> None:
        git = AsyncGitHelper(str(repo))
        blame = await git.get_blame(str(repo / "a.txt"))
        assert "one" in blame
        assert "Test" in blame
        history = await git.get_file_history(str(repo / "a.txt"))
        assert "second" in history
        assert "first" in history
        assert "Blame unavailable" in await git.get_blame(str(repo / "nope.txt"))
        assert "History unavailable" in await git.get_file_history("C:/outside/x.txt")

    asyncio.run(scenario())


def test_commit_pagination(repo: Path) -> None:
    async def scenario() -> None:
        git = AsyncGitHelper(str(repo))
        assert [c["subject"] for c in await git.get_commits(1)] == ["second"]
        assert [c["subject"] for c in await git.get_commits(1, skip=1)] == ["first"]
        assert await git.get_commits(1, skip=5) == []

    asyncio.run(scenario())


def test_tag_lifecycle(repo: Path, tmp_path: Path) -> None:
    from conftest import run_git

    remote = tmp_path / "remote.git"
    remote.mkdir()
    run_git(remote, "init", "--bare", "-b", "main")
    run_git(repo, "remote", "add", "origin", str(remote))

    async def scenario() -> None:
        git = AsyncGitHelper(str(repo))
        assert await git.get_tags() == []
        assert (await git.create_tag("v1", "release one"))[0]
        assert (await git.create_tag("v2", ""))[0]
        assert not (await git.create_tag("v1", "dup"))[0]
        tags = await git.get_tags()
        assert {t["name"] for t in tags} == {"v1", "v2"}
        assert next(t for t in tags if t["name"] == "v1")["subject"] == "release one"
        assert "release one" in await git.show_tag("v1")
        assert "Error loading tag" in await git.show_tag("nope")
        ok, out = await git.push_tag("v1")
        assert ok, out
        assert (await git.delete_tag("v1"))[0]
        assert [t["name"] for t in await git.get_tags()] == ["v2"]

    asyncio.run(scenario())


def _diverge(repo: Path) -> None:
    from conftest import run_git

    run_git(repo, "stash", "-u")
    run_git(repo, "switch", "-c", "other", "HEAD~1")
    (repo / "a.txt").write_text("conflicting\n", encoding="utf-8")
    run_git(repo, "commit", "-am", "other change")
    run_git(repo, "switch", "main")


def test_merge_rebase_conflicts_abort_cleanly(repo: Path) -> None:
    _diverge(repo)

    async def scenario() -> None:
        git = AsyncGitHelper(str(repo))
        for op in (git.merge, git.rebase):
            ok, out = await op("other")
            assert not ok
            assert "aborted" in out
            assert await git.get_status_files() == []
        assert await git.get_current_branch() == "main"

    asyncio.run(scenario())


def test_merge_success_and_reset_modes(repo: Path) -> None:
    from conftest import run_git

    run_git(repo, "stash", "-u")
    run_git(repo, "switch", "-c", "feat", "HEAD~1")
    (repo / "b.txt").write_text("b\n", encoding="utf-8")
    run_git(repo, "add", "b.txt")
    run_git(repo, "commit", "-m", "feat work")
    run_git(repo, "switch", "main")

    async def scenario() -> None:
        git = AsyncGitHelper(str(repo))
        ok, out = await git.merge("feat")
        assert ok, out
        assert (repo / "b.txt").exists()

        assert not (await git.reset("bogus", "HEAD"))[0]
        assert (await git.reset("soft", "HEAD~1"))[0]
        assert {f["path"] for f in await git.get_status_files()} == {"b.txt"}
        assert (await git.reset("mixed", "HEAD"))[0]
        assert (await git.reset("hard", "HEAD~1"))[0]
        assert [c["subject"] for c in await git.get_commits(5)] == ["first"]

    asyncio.run(scenario())


def test_search_repo_and_scan_todos(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import shutil

    from conftest import run_git

    (repo / "notes.py").write_text("# TODO: first\n# FIXME: second\n", encoding="utf-8")
    run_git(repo, "add", "notes.py")
    run_git(repo, "commit", "-m", "add notes")

    async def scenario() -> None:
        git = AsyncGitHelper(str(repo))
        assert await git.search_repo("   ") == []
        todos = await git.scan_todos()
        assert [(p, ln) for p, ln, _ in todos] == [("notes.py", 1), ("notes.py", 2)]

        hits = await git.search_repo("FIXME")
        assert hits and hits[0][:2] == ("notes.py", 2)

        monkeypatch.setattr(shutil, "which", lambda _cmd: None)
        fallback_hits = await git.search_repo("FIXME")
        assert fallback_hits and fallback_hits[0][:2] == ("notes.py", 2)

    asyncio.run(scenario())
