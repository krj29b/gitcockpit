import asyncio
from pathlib import Path

import pytest
from textual.widgets import Button, Checkbox, DataTable, Input, Static, TabbedContent, TextArea

from gitcockpit.app import GitRepoBrowserApp
from gitcockpit.modals import (
    CommitModal,
    ConfirmDeleteBranchModal,
    ConfirmModal,
    NewBranchModal,
    NewIssueModal,
    NewStashModal,
    NewTagModal,
    ResetModal,
    TodoScannerModal,
)


@pytest.fixture(autouse=True)
def git_identity(monkeypatch: pytest.MonkeyPatch) -> None:
    for var in ("GIT_AUTHOR_NAME", "GIT_COMMITTER_NAME"):
        monkeypatch.setenv(var, "Test")
    for var in ("GIT_AUTHOR_EMAIL", "GIT_COMMITTER_EMAIL"):
        monkeypatch.setenv(var, "test@example.com")


def test_app_loads_repository_data(repo: Path) -> None:
    async def scenario() -> None:
        app = GitRepoBrowserApp(str(repo))
        async with app.run_test(size=(120, 50)) as pilot:
            await pilot.pause(1)
            assert app.query_one("#commits-table", DataTable).row_count == 2
            assert app.query_one("#status-table", DataTable).row_count == 2
            assert app.query_one("#branches-table", DataTable).row_count == 1
            assert app.current_branch == "main"

    asyncio.run(scenario())


def test_app_outside_repo_shows_message(tmp_path: Path) -> None:
    async def scenario() -> None:
        app = GitRepoBrowserApp(str(tmp_path))
        async with app.run_test(size=(120, 50)) as pilot:
            await pilot.pause(1)
            assert app.query_one("#commits-table", DataTable).row_count == 0

    asyncio.run(scenario())


def test_search_filters_commits_and_clears(repo: Path) -> None:
    async def scenario() -> None:
        app = GitRepoBrowserApp(str(repo))
        async with app.run_test(size=(120, 50)) as pilot:
            await pilot.pause(1)
            await pilot.press("/")
            await pilot.press(*"second")
            await pilot.pause(0.3)
            assert app.query_one("#commits-table", DataTable).row_count == 1
            await pilot.press("escape")
            await pilot.pause(0.3)
            assert app.query_one("#commits-table", DataTable).row_count == 2

    asyncio.run(scenario())


def test_stage_toggle_from_status_tab(repo: Path) -> None:
    async def scenario() -> None:
        app = GitRepoBrowserApp(str(repo))
        async with app.run_test(size=(120, 50)) as pilot:
            await pilot.pause(1)
            app.query_one("#tabs", TabbedContent).active = "tab-status"
            await pilot.pause(0.5)
            table = app.query_one("#status-table", DataTable)
            table.focus()
            await pilot.pause(0.3)
            await pilot.press("down")
            await pilot.pause(0.3)
            assert app.selected_status_path is not None
            await pilot.press("space")
            await pilot.pause(1)
            assert any(code[0] not in (" ", "?") for code in app.status_map.values())

    asyncio.run(scenario())


def test_new_branch_modal_creates_branch(repo: Path) -> None:
    async def scenario() -> None:
        app = GitRepoBrowserApp(str(repo))
        async with app.run_test(size=(120, 50)) as pilot:
            await pilot.pause(1)
            await pilot.press("b")
            await pilot.pause(0.3)
            assert isinstance(app.screen, NewBranchModal)
            app.screen.query_one("#branch-name", Input).value = "bad name"
            await pilot.click("#create-branch")
            await pilot.pause(0.3)
            assert isinstance(app.screen, NewBranchModal)  # rejected, still open
            app.screen.query_one("#branch-name", Input).value = "feature/y"
            await pilot.press("enter")
            await pilot.pause(1.5)
            assert app.current_branch == "feature/y"

    asyncio.run(scenario())


def test_modal_cancel_paths(repo: Path) -> None:
    async def scenario() -> None:
        app = GitRepoBrowserApp(str(repo))
        async with app.run_test(size=(120, 50)) as pilot:
            await pilot.pause(1)
            for key, modal in (("b", NewBranchModal), ("C", CommitModal), ("n", NewIssueModal)):
                await pilot.press(key)
                await pilot.pause(0.3)
                assert isinstance(app.screen, modal)
                await pilot.click("#cancel")
                await pilot.pause(0.3)
                assert not isinstance(app.screen, modal)

    asyncio.run(scenario())


