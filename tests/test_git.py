import asyncio
from pathlib import Path

import pytest

from gitcockpit.git import AsyncGitHelper


def test_repo_detection_and_name(repo: Path, non_repo: Path) -> None:
    async def scenario() -> None:
        git = AsyncGitHelper(str(repo))
        assert await git.is_git_repo()
        assert await git.get_repo_name() == "demo"
        assert await git.get_current_branch() == "main"
        assert not await AsyncGitHelper(str(non_repo)).is_git_repo()
        assert await AsyncGitHelper(str(non_repo / "missing")).get_repo_name() == "missing"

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
        assert len(commits[0]["full_hash"]) == 40
        diff = await git.get_commit_diff(commits[0]["full_hash"])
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


def test_push_requires_confirmation_across_multiple_remotes(repo: Path, tmp_path: Path) -> None:
    from conftest import run_git

    origin = tmp_path / "origin.git"
    backup = tmp_path / "backup.git"
    for remote in (origin, backup):
        remote.mkdir()
        run_git(remote, "init", "--bare", "-b", "main")
    run_git(repo, "remote", "add", "origin", str(origin))
    run_git(repo, "remote", "add", "backup", str(backup))

    async def scenario() -> None:
        git = AsyncGitHelper(str(repo))
        assert set(await git.get_remotes()) == {"origin", "backup"}
        assert (await git.create_branch("feature/up"))[0]

        ok, out = await git.push()
        assert not ok
        assert "no upstream branch" in out.lower()
        ok_up, upstream = await git.run_git(
            "for-each-ref", "--format=%(upstream:short)", "refs/heads/feature/up"
        )
        assert ok_up and upstream == ""

        ok_set, msg = await git.push_set_upstream("backup", "feature/up")
        assert ok_set, msg
        _, upstream_after = await git.run_git(
            "for-each-ref", "--format=%(upstream:short)", "refs/heads/feature/up"
        )
        assert upstream_after == "backup/feature/up"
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

        # a.txt has local edits that would be overwritten -> fails cleanly without claiming abort
        ok, out = await git.revert("HEAD~2")
        assert not ok
        assert "aborted" not in out
        assert (await git.run_git("status", "--porcelain"))[1].count("a.txt") == 1

    asyncio.run(scenario())


def test_blame_and_file_history(repo: Path) -> None:
    outside = str((repo.parent / "outside.txt").resolve())

    async def scenario() -> None:
        git = AsyncGitHelper(str(repo))
        blame = await git.get_blame(str(repo / "a.txt"))
        assert "one" in blame
        assert "Test" in blame
        history = await git.get_file_history(str(repo / "a.txt"))
        assert "second" in history
        assert "first" in history
        assert "Blame unavailable" in await git.get_blame(str(repo / "nope.txt"))
        assert "History unavailable" in await git.get_file_history(outside)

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


def test_merge_rebase_conflicts_wait_for_manual_recovery(repo: Path) -> None:
    _diverge(repo)

    async def scenario() -> None:
        git = AsyncGitHelper(str(repo))
        for op in (git.merge, git.rebase):
            ok, out = await op("other")
            assert not ok
            assert "Inspect git status" in out
            assert op.__name__ in await git.get_in_progress_ops()
            assert (await git.run_git(op.__name__, "--abort"))[0]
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


# -----------------------------------------------------------------
# Audit Regression Tests (A01, A02, A03, A05, A08, A09, A11)
# -----------------------------------------------------------------


def test_a01_literal_discard_preserves_bracket_sibling_and_blocks_dirs(repo: Path) -> None:
    (repo / "report[1].txt").write_bytes(b"bracketed\n")
    (repo / "report1.txt").write_bytes(b"keep-sibling-bytes\n")
    folder = repo / "folder"
    folder.mkdir()
    (folder / "one.txt").write_text("1\n", encoding="utf-8")
    (folder / "two.txt").write_text("2\n", encoding="utf-8")

    async def scenario() -> None:
        git = AsyncGitHelper(str(repo))
        status_res = await git.get_status_result()
        assert status_res.ok
        paths = {e.path for e in status_res.entries}
        assert "report[1].txt" in paths
        assert "report1.txt" in paths
        assert "folder/one.txt" in paths
        assert "folder/two.txt" in paths
        assert "folder/" not in paths

        ok, msg = await git.discard("??", "report[1].txt")
        assert ok, msg
        assert not (repo / "report[1].txt").exists()
        assert (repo / "report1.txt").read_bytes() == b"keep-sibling-bytes\n"

        # Refuse directories even if passed directly
        ok_dir, err_dir = await git.discard("??", "folder")
        assert not ok_dir
        assert "directory" in err_dir.lower()
        assert (folder / "one.txt").exists()
        assert (folder / "two.txt").exists()

    asyncio.run(scenario())


