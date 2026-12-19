from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from gitcockpit.issues import (
    IssueStoreCorruptError,
    IssueStoreUnavailableError,
    LocalIssueStore,
)


def test_store_uses_git_dir_when_present(repo: Path) -> None:
    store = LocalIssueStore(str(repo))
    assert store.is_available
    assert store.store_path == (repo / ".git" / "local_issues.json").resolve()


def test_store_disabled_outside_git_repo(non_repo: Path) -> None:
    store = LocalIssueStore(str(non_repo))
    assert not store.is_available
    assert store.store_path is None
    with pytest.raises(IssueStoreUnavailableError):
        store.load()
    with pytest.raises(IssueStoreUnavailableError):
        store.add_issue("Blocked", "no repo")
    assert not (non_repo / "local_issues.json").exists()


def test_add_and_toggle_roundtrip(repo: Path) -> None:
    store = LocalIssueStore(str(repo))
    assert store.load() == []

    first = store.add_issue("Crash", "details", "bug")
    second = store.add_issue("Idea", "", "feature")
    assert (first["id"], second["id"]) == (1, 2)
    assert first["status"] == "open"

    assert store.toggle_status(1)
    assert store.load()[0]["status"] == "closed"
    assert store.toggle_status(1)
    assert store.load()[0]["status"] == "open"
    assert not store.toggle_status(99)  # unknown id is a no-op
    assert len(store.load()) == 2


def test_corrupt_and_invalid_store_raises_and_preserves_bytes(repo: Path) -> None:
    store = LocalIssueStore(str(repo))
    assert store.store_path is not None

    for bad_bytes in (
        b"{not json",
        b"{}",
        b'[{"id": "bad", "title": "x", "status": "open"}]',
        b'[{"id": 1, "title": "a", "status": "open"}, {"id": 1, "title": "b", "status": "open"}]',
    ):
        store.store_path.write_bytes(bad_bytes)
        with pytest.raises(IssueStoreCorruptError):
            store.load()
        with pytest.raises(IssueStoreCorruptError):
            store.add_issue("Should not overwrite", "details")
        assert store.store_path.read_bytes() == bad_bytes


def test_update_and_delete_issue(repo: Path) -> None:
    store = LocalIssueStore(str(repo))
    first = store.add_issue("Old", "body", "bug")
    store.add_issue("Keep", "stay", "task")

    assert store.update_issue(first["id"], "New", "updated", "feature")
    assert not store.update_issue(999, "X", "Y")
    loaded = store.load()
    assert loaded[0]["title"] == "New"
    assert loaded[0]["body"] == "updated"
    assert loaded[0]["label"] == "feature"

    assert store.delete_issue(first["id"])
    assert not store.delete_issue(999)
    assert [i["title"] for i in store.load()] == ["Keep"]

    store.save(
        [
            {
                "id": 10,
                "title": "Saved directly",
                "body": "",
                "label": "task",
                "status": "open",
                "source": "local",
            }
        ]
    )
    assert [i["id"] for i in store.load()] == [10]


def test_linked_worktree_and_nested_launch_exclude_notes_from_stage_all(
    repo: Path, tmp_path: Path
) -> None:
    import asyncio

    from conftest import run_git
    from gitcockpit.git import AsyncGitHelper

    sub = repo / "sub"
    sub.mkdir()
    wt = tmp_path / "linked-wt"
    run_git(repo, "worktree", "add", str(wt), "-b", "wt-branch")

    # Sync relative gitdir: file discovery works across platforms
    rel_wt = tmp_path / "rel-wt"
    rel_wt.mkdir()
    rel_gitdir = tmp_path / "rel-gitdir"
    rel_gitdir.mkdir()
    (rel_wt / ".git").write_text("gitdir: ../rel-gitdir\n", encoding="utf-8")
    rel_store = LocalIssueStore(str(rel_wt))
    assert rel_store.store_path == (rel_gitdir / "local_issues.json").resolve()

    async def scenario() -> None:
        sub_git = AsyncGitHelper(str(sub))
        sub_ctx = await sub_git.resolve_context()
        sub_store = LocalIssueStore(git_dir=sub_ctx.git_dir, worktree_root=sub_ctx.worktree_root)
        assert sub_store.store_path == (repo / ".git" / "local_issues.json").resolve()
        sub_store.add_issue("Sub task", "private")

        wt_git = AsyncGitHelper(str(wt))
        wt_ctx = await wt_git.resolve_context()
        wt_store = LocalIssueStore(git_dir=wt_ctx.git_dir, worktree_root=wt_ctx.worktree_root)
        assert wt_store.is_available
        assert wt_store.store_path is not None
        assert "worktrees" in wt_store.store_path.parts
        assert wt_store.store_path != sub_store.store_path
        wt_store.add_issue("Worktree note", "isolated")

        for g in (sub_git, wt_git):
            ok, _ = await g.stage_all()
            assert ok
            staged = {e.path for e in (await g.get_status_result()).entries}
            assert not any("local_issues.json" in p for p in staged)

    asyncio.run(scenario())


def test_legacy_migration_and_corrupt_legacy_refusal(repo: Path) -> None:
    store = LocalIssueStore(str(repo))
    legacy = repo / "local_issues.json"
    legacy.write_text(
        '[{"id": 1, "title": "Legacy", "body": "old", "label": "task", "status": "open", "source": "local"}]',
        encoding="utf-8",
    )
    assert store.find_legacy_paths(repo) == [legacy.resolve()]
    migrated = store.migrate_legacy_file(legacy)
    assert migrated == 1
    assert not legacy.exists()
    assert [i["title"] for i in store.load()] == ["Legacy"]

    # Corrupt legacy file is rejected without deleting original bytes
    bad_bytes = b"not valid json"
    legacy.write_bytes(bad_bytes)
    with pytest.raises(IssueStoreCorruptError):
        store.migrate_legacy_file(legacy)
    assert legacy.read_bytes() == bad_bytes


def test_overlapping_issue_writes_are_serialized(repo: Path) -> None:
    store = LocalIssueStore(str(repo))

    def worker(idx: int) -> None:
        store.add_issue(f"Concurrent {idx}", f"body {idx}")

    with ThreadPoolExecutor(max_workers=6) as pool:
        list(pool.map(worker, range(18)))

    issues = store.load()
    assert len(issues) == 18
    assert len({i["id"] for i in issues}) == 18


def test_independent_store_writers_share_transaction_lock(repo: Path) -> None:
    import threading
    import time

    class SlowStore(LocalIssueStore):
        def _load_unlocked(self):
            rows = super()._load_unlocked()
            time.sleep(0.1)
            return rows

    ready = threading.Barrier(2)

    def write(title: str):
        store = SlowStore(repo)
        ready.wait(timeout=5)
        return store.add_issue(title, "")["id"]

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(write, ["one", "two"])) == [1, 2]
    assert {issue["title"] for issue in LocalIssueStore(repo).load()} == {"one", "two"}