def test_commit_modal_requires_message_then_commits(repo: Path) -> None:
    async def scenario() -> None:
        app = GitRepoBrowserApp(str(repo))
        async with app.run_test(size=(120, 50)) as pilot:
            await pilot.pause(1)
            await app.git.toggle_stage(" M", "a.txt")
            await pilot.press("C")
            await pilot.pause(0.3)
            await pilot.click("#submit-commit")
            await pilot.pause(0.3)
            assert isinstance(app.screen, CommitModal)  # empty message rejected
            app.screen.query_one("#commit-msg", TextArea).text = "from tui"
            await pilot.click("#submit-commit")
            await pilot.pause(1.5)
            assert app.commits_cache[0]["subject"] == "from tui"

    asyncio.run(scenario())


def test_local_issue_lifecycle(repo: Path) -> None:
    async def scenario() -> None:
        app = GitRepoBrowserApp(str(repo))
        async with app.run_test(size=(120, 50)) as pilot:
            await pilot.pause(1)
            await pilot.press("n")
            await pilot.pause(0.3)
            assert isinstance(app.screen, NewIssueModal)
            await pilot.click("#create")
            await pilot.pause(0.3)
            assert isinstance(app.screen, NewIssueModal)  # title required
            app.screen.query_one("#issue-title", Input).value = "Bug"
            await pilot.click("#create")
            await pilot.pause(0.5)
            assert app.query_one("#issues-table", DataTable).row_count == 1

            app.query_one("#tabs", TabbedContent).active = "tab-issues"
            await pilot.pause(0.3)
            app.query_one("#issues-table", DataTable).focus()
            await pilot.pause(0.3)
            assert app.selected_issue_id == 1
            await pilot.press("c")
            await pilot.pause(0.3)
            assert app.issue_store.load()[0]["status"] == "closed"

    asyncio.run(scenario())


def test_issue_actions_blocked_when_disabled(repo: Path) -> None:
    async def scenario() -> None:
        app = GitRepoBrowserApp(str(repo), enable_issues=False)
        async with app.run_test(size=(120, 50)) as pilot:
            await pilot.pause(1)
            await pilot.press("n")
            await pilot.pause(0.3)
            assert not isinstance(app.screen, NewIssueModal)
            await pilot.press("c")  # no selected issue: warning only
            await pilot.press("i")
            await pilot.pause(0.5)
            assert app.issues_enabled

    asyncio.run(scenario())


def test_delete_branch_guards_and_flow(repo: Path) -> None:
    async def scenario() -> None:
        app = GitRepoBrowserApp(str(repo))
        async with app.run_test(size=(120, 50)) as pilot:
            await pilot.pause(1)
            await app.git.run_git("branch", "old")
            app.refresh_all_data()
            await pilot.pause(1)
            app.query_one("#tabs", TabbedContent).active = "tab-branches"
            await pilot.pause(0.3)
            await pilot.press("d")  # nothing selected
            table = app.query_one("#branches-table", DataTable)
            table.focus()
            await pilot.pause(0.3)
            await pilot.press("d")  # current branch (main) is selected first
            await pilot.pause(0.3)
            assert not isinstance(app.screen, ConfirmDeleteBranchModal)
            await pilot.press("down")
            await pilot.pause(0.3)
            assert app.selected_branch == "old"
            await pilot.press("d")
            await pilot.pause(0.3)
            assert isinstance(app.screen, ConfirmDeleteBranchModal)
            await pilot.click("#delete-soft")
            await pilot.pause(1.5)
            assert {b["name"] for b in app.branches_cache} == {"main"}

    asyncio.run(scenario())


def test_buttons_and_refresh_do_not_crash(repo: Path) -> None:
    async def scenario() -> None:
        app = GitRepoBrowserApp(str(repo))
        async with app.run_test(size=(120, 50)) as pilot:
            await pilot.pause(1)
            await pilot.press("r")
            app.query_one("#tabs", TabbedContent).active = "tab-branches"
            await pilot.pause(0.3)
            for button_id in ("btn-switch-branch", "btn-pull", "btn-push"):
                app.query_one(f"#{button_id}", Button).press()
                await pilot.pause(0.8)

    asyncio.run(scenario())