def test_a02_subdirectory_launch_unicode_whitespace_and_renames(repo: Path) -> None:
    from conftest import run_git

    sub = repo / "sub"
    sub.mkdir()
    (repo / "file.txt").write_text("root-base\n", encoding="utf-8")
    (sub / "file.txt").write_text("sub-base\n", encoding="utf-8")
    (repo / "old.txt").write_text("rename-me\n", encoding="utf-8")
    run_git(repo, "add", "file.txt", "sub/file.txt", "old.txt")
    run_git(repo, "commit", "-m", "add siblings")

    (repo / "file.txt").write_text("root-edited\n", encoding="utf-8")
    (sub / "file.txt").write_text("sub-edited\n", encoding="utf-8")
    (repo / "café.txt").write_text("unicode\n", encoding="utf-8")
    (repo / "space name.txt").write_text("spaced\n", encoding="utf-8")
    run_git(repo, "mv", "old.txt", "new name.txt")

    resolved_repo = repo.resolve()

    async def scenario() -> None:
        git = AsyncGitHelper(str(sub))
        ctx = await git.resolve_context()
        assert ctx.is_work_tree
        assert ctx.worktree_root == resolved_repo

        res = await git.get_status_result()
        assert res.ok
        by_path = {e.path: e for e in res.entries}
        assert "file.txt" in by_path
        assert "sub/file.txt" in by_path
        assert "café.txt" in by_path
        assert "space name.txt" in by_path
        assert "new name.txt" in by_path
        assert by_path["new name.txt"].orig_path == "old.txt"

        # Stage root file.txt from subdirectory launch; sub/file.txt must stay unstaged
        ok, _ = await git.toggle_stage(" M", "file.txt")
        assert ok
        after = {e.path: e.status for e in (await git.get_status_result()).entries}
        assert after["file.txt"] == "M "
        assert after["sub/file.txt"] == " M"
        assert "root-edited" in await git.get_file_diff("file.txt")
        assert "sub-edited" in await git.get_file_diff("sub/file.txt")

        # Unstage rename cleanly using both paths
        rename_entry = by_path["new name.txt"]
        rename_diff = await git.get_file_diff(rename_entry.path, orig_path=rename_entry.orig_path)
        assert "rename from old.txt" in rename_diff
        assert "rename to new name.txt" in rename_diff
        ok_unstage, _ = await git.toggle_stage(
            rename_entry.status, rename_entry.path, orig_path=rename_entry.orig_path
        )
        assert ok_unstage

        # Discard unicode & whitespace files
        assert (await git.discard("??", "café.txt"))[0]
        assert (await git.discard("??", "space name.txt"))[0]
        assert not (repo / "café.txt").exists()
        assert not (repo / "space name.txt").exists()

        # Non-UTF-8 raw bytes from porcelain -z are flagged non-actionable
        bad = AsyncGitHelper._parse_porcelain_z(b"?? bad\xffname.txt\x00")
        assert len(bad) == 1
        assert not bad[0].actionable

    asyncio.run(scenario())


