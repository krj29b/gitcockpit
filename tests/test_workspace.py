import asyncio
import json
from pathlib import Path
from unittest.mock import patch

import pytest

from gitcockpit.workspace import (
    copy_text_to_clipboard,
    detect_clipboard_command,
    extract_branch_issue_ref,
    format_pr_detail,
    load_recent_repos,
    load_repo_notes,
    notes_path_for,
    parse_gh_prs,
    record_recent_repo,
    save_repo_notes,
    slugify_issue_branch,
    summarize_pr_checks,
)


def test_slugify_and_extract_issue_ref() -> None:
    assert slugify_issue_branch(14, "Fix parser crash!") == "issue-14-fix-parser-crash"
    assert slugify_issue_branch(7, "   ---   ") == "issue-7"
    long_slug = slugify_issue_branch(3, "a" * 80, max_slug_len=10)
    assert long_slug == "issue-3-" + "a" * 10

    assert extract_branch_issue_ref("issue-14-fix-parser-crash") == 14
    assert extract_branch_issue_ref("feature/issue_42/cleanup") == 42
    assert extract_branch_issue_ref("fix/#99") == 99
    assert extract_branch_issue_ref("main") is None


def test_summarize_pr_checks() -> None:
    assert summarize_pr_checks([]) == "--"
    assert summarize_pr_checks("bad") == "--"
    assert summarize_pr_checks([{"conclusion": "SUCCESS"}]) == "PASS (1/1)"
    assert summarize_pr_checks([{"conclusion": "FAILURE"}, {"conclusion": "SUCCESS"}]) == (
        "FAIL (1/2)"
    )
    assert summarize_pr_checks([{"status": "IN_PROGRESS"}]) == "PENDING (1/1)"


def test_parse_and_format_prs() -> None:
    raw = json.dumps(
        [
            {
                "number": 12,
                "title": "Add workspace helpers",
                "state": "OPEN",
                "headRefName": "feat/workspace",
                "url": "https://github.com/example/repo/pull/12",
                "statusCheckRollup": [
                    {"name": "lint", "conclusion": "SUCCESS"},
                    {"name": "tests", "status": "IN_PROGRESS"},
                ],
            }
        ]
    )
    prs = parse_gh_prs(raw)
    assert len(prs) == 1
    assert prs[0]["number"] == 12
    assert prs[0]["checks_summary"] == "PENDING (1/2)"
    detail = format_pr_detail(prs[0])
    assert "PR #12 [open]" in detail
    assert "lint: SUCCESS" in detail
    assert "tests: IN_PROGRESS" in detail

    with pytest.raises(ValueError, match="JSON list"):
        parse_gh_prs("{}")


def test_repo_notes_round_trip(tmp_path: Path) -> None:
    assert notes_path_for(None) is None
    assert load_repo_notes(None) == ""
    with pytest.raises(ValueError, match="outside a Git working tree"):
        save_repo_notes(None, "hello")

    git_dir = tmp_path / ".git"
    path = notes_path_for(git_dir)
    assert path == git_dir / "repo_notes.md"
    assert load_repo_notes(path) == ""
    save_repo_notes(path, "# Scratchpad\n- item 1\n")
    assert load_repo_notes(path) == "# Scratchpad\n- item 1\n"


def test_detect_and_copy_clipboard() -> None:
    with patch(
        "gitcockpit.workspace.shutil.which",
        side_effect=lambda name: "/usr/bin/pbcopy" if name == "pbcopy" else None,
    ):
        assert detect_clipboard_command("darwin") == ["pbcopy"]
        assert detect_clipboard_command("linux") is None

    with patch("gitcockpit.workspace.shutil.which", return_value=None):
        copied: list[str] = []
        ok, msg = asyncio.run(copy_text_to_clipboard("abc123", fallback=copied.append))
        assert ok is True
        assert copied == ["abc123"]
        assert "abc123" in msg

        ok2, msg2 = asyncio.run(copy_text_to_clipboard("abc123"))
        assert ok2 is False
        assert "No clipboard" in msg2


def test_recent_repos_store(tmp_path: Path) -> None:
    store = tmp_path / "repos.json"
    assert load_recent_repos(store) == []

    r1 = tmp_path / "repo1"
    r2 = tmp_path / "repo2"
    r1.mkdir()
    r2.mkdir()
    record_recent_repo(r1, store)
    record_recent_repo(r2, store)
    record_recent_repo(r1, store)
    assert load_recent_repos(store) == [str(r1.resolve()), str(r2.resolve())]

    store.write_text("{corrupt", encoding="utf-8")
    assert load_recent_repos(store) == []
    store.write_text('{"not": "list"}', encoding="utf-8")
    assert load_recent_repos(store) == []