def test_stage_all_unstage_all_and_fetch_keys(repo: Path) -> None:
    async def scenario() -> None:
        app = GitRepoBrowserApp(str(repo))
        async with app.run_test(size=(120, 50)) as pilot:
            await pilot.pause(1)
            await pilot.press("a")  # ignored outside Status tab
            await pilot.pause(0.5)
            assert app.status_map == {"a.txt": " M", "new.txt": "??"}
            app.query_one("#tabs", TabbedContent).active = "tab-status"
            await pilot.pause(0.3)
            await pilot.press("a")
            await pilot.pause(1.5)
            assert app.status_map == {"a.txt": "M ", "new.txt": "A "}
            await pilot.press("u")
            await pilot.pause(1.5)
            assert app.status_map == {"a.txt": " M", "new.txt": "??"}
            app.query_one("#tabs", TabbedContent).active = "tab-branches"
            await pilot.pause(0.3)
            await pilot.press("f")  # no remote: fails with a notification, no crash
            await pilot.pause(1)

    asyncio.run(scenario())


def test_discard_requires_confirmation(repo: Path) -> None:
    async def scenario() -> None:
        app = GitRepoBrowserApp(str(repo))
        async with app.run_test(size=(120, 50)) as pilot:
            await pilot.pause(1)
            app.query_one("#tabs", TabbedContent).active = "tab-status"
            await pilot.pause(0.3)
            await pilot.press("x")  # nothing highlighted yet
            assert not isinstance(app.screen, ConfirmModal)
            app.query_one("#status-table", DataTable).focus()
            await pilot.press("down", "up")
            await pilot.pause(0.5)
            assert app.selected_status_path == "a.txt"
            await pilot.press("x")
            await pilot.pause(0.3)
            assert isinstance(app.screen, ConfirmModal)
            await pilot.click("#cancel")
            await pilot.pause(0.5)
            assert app.status_map["a.txt"] == " M"
            await pilot.press("x")
            await pilot.pause(0.3)
            await pilot.click("#confirm")
            await pilot.pause(1.5)
            assert "a.txt" not in app.status_map

    asyncio.run(scenario())


def test_amend_prefills_message(repo: Path) -> None:
    async def scenario() -> None:
        app = GitRepoBrowserApp(str(repo))
        async with app.run_test(size=(120, 50)) as pilot:
            await pilot.pause(1)
            await pilot.press("C")
            await pilot.pause(0.3)
            app.screen.query_one("#commit-msg", TextArea).text = "draft"
            app.screen.query_one("#commit-amend", Checkbox).value = True
            await pilot.pause(0.3)
            assert app.screen.query_one("#commit-msg", TextArea).text.strip() == "second"
            await pilot.click("#submit-commit")
            await pilot.pause(1.5)
            assert [c["subject"] for c in app.commits_cache] == ["second", "first"]

    asyncio.run(scenario())


def test_stash_tab_flow(repo: Path) -> None:
    async def scenario() -> None:
        app = GitRepoBrowserApp(str(repo))
        async with app.run_test(size=(120, 50)) as pilot:
            await pilot.pause(1)
            app.query_one("#btn-stash-pop", Button).press()  # nothing selected: warning
            await pilot.press("s")
            await pilot.pause(0.3)
            assert isinstance(app.screen, NewStashModal)
            app.screen.query_one("#stash-msg", Input).value = "tui stash"
            await pilot.press("enter")
            await pilot.pause(1.5)
            assert len(app.stashes_cache) == 1
            assert "tui stash" in app.stashes_cache[0]["message"]

            app.query_one("#tabs", TabbedContent).active = "tab-stashes"
            await pilot.pause(0.3)
            app.query_one("#stashes-table", DataTable).focus()
            await pilot.pause(0.5)
            assert app.selected_stash == "stash@{0}"

            app.query_one("#btn-stash-apply", Button).press()
            await pilot.pause(1.5)
            assert "a.txt" in app.status_map
            app.query_one("#btn-stash-drop", Button).press()
            await pilot.pause(0.3)
            assert isinstance(app.screen, ConfirmModal)
            await pilot.click("#confirm")
            await pilot.pause(1.5)
            assert app.stashes_cache == []

    asyncio.run(scenario())