def test_a03_existing_conflict_preserved_and_invalid_target_not_aborted(
    repo: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import subprocess

    from conftest import run_git

    _diverge(repo)
    # Start a real conflicting merge externally and record user's manual resolution
    res = subprocess.run(
        ["git", "-C", str(repo), "merge", "other"], check=False, capture_output=True
    )
    assert res.returncode != 0
    merge_head = repo / ".git" / "MERGE_HEAD"
    assert merge_head.exists()
    resolved_bytes = b"manual-user-resolution\n"
    (repo / "a.txt").write_bytes(resolved_bytes)

    async def scenario() -> None:
        git = AsyncGitHelper(str(repo))
        ops = await git.get_in_progress_ops()
        assert "merge" in ops

        for call in (
            git.merge("other"),
            git.rebase("other"),
            git.cherry_pick("HEAD"),
            git.revert("HEAD"),
        ):
            ok, msg = await call
            assert not ok
            assert "already in progress" in msg
            assert merge_head.exists()
            assert (repo / "a.txt").read_bytes() == resolved_bytes

        # Abort externally, then test nonexistent ref does NOT claim working tree restored
        run_git(repo, "merge", "--abort")
        ok_bad, msg_bad = await git.merge("nonexistent-branch-xyz")
        assert not ok_bad
        assert "working tree restored" not in msg_bad

        # Another process starts a merge after our preflight, before our command.
        other = AsyncGitHelper(str(repo))
        orig_run = git.run_git

        async def interleave(*args: str) -> tuple[bool, str]:
            if args == ("merge", "--no-edit", "other"):
                assert not (await other.run_git(*args))[0]
                assert merge_head.exists()
                (repo / "a.txt").write_bytes(resolved_bytes)
            return await orig_run(*args)

        monkeypatch.setattr(git, "run_git", interleave)
        ok_fail, msg_fail = await git.merge("other")
        assert not ok_fail
        assert "Inspect git status" in msg_fail
        assert merge_head.exists()
        assert (repo / "a.txt").read_bytes() == resolved_bytes

    asyncio.run(scenario())


def test_a05_bare_and_failed_status_return_errors(
    repo: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from conftest import run_git

    bare = tmp_path / "bare.git"
    bare.mkdir()
    run_git(bare, "init", "--bare")

    async def scenario() -> None:
        bare_git = AsyncGitHelper(str(bare))
        assert not await bare_git.is_git_repo()
        bare_status = await bare_git.get_status_result()
        assert not bare_status.ok
        assert "bare" in bare_status.error.lower()

        clean_git = AsyncGitHelper(str(repo))
        assert (await clean_git.get_status_result()).ok

        async def fail_bytes(
            *args: str, cwd: str | None = None, max_bytes: int | None = None
        ) -> tuple[bool, bytes, bytes, bool]:
            return False, b"", b"status permission denied", False

        monkeypatch.setattr(clean_git, "run_git_bytes", fail_bytes)
        failed = await clean_git.get_status_result()
        assert not failed.ok
        assert "permission denied" in failed.error

    asyncio.run(scenario())


def test_a08_rebase_divergent_branches_and_head_check(repo: Path) -> None:
    from conftest import run_git

    run_git(repo, "stash", "-u")
    (repo / "main_only.txt").write_text("m\n", encoding="utf-8")
    run_git(repo, "add", "main_only.txt")
    run_git(repo, "commit", "-m", "main commit")

    run_git(repo, "switch", "-c", "feature", "HEAD~1")
    (repo / "feat_only.txt").write_text("f\n", encoding="utf-8")
    run_git(repo, "add", "feat_only.txt")
    run_git(repo, "commit", "-m", "feature commit")

    async def scenario() -> None:
        git = AsyncGitHelper(str(repo))
        ok_mismatch, msg_mismatch = await git.rebase("main", expected_head="main")
        assert not ok_mismatch
        assert "HEAD changed" in msg_mismatch

        main_tip_before = (await git.run_git("rev-parse", "main"))[1]
        ok_rebase, out = await git.rebase("main", expected_head="feature")
        assert ok_rebase, out
        assert await git.get_current_branch() == "feature"
        main_tip_after = (await git.run_git("rev-parse", "main"))[1]
        assert main_tip_before == main_tip_after
        assert (repo / "main_only.txt").exists()
        assert (repo / "feat_only.txt").exists()

    asyncio.run(scenario())


def test_a09_serialized_writes_and_a11_bounded_search_and_diff(
    repo: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import shutil

    from conftest import run_git

    (repo / "many.txt").write_text(
        "\n".join(f"needle line {i}" for i in range(25)) + "\n", encoding="utf-8"
    )
    run_git(repo, "add", "many.txt")
    run_git(repo, "commit", "-m", "add many")

    (repo / "bin.dat").write_bytes(b"ELF\x00\x01\x02\x03binary")
    (repo / "long.txt").write_text("x" * 20_000, encoding="utf-8")

    async def scenario() -> None:
        git = AsyncGitHelper(str(repo))
        # Concurrent tag creations serialize cleanly through _write_lock
        results = await asyncio.gather(
            git.create_tag("t1", "one"),
            git.create_tag("t2", "two"),
            git.create_tag("t3", "three"),
        )
        assert all(ok for ok, _ in results)

        monkeypatch.setattr(shutil, "which", lambda _cmd: None)
        search_res = await git.search_repo_result("needle", max_results=5)
        assert len(search_res.hits) == 5
        assert search_res.truncated

        bin_diff = await git.get_file_diff("bin.dat")
        assert "Binary file preview skipped" in bin_diff

        long_diff = await git.get_file_diff("long.txt")
        assert "line truncated" in long_diff

        # Failed staged diff reports (False, err, False)
        async def fail_bytes(
            *args: str, cwd: str | None = None, max_bytes: int | None = None
        ) -> tuple[bool, bytes, bytes, bool]:
            return False, b"", b"corrupt index", False

        monkeypatch.setattr(git, "run_git_bytes", fail_bytes)
        ok_diff, err_diff, trunc = await git.get_staged_diff()
        assert not ok_diff
        assert "corrupt index" in err_diff
        assert not trunc

    asyncio.run(scenario())


def test_large_staged_diff_and_long_search_lines(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import shutil

    from conftest import run_git

    (repo / "long.txt").write_text(
        "needle" + "x" * 90_000 + "\n" + "more data\n" * 200_000, encoding="utf-8"
    )
    run_git(repo, "add", "long.txt")
    monkeypatch.setattr(shutil, "which", lambda _: None)

    async def scenario() -> None:
        git = AsyncGitHelper(str(repo))
        async with asyncio.timeout(15):
            ok, text, cut = await git.get_staged_diff(max_bytes=16384)
            assert ok and cut and len(text) == 16384
            result = await git.search_repo_result("needle")
            assert result.hits[0][:2] == ("long.txt", 1)
            assert len(result.hits[0][2]) <= 303
            many = await git.search_repo_result("more data", max_results=2)
            assert many.truncated and len(many.hits) == 2

    asyncio.run(scenario())


def test_fixture_copies_are_independent(repo, repo_template):
    from conftest import run_git

    run_git(repo, "switch", "-c", "isolated")
    run_git(repo, "add", "new.txt")
    run_git(repo, "config", "example.value", "isolated")
    (repo / ".git" / "local_issues.json").write_text("[]", encoding="utf-8")
    (repo / "a.txt").write_text("changed", encoding="utf-8")
    assert not (repo_template / ".git" / "refs" / "heads" / "isolated").exists()
    assert not (repo_template / ".git" / "local_issues.json").exists()
    for name in (".git/index", ".git/config", "a.txt"):
        assert (repo / name).read_bytes() != (repo_template / name).read_bytes()


def test_toggle_stage_unborn_head(tmp_path: Path) -> None:
    from conftest import run_git

    fresh = tmp_path / "unborn"
    fresh.mkdir()
    run_git(fresh, "init", "-b", "main")
    (fresh / "init.txt").write_text("hello\n", encoding="utf-8")

    async def scenario() -> None:
        git = AsyncGitHelper(str(fresh))
        ok_stage, _ = await git.toggle_stage("??", "init.txt")
        assert ok_stage
        files = await git.get_status_files()
        assert files[0]["status"] == "A "

        ok_unstage, msg = await git.toggle_stage("A ", "init.txt")
        assert ok_unstage, msg
        files_after = await git.get_status_files()
        assert files_after[0]["status"] == "??"

    asyncio.run(scenario())


def test_push_tag_custom_remote(repo: Path, tmp_path: Path) -> None:
    from conftest import run_git

    bare = tmp_path / "upstream.git"
    bare.mkdir()
    run_git(bare, "init", "--bare")
    run_git(repo, "remote", "add", "upstream", str(bare))

    async def scenario() -> None:
        git = AsyncGitHelper(str(repo))
        ok_tag, _ = await git.create_tag("v1.0.0", "release")
        assert ok_tag
        ok_push, msg = await git.push_tag("v1.0.0", remote="upstream")
        assert ok_push, msg

    asyncio.run(scenario())


def test_missing_git_executable_message(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    async def missing_exec(*_args, **_kwargs):
        raise FileNotFoundError("git")

    monkeypatch.setattr(asyncio, "create_subprocess_exec", missing_exec)

    async def scenario() -> None:
        git = AsyncGitHelper(str(tmp_path))
        ctx = await git.resolve_context()
        assert not ctx.is_work_tree
        assert "not found on PATH" in ctx.error

    asyncio.run(scenario())
