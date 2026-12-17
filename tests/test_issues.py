from pathlib import Path

from gitcockpit.issues import LocalIssueStore


def test_store_uses_git_dir_when_present(repo: Path) -> None:
    assert LocalIssueStore(str(repo)).store_path == repo / ".git" / "local_issues.json"


def test_store_falls_back_to_repo_path(tmp_path: Path) -> None:
    assert LocalIssueStore(str(tmp_path)).store_path == tmp_path / "local_issues.json"


def test_add_and_toggle_roundtrip(tmp_path: Path) -> None:
    store = LocalIssueStore(str(tmp_path))
    assert store.load() == []

    first = store.add_issue("Crash", "details", "bug")
    second = store.add_issue("Idea", "", "feature")
    assert (first["id"], second["id"]) == (1, 2)
    assert first["status"] == "open"

    store.toggle_status(1)
    assert store.load()[0]["status"] == "closed"
    store.toggle_status(1)
    assert store.load()[0]["status"] == "open"
    store.toggle_status(99)  # unknown id is a no-op
    assert len(store.load()) == 2


def test_corrupt_store_is_treated_as_empty(tmp_path: Path) -> None:
    store = LocalIssueStore(str(tmp_path))
    store.store_path.write_text("{not json", encoding="utf-8")
    assert store.load() == []


def test_update_and_delete_issue(tmp_path: Path) -> None:
    store = LocalIssueStore(str(tmp_path))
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