def test_files_tree_hides_noise_and_cycles_modes(repo: Path) -> None:
    from textual.widgets import DirectoryTree

    (repo / "__pycache__").mkdir()

    async def scenario() -> None:
        app = GitRepoBrowserApp(str(repo))
        async with app.run_test(size=(120, 50)) as pilot:
            await pilot.pause(1)
            app.query_one("#tabs", TabbedContent).active = "tab-files"
            await pilot.pause(0.5)
            tree = app.query_one("#files-tree", DirectoryTree)
            names = {n.data.path.name for n in tree.root.children if n.data}
            assert "a.txt" in names
            assert ".git" not in names
            assert "__pycache__" not in names

            await pilot.press("m")  # no file selected yet: mode still cycles safely
            assert app.file_mode == "blame"
            app.selected_file = repo / "a.txt"
            await pilot.press("m")
            await pilot.pause(1)
            assert app.file_mode == "history"
            await pilot.press("m")
            await pilot.pause(0.5)
            assert app.file_mode == "content"

    asyncio.run(scenario())


def test_cherry_pick_and_revert_keys(repo: Path) -> None:
    async def scenario() -> None:
        app = GitRepoBrowserApp(str(repo))
        async with app.run_test(size=(120, 50)) as pilot:
            await pilot.pause(1)
            await pilot.press("y")  # nothing highlighted yet or modal; must not crash
            await pilot.pause(0.3)
            while isinstance(app.screen, ConfirmModal):
                await pilot.click("#cancel")
                await pilot.pause(0.3)
            app.query_one("#commits-table", DataTable).focus()
            await pilot.press("down", "up")
            await pilot.pause(0.5)
            assert app.selected_commit
            await pilot.press("v")
            await pilot.pause(0.3)
            assert isinstance(app.screen, ConfirmModal)
            await pilot.click("#cancel")
            await pilot.pause(0.3)
            await pilot.press("y")
            await pilot.pause(0.3)
            assert isinstance(app.screen, ConfirmModal)
            await pilot.click("#confirm")  # cherry-picking HEAD onto itself fails cleanly
            await pilot.pause(1.5)
            assert not isinstance(app.screen, ConfirmModal)

    asyncio.run(scenario())


def test_load_more_commits(repo: Path) -> None:
    async def scenario() -> None:
        app = GitRepoBrowserApp(str(repo), commit_limit=1)
        async with app.run_test(size=(120, 50)) as pilot:
            await pilot.pause(1)
            assert len(app.commits_cache) == 1
            await pilot.press("L")
            await pilot.pause(1)
            assert len(app.commits_cache) == 2
            await pilot.press("L")  # nothing left: notification only
            await pilot.pause(0.5)
            assert len(app.commits_cache) == 2
            app.search_query = "first"
            app._render_commits()
            assert app.query_one("#commits-table", DataTable).row_count == 1

    asyncio.run(scenario())


def test_tag_create_and_delete_flow(repo: Path) -> None:
    async def scenario() -> None:
        app = GitRepoBrowserApp(str(repo))
        async with app.run_test(size=(120, 50)) as pilot:
            await pilot.pause(1)
            await pilot.press("t")
            await pilot.pause(0.3)
            assert isinstance(app.screen, NewTagModal)
            await pilot.click("#create-tag")  # name required
            await pilot.pause(0.3)
            assert isinstance(app.screen, NewTagModal)
            app.screen.query_one("#tag-name", Input).value = "v1"
            await pilot.click("#create-tag")
            await pilot.pause(1.5)
            assert [t["name"] for t in app.tags_cache] == ["v1"]

            app.query_one("#tabs", TabbedContent).active = "tab-tags"
            await pilot.pause(0.3)
            app.query_one("#btn-delete-tag", Button).press()  # nothing selected yet
            app.query_one("#tags-table", DataTable).focus()
            await pilot.press("down", "up")
            await pilot.pause(0.5)
            assert app.selected_tag == "v1"
            app.query_one("#btn-push-tag", Button).press()  # no remote: notification only
            await pilot.pause(1)
            await pilot.press("d")
            await pilot.pause(0.3)
            assert isinstance(app.screen, ConfirmModal)
            await pilot.click("#confirm")
            await pilot.pause(1.5)
            assert app.tags_cache == []

    asyncio.run(scenario())


def test_reset_modal_and_merge_guard(repo: Path) -> None:
    async def scenario() -> None:
        app = GitRepoBrowserApp(str(repo))
        async with app.run_test(size=(120, 50)) as pilot:
            await pilot.pause(1)
            await pilot.press("M")  # wrong tab: ignored
            await pilot.press("R")
            await pilot.pause(0.3)
            if not isinstance(app.screen, ResetModal):
                app.query_one("#commits-table", DataTable).focus()
                await pilot.press("down", "up")
                await pilot.pause(0.5)
                await pilot.press("R")
                await pilot.pause(0.3)
            assert isinstance(app.screen, ResetModal)
            await pilot.click("#cancel")
            await pilot.pause(0.3)
            await pilot.press("R")
            await pilot.pause(0.3)
            await pilot.click("#reset-mixed")
            await pilot.pause(1.5)
            assert not isinstance(app.screen, ResetModal)

            await app.git.run_git("branch", "old")
            app.refresh_all_data()
            await pilot.pause(1)
            app.query_one("#tabs", TabbedContent).active = "tab-branches"
            await pilot.pause(0.3)
            app.query_one("#branches-table", DataTable).focus()
            await pilot.pause(0.3)
            await pilot.press("M")  # current branch selected: guarded
            await pilot.pause(0.3)
            assert not isinstance(app.screen, ConfirmModal)
            await pilot.press("down")
            await pilot.pause(0.3)
            assert app.selected_branch == "old"
            await pilot.press("B")
            await pilot.pause(0.3)
            assert isinstance(app.screen, ConfirmModal)
            await pilot.click("#confirm")
            await pilot.pause(1.5)
            assert not isinstance(app.screen, ConfirmModal)

    asyncio.run(scenario())


def test_edit_and_delete_local_issue(repo: Path) -> None:
    async def scenario() -> None:
        app = GitRepoBrowserApp(str(repo))
        app.issue_store.add_issue("Old title", "Old body", "bug")
        async with app.run_test(size=(120, 50)) as pilot:
            await pilot.pause(1)
            app.query_one("#tabs", TabbedContent).active = "tab-issues"
            await pilot.pause(0.3)
            await pilot.press("e")  # nothing selected yet: warning only
            app.query_one("#issues-table", DataTable).focus()
            await pilot.press("down", "up")
            await pilot.pause(0.3)
            assert app.selected_issue_id == 1

            await pilot.press("e")
            await pilot.pause(0.3)
            assert isinstance(app.screen, NewIssueModal)
            assert app.screen.query_one("#issue-title", Input).value == "Old title"
            app.screen.query_one("#issue-title", Input).value = "New title"
            await pilot.click("#create")
            await pilot.pause(0.5)
            assert app.issue_store.load()[0]["title"] == "New title"

            await pilot.press("x")
            await pilot.pause(0.3)
            assert isinstance(app.screen, ConfirmModal)
            await pilot.click("#cancel")
            await pilot.pause(0.3)
            assert len(app.issue_store.load()) == 1

            await pilot.press("x")
            await pilot.pause(0.3)
            await pilot.click("#confirm")
            await pilot.pause(0.5)
            assert app.issue_store.load() == []

    asyncio.run(scenario())


def test_open_gh_issue_in_browser(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[tuple[str, ...]] = []
    orig_exec = asyncio.create_subprocess_exec

    class FakeProc:
        returncode = 0

        async def communicate(self) -> tuple[bytes, bytes]:
            return b"", b""

    async def fake_exec(*args: str, **kwargs: object) -> object:
        if args and args[0] == "gh":
            calls.append(args)
            return FakeProc()
        return await orig_exec(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_exec)

    async def scenario() -> None:
        app = GitRepoBrowserApp(str(repo))
        app.gh_issues = [
            {
                "id": 42,
                "title": "GH Bug",
                "status": "open",
                "body": "details",
                "label": "bug",
                "source": "github",
            }
        ]
        async with app.run_test(size=(120, 50)) as pilot:
            await pilot.pause(1)
            await pilot.press("o")  # ignored outside tab-issues
            app.query_one("#tabs", TabbedContent).active = "tab-issues"
            await pilot.pause(0.3)
            app.query_one("#issues-table", DataTable).focus()
            await pilot.press("down", "up")
            await pilot.pause(0.3)
            assert app.selected_gh_issue_id == 42
            await pilot.press("o")
            await pilot.pause(0.5)
            assert calls == [("gh", "issue", "view", "42", "--web")]

    asyncio.run(scenario())


def test_repo_search_tab_and_editor_open(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import contextlib
    import shutil
    import subprocess

    ran: list[list[str]] = []
    monkeypatch.setenv("EDITOR", "nano")
    monkeypatch.setattr(shutil, "which", lambda cmd: f"/usr/bin/{cmd}")
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda cmd, check=False: ran.append(list(cmd)),
    )

    async def scenario() -> None:
        app = GitRepoBrowserApp(str(repo))
        monkeypatch.setattr(app, "suspend", contextlib.nullcontext)
        async with app.run_test(size=(120, 50)) as pilot:
            await pilot.pause(1)
            app.query_one("#tabs", TabbedContent).active = "tab-search"
            await pilot.pause(0.3)
            inp = app.query_one("#repo-search-input", Input)
            inp.value = "two"
            inp.focus()
            await pilot.press("enter")
            await pilot.pause(1)
            assert app.search_hits
            assert app.selected_search_hit is not None
            await pilot.press("e")
            await pilot.pause(0.5)
            assert ran and ran[0][0] == "nano"
            assert any(arg.startswith("+") for arg in ran[0])

    asyncio.run(scenario())


def test_todo_scanner_promotes_to_issue(repo: Path) -> None:
    from conftest import run_git

    (repo / "todo.py").write_text("# TODO: refactor this\n", encoding="utf-8")
    run_git(repo, "add", "todo.py")
    run_git(repo, "commit", "-m", "add todo")

    async def scenario() -> None:
        app = GitRepoBrowserApp(str(repo))
        async with app.run_test(size=(120, 50)) as pilot:
            await pilot.pause(1)
            app.query_one("#tabs", TabbedContent).active = "tab-issues"
            await pilot.pause(0.3)
            app.query_one("#btn-scan-todos", Button).press()
            await pilot.pause(1)
            assert isinstance(app.screen, TodoScannerModal)
            await pilot.click("#promote")
            await pilot.pause(0.3)
            assert isinstance(app.screen, NewIssueModal)
            assert "TODO" in app.screen.query_one("#issue-title", Input).value
            await pilot.click("#create")
            await pilot.pause(0.5)
            assert len(app.issue_store.load()) == 1

    asyncio.run(scenario())


def test_tasks_tab_and_precommit_checks(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import sys

    (repo / "Makefile").write_text("hello:\n\techo hi\n", encoding="utf-8")
    (repo / "ruff.toml").write_text("", encoding="utf-8")
    monkeypatch.setattr(
        "gitcockpit.app.detect_check_command",
        lambda _p: [sys.executable, "-c", "print('ok')"],
    )

    async def scenario() -> None:
        app = GitRepoBrowserApp(str(repo))
        async with app.run_test(size=(120, 50)) as pilot:
            await pilot.pause(2.5)
            assert app.tasks_cache
            app.tasks_cache = [
                {
                    "source": "Makefile",
                    "name": "hello",
                    "cmd": [sys.executable, "-c", "print('task-ok')"],
                }
            ]
            app._render_tasks()
            app.query_one("#tabs", TabbedContent).active = "tab-tasks"
            await pilot.pause(0.3)
            app.query_one("#tasks-table", DataTable).focus()
            await pilot.press("down", "up")
            await pilot.pause(0.3)
            app.query_one("#btn-run-task", Button).press()
            await pilot.pause(1)

            app.query_one("#tabs", TabbedContent).active = "tab-status"
            await pilot.pause(0.3)
            app.query_one("#btn-run-checks", Button).press()
            await pilot.pause(1)
            badge = app.query_one("#checks-badge", Static).render()
            assert "PASS" in str(badge)

    asyncio.run(scenario())


def test_commit_modal_draft_with_ai(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import sys

    monkeypatch.setenv(
        "GIT_BROWSER_LLM_CMD",
        f'"{sys.executable}" -c "import sys; sys.stdin.read(); print(\'feat: ai\')"',
    )

    async def scenario() -> None:
        app = GitRepoBrowserApp(str(repo))
        async with app.run_test(size=(120, 50)) as pilot:
            await pilot.pause(1)
            await app.git.toggle_stage(" M", "a.txt")
            await pilot.press("C")
            await pilot.pause(0.3)
            assert isinstance(app.screen, CommitModal)
            assert not app.screen.query_one("#draft-ai", Button).disabled
            await pilot.click("#draft-ai")
            await pilot.pause(1)
            assert app.screen.query_one("#commit-msg", TextArea).text.strip() == "feat: ai"
            await pilot.click("#cancel")
            await pilot.pause(0.3)

    asyncio.run(scenario())
