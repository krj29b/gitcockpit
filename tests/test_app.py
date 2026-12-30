import asyncio
import inspect
import time
from contextlib import asynccontextmanager
from pathlib import Path

import pytest
from textual.widgets import Button, Checkbox, DataTable, Input, Static, TabbedContent, TextArea

from conftest import wait_until
from gitcockpit.app import GitRepoBrowserApp
from gitcockpit.modals import (
    BuildDistModal,
    CommitModal,
    ConfirmDeleteBranchModal,
    ConfirmModal,
    NewBranchModal,
    NewIssueModal,
    NewStashModal,
    NewTagModal,
    PushUpstreamModal,
    ReleaseHandoffModal,
    RepoSwitcherModal,
    ResetModal,
    TodoScannerModal,
)


def _active_workers(app: GitRepoBrowserApp) -> list[str]:
    return [f"{w.name}({w.group}:{w.state.name})" for w in app.workers if not w.is_finished]


@asynccontextmanager
async def _run_app(app):
    app.animation_level = "none"
    try:
        async with asyncio.timeout(30), app.run_test(size=(120, 50)) as pilot:
            await _settle(pilot)
            try:
                yield pilot
            finally:
                # Refresh can enqueue a preview after the data assertions pass.
                await pilot.pause()
                await wait_until(
                    "preview teardown",
                    lambda: not any(w.group == "detail" and not w.is_finished for w in app.workers),
                    state=lambda: _active_workers(app),
                )
    except TimeoutError:
        tasks = [t.get_name() for t in asyncio.all_tasks()]
        pytest.fail(
            f"app scenario timed out after 30s, tasks={tasks}, workers={_active_workers(app)}"
        )


async def _settle(pilot, name="") -> None:
    """Flush the action, then follow finite mutations through their refresh."""
    groups = {
        "refresh",
        "git_ops",
        "issue_ops",
        "task_cancel",
        "task_run",
        "search",
        "commits_page",
        "notes",
        "clipboard",
        "watch",
        "build",
        "build_cancel",
        "editor",
        "repo_switch",
    }
    await pilot.pause()

    def pending():
        return [
            w.name
            for w in pilot.app.workers
            if not w.is_finished and (w.group in groups or (name and w.name == name))
        ]

    await wait_until("pending actions", lambda: not pending(), state=pending)
    await pilot.pause()


async def _click_confirm(pilot) -> None:
    # A pushed screen can be current before its button is mounted and laid out.
    await wait_until("confirmation button", lambda: bool(pilot.app.screen.query("#confirm")))
    await pilot.pause()
    assert isinstance(pilot.app.screen, ConfirmModal)
    assert await pilot.click("#confirm")


def test_app_loads_repository_data(repo: Path) -> None:
    async def scenario() -> None:
        app = GitRepoBrowserApp(str(repo))
        async with _run_app(app):
            assert app.query_one("#commits-table", DataTable).row_count == 2
            assert app.query_one("#status-table", DataTable).row_count == 2
            assert app.query_one("#branches-table", DataTable).row_count == 1
            assert app.current_branch == "main"

    asyncio.run(scenario())


def test_app_outside_repo_shows_message(non_repo: Path) -> None:
    async def scenario() -> None:
        app = GitRepoBrowserApp(str(non_repo))
        async with _run_app(app):
            assert app.query_one("#commits-table", DataTable).row_count == 0

    asyncio.run(scenario())


def test_search_filters_commits_and_clears(repo: Path) -> None:
    async def scenario() -> None:
        app = GitRepoBrowserApp(str(repo))
        async with _run_app(app) as pilot:
            await pilot.press("/")
            await pilot.press(*"second")
            assert app.query_one("#commits-table", DataTable).row_count == 1
            await pilot.press("escape")
            assert app.query_one("#commits-table", DataTable).row_count == 2

    asyncio.run(scenario())


def test_stage_toggle_from_status_tab(repo: Path) -> None:
    async def scenario() -> None:
        app = GitRepoBrowserApp(str(repo))
        async with _run_app(app) as pilot:
            app.query_one("#tabs", TabbedContent).active = "tab-status"
            await pilot.pause()
            table = app.query_one("#status-table", DataTable)
            table.focus()
            await pilot.pause()
            await pilot.press("down")
            assert app.selected_status_path is not None
            await pilot.press("space")
            await _settle(pilot)
            assert any(code[0] not in (" ", "?") for code in app.status_map.values())

    asyncio.run(scenario())


def test_new_branch_modal_creates_branch(repo: Path) -> None:
    async def scenario() -> None:
        app = GitRepoBrowserApp(str(repo))
        async with _run_app(app) as pilot:
            await pilot.press("b")
            assert isinstance(app.screen, NewBranchModal)
            app.screen.query_one("#branch-name", Input).value = "bad name"
            await pilot.click("#create-branch")
            button = app.screen.query_one("#create-branch", Button)
            await wait_until("button ready", lambda: not button.has_class("-active"))
            assert isinstance(app.screen, NewBranchModal)  # rejected, still open
            app.screen.query_one("#branch-name", Input).value = "feature/y"
            await pilot.press("enter")
            await _settle(pilot)
            await wait_until("branch created", lambda: app.current_branch == "feature/y")
            assert app.current_branch == "feature/y"

    asyncio.run(scenario())


def test_modal_cancel_paths(repo: Path) -> None:
    async def scenario() -> None:
        app = GitRepoBrowserApp(str(repo))
        async with _run_app(app) as pilot:
            for key, modal in (("b", NewBranchModal), ("C", CommitModal), ("n", NewIssueModal)):
                await pilot.press(key)
                assert isinstance(app.screen, modal)
                await pilot.click("#cancel")
                await pilot.pause()
                assert not isinstance(app.screen, modal)

    asyncio.run(scenario())


def test_commit_modal_requires_message_then_commits(repo: Path) -> None:
    async def scenario() -> None:
        app = GitRepoBrowserApp(str(repo))
        async with _run_app(app) as pilot:
            await app.git.toggle_stage(" M", "a.txt")
            await pilot.press("C")
            await pilot.click("#submit-commit")
            button = app.screen.query_one("#submit-commit", Button)
            await wait_until("button ready", lambda: not button.has_class("-active"))
            assert isinstance(app.screen, CommitModal)  # empty message rejected
            app.screen.query_one("#commit-msg", TextArea).text = "from tui"
            await pilot.click("#submit-commit")
            await _settle(pilot)
            await wait_until(
                "commit created", lambda: app.commits_cache[0]["subject"] == "from tui"
            )
            assert app.commits_cache[0]["subject"] == "from tui"

    asyncio.run(scenario())


def test_local_issue_lifecycle(repo: Path) -> None:
    async def scenario() -> None:
        app = GitRepoBrowserApp(str(repo))
        async with _run_app(app) as pilot:
            await pilot.press("n")
            assert isinstance(app.screen, NewIssueModal)
            await pilot.click("#create")
            button = app.screen.query_one("#create", Button)
            await wait_until("button ready", lambda: not button.has_class("-active"))
            assert isinstance(app.screen, NewIssueModal)  # title required
            app.screen.query_one("#issue-title", Input).value = "Bug"
            await pilot.click("#create")
            await _settle(pilot)
            assert app.query_one("#issues-table", DataTable).row_count == 1

            app.query_one("#tabs", TabbedContent).active = "tab-issues"
            await pilot.pause()
            app.query_one("#issues-table", DataTable).focus()
            await pilot.pause()
            assert app.selected_issue_id == 1
            await pilot.press("c")
            await _settle(pilot)
            assert app.issue_store.load()[0]["status"] == "closed"

    asyncio.run(scenario())


def test_issue_actions_blocked_when_disabled(repo: Path) -> None:
    async def scenario() -> None:
        app = GitRepoBrowserApp(str(repo), enable_issues=False)
        async with _run_app(app) as pilot:
            await pilot.press("n")
            assert not isinstance(app.screen, NewIssueModal)
            await pilot.press("c")  # no selected issue: warning only
            await pilot.press("i")
            await _settle(pilot)
            assert app.issues_enabled

    asyncio.run(scenario())


def test_delete_branch_guards_and_flow(repo: Path) -> None:
    async def scenario() -> None:
        app = GitRepoBrowserApp(str(repo))
        async with _run_app(app) as pilot:
            await app.git.run_git("branch", "old")
            app.refresh_all_data()
            await _settle(pilot)
            app.query_one("#tabs", TabbedContent).active = "tab-branches"
            await pilot.pause()
            await pilot.press("d")  # nothing selected
            table = app.query_one("#branches-table", DataTable)
            table.focus()
            await pilot.pause()
            await pilot.press("d")  # current branch (main) is selected first
            assert not isinstance(app.screen, ConfirmDeleteBranchModal)
            await pilot.press("down")
            assert app.selected_branch == "old"
            await pilot.press("d")
            assert isinstance(app.screen, ConfirmDeleteBranchModal)
            await pilot.click("#delete-soft")
            await _settle(pilot)
            assert {b["name"] for b in app.branches_cache} == {"main"}

    asyncio.run(scenario())


def test_buttons_and_refresh_do_not_crash(repo: Path) -> None:
    async def scenario() -> None:
        app = GitRepoBrowserApp(str(repo))
        async with _run_app(app) as pilot:
            await pilot.press("r")
            app.query_one("#tabs", TabbedContent).active = "tab-branches"
            await _settle(pilot)
            app.query_one("#btn-switch-branch", Button).press()
            await _settle(pilot)
            for button_id in ("btn-pull", "btn-push"):
                generation = app._checks_generation
                app.query_one(f"#{button_id}", Button).press()
                await wait_until(
                    button_id, lambda before=generation: app._checks_generation > before
                )
                await _settle(pilot)
        # A worker queued immediately before shutdown must not access removed widgets.
        await inspect.unwrap(GitRepoBrowserApp.refresh_all_data)(app)

    asyncio.run(scenario())


def test_stage_all_unstage_all_and_fetch_keys(repo: Path) -> None:
    async def scenario() -> None:
        app = GitRepoBrowserApp(str(repo))
        async with _run_app(app) as pilot:
            await pilot.press("a")  # ignored outside Status tab
            assert app.status_map == {"a.txt": " M", "new.txt": "??"}
            app.query_one("#tabs", TabbedContent).active = "tab-status"
            await pilot.pause()
            await pilot.press("a")
            await _settle(pilot)
            await wait_until("staged all", lambda: app.status_map.get("new.txt") == "A ")
            assert app.status_map == {"a.txt": "M ", "new.txt": "A "}
            await pilot.press("u")
            await _settle(pilot)
            assert app.status_map == {"a.txt": " M", "new.txt": "??"}
            app.query_one("#tabs", TabbedContent).active = "tab-branches"
            await pilot.pause()
            await pilot.press("f")  # no remote: fails with a notification, no crash
            await _settle(pilot)

    asyncio.run(scenario())


def test_discard_requires_confirmation(repo: Path) -> None:
    async def scenario() -> None:
        app = GitRepoBrowserApp(str(repo))
        async with _run_app(app) as pilot:
            app.query_one("#tabs", TabbedContent).active = "tab-status"
            await pilot.pause()
            await pilot.press("x")  # nothing highlighted yet
            assert not isinstance(app.screen, ConfirmModal)
            app.query_one("#status-table", DataTable).focus()
            await pilot.press("down", "up")
            assert app.selected_status_path == "a.txt"
            await pilot.press("x")
            assert isinstance(app.screen, ConfirmModal)
            await pilot.click("#cancel")
            await pilot.pause()
            assert app.status_map["a.txt"] == " M"
            await pilot.press("x")
            await _click_confirm(pilot)
            await _settle(pilot)
            await wait_until("discarded file", lambda: "a.txt" not in app.status_map)
            assert "a.txt" not in app.status_map

    asyncio.run(scenario())


def test_amend_prefills_message(repo: Path) -> None:
    async def scenario() -> None:
        app = GitRepoBrowserApp(str(repo))
        async with _run_app(app) as pilot:
            await pilot.press("C")
            app.screen.query_one("#commit-msg", TextArea).text = "draft"
            app.screen.query_one("#commit-amend", Checkbox).value = True
            await pilot.pause()
            assert app.screen.query_one("#commit-msg", TextArea).text.strip() == "second"
            await pilot.click("#submit-commit")
            await _settle(pilot)
            assert [c["subject"] for c in app.commits_cache] == ["second", "first"]

    asyncio.run(scenario())


def test_stash_tab_flow(repo: Path) -> None:
    async def scenario() -> None:
        app = GitRepoBrowserApp(str(repo))
        async with _run_app(app) as pilot:
            app.query_one("#btn-stash-pop", Button).press()  # nothing selected: warning
            await pilot.press("s")
            assert isinstance(app.screen, NewStashModal)
            app.screen.query_one("#stash-msg", Input).value = "tui stash"
            await pilot.press("enter")
            await _settle(pilot)
            await wait_until("stash created", lambda: len(app.stashes_cache) == 1)
            assert len(app.stashes_cache) == 1
            assert "tui stash" in app.stashes_cache[0]["message"]

            app.query_one("#tabs", TabbedContent).active = "tab-stashes"
            await pilot.pause()
            app.query_one("#stashes-table", DataTable).focus()
            await pilot.pause()
            assert app.selected_stash == "stash@{0}"

            app.query_one("#btn-stash-apply", Button).press()
            await _settle(pilot)
            await wait_until("stash applied", lambda: "a.txt" in app.status_map)
            assert "a.txt" in app.status_map
            app.query_one("#btn-stash-drop", Button).press()
            await _click_confirm(pilot)
            await _settle(pilot)
            await wait_until("stash dropped", lambda: not app.stashes_cache)
            assert app.stashes_cache == []

    asyncio.run(scenario())


def test_files_tree_hides_noise_and_cycles_modes(repo: Path) -> None:
    from textual.widgets import DirectoryTree

    (repo / "__pycache__").mkdir()

    async def scenario() -> None:
        app = GitRepoBrowserApp(str(repo))
        async with _run_app(app) as pilot:
            app.query_one("#tabs", TabbedContent).active = "tab-files"
            await pilot.pause()
            tree = app.query_one("#files-tree", DirectoryTree)
            await wait_until("file tree", lambda: bool(tree.root.children))
            names = {n.data.path.name for n in tree.root.children if n.data}
            assert "a.txt" in names
            assert ".git" not in names
            assert "__pycache__" not in names

            await pilot.press("m")  # no file selected yet: mode still cycles safely
            assert app.file_mode == "blame"
            app.selected_file = repo / "a.txt"
            await pilot.press("m")
            await _settle(pilot)
            assert app.file_mode == "history"
            await pilot.press("m")
            await _settle(pilot)
            assert app.file_mode == "content"

    asyncio.run(scenario())


def test_cherry_pick_and_revert_keys(repo: Path) -> None:
    async def scenario() -> None:
        app = GitRepoBrowserApp(str(repo))
        async with _run_app(app) as pilot:
            await pilot.press("y")  # nothing highlighted yet or modal; must not crash
            while isinstance(app.screen, ConfirmModal):
                await pilot.click("#cancel")
                await pilot.pause()
            app.query_one("#commits-table", DataTable).focus()
            await pilot.press("down", "up")
            assert app.selected_commit
            await pilot.press("v")
            assert isinstance(app.screen, ConfirmModal)
            await pilot.click("#cancel")
            await pilot.pause()
            await pilot.press("y")
            assert isinstance(app.screen, ConfirmModal)
            await _click_confirm(pilot)  # cherry-picking HEAD onto itself fails cleanly
            await _settle(pilot)
            assert not isinstance(app.screen, ConfirmModal)

    asyncio.run(scenario())


def test_load_more_commits(repo: Path) -> None:
    async def scenario() -> None:
        app = GitRepoBrowserApp(str(repo), commit_limit=1)
        async with _run_app(app) as pilot:
            await wait_until("first commit", lambda: len(app.commits_cache) == 1)
            assert len(app.commits_cache) == 1
            await pilot.press("L")
            await _settle(pilot)
            assert len(app.commits_cache) == 2
            await pilot.press("L")  # nothing left: notification only
            await _settle(pilot)
            assert any(n.message == "No more commits." for n in app._notifications)
            assert len(app.commits_cache) == 2
            app.search_query = "first"
            app._render_commits()
            assert app.query_one("#commits-table", DataTable).row_count == 1

    asyncio.run(scenario())


def test_tag_create_and_delete_flow(repo: Path) -> None:
    async def scenario() -> None:
        app = GitRepoBrowserApp(str(repo))
        async with _run_app(app) as pilot:
            await pilot.press("t")
            assert isinstance(app.screen, NewTagModal)
            await pilot.click("#create-tag")  # name required
            button = app.screen.query_one("#create-tag", Button)
            await wait_until("button ready", lambda: not button.has_class("-active"))
            assert isinstance(app.screen, NewTagModal)
            app.screen.query_one("#tag-name", Input).value = "v1"
            await pilot.click("#create-tag")
            await _settle(pilot)
            await wait_until("tag created", lambda: bool(app.tags_cache))
            assert [t["name"] for t in app.tags_cache] == ["v1"]
            # Version tag offers a build prompt; dismiss it to continue tag deletion flow.
            if isinstance(app.screen, ConfirmModal):
                await pilot.press("escape")
                await pilot.pause()

            app.query_one("#tabs", TabbedContent).active = "tab-tags"
            await pilot.pause()
            app.query_one("#btn-delete-tag", Button).press()  # nothing selected yet
            app.query_one("#tags-table", DataTable).focus()
            await pilot.press("down", "up")
            assert app.selected_tag == "v1"
            app.query_one("#btn-push-tag", Button).press()  # no remote: notification only
            await _settle(pilot)
            await pilot.press("d")
            assert isinstance(app.screen, ConfirmModal)
            await _click_confirm(pilot)
            await _settle(pilot)
            await wait_until("tag deleted", lambda: not app.tags_cache)
            assert app.tags_cache == []

    asyncio.run(scenario())


def test_reset_modal_and_merge_guard(repo: Path) -> None:
    async def scenario() -> None:
        app = GitRepoBrowserApp(str(repo))
        async with _run_app(app) as pilot:
            await pilot.press("M")  # wrong tab: ignored
            await pilot.press("R")
            if not isinstance(app.screen, ResetModal):
                app.query_one("#commits-table", DataTable).focus()
                await pilot.press("down", "up")
                await pilot.press("R")
            assert isinstance(app.screen, ResetModal)
            await pilot.click("#cancel")
            await pilot.pause()
            await pilot.press("R")
            await pilot.click("#reset-mixed")
            await _settle(pilot)
            assert not isinstance(app.screen, ResetModal)

            await app.git.run_git("branch", "old")
            app.refresh_all_data()
            await _settle(pilot)
            app.query_one("#tabs", TabbedContent).active = "tab-branches"
            await pilot.pause()
            app.query_one("#branches-table", DataTable).focus()
            await pilot.pause()
            await pilot.press("M")  # current branch selected: guarded
            assert not isinstance(app.screen, ConfirmModal)
            await pilot.press("down")
            assert app.selected_branch == "old"
            await pilot.press("B")
            assert isinstance(app.screen, ConfirmModal)
            await _click_confirm(pilot)
            await _settle(pilot)
            assert not isinstance(app.screen, ConfirmModal)

    asyncio.run(scenario())


def test_edit_and_delete_local_issue(repo: Path) -> None:
    async def scenario() -> None:
        app = GitRepoBrowserApp(str(repo))
        app.issue_store.add_issue("Old title", "Old body", "bug")
        async with _run_app(app) as pilot:
            app.query_one("#tabs", TabbedContent).active = "tab-issues"
            await pilot.pause()
            await pilot.press("e")  # nothing selected yet: warning only
            app.query_one("#issues-table", DataTable).focus()
            await pilot.press("down", "up")
            assert app.selected_issue_id == 1

            await pilot.press("e")
            assert isinstance(app.screen, NewIssueModal)
            assert app.screen.query_one("#issue-title", Input).value == "Old title"
            app.screen.query_one("#issue-title", Input).value = "New title"
            await pilot.click("#create")
            await _settle(pilot)
            assert app.issue_store.load()[0]["title"] == "New title"

            await pilot.press("x")
            assert isinstance(app.screen, ConfirmModal)
            await pilot.click("#cancel")
            await pilot.pause()
            assert len(app.issue_store.load()) == 1

            await pilot.press("x")
            await _click_confirm(pilot)
            await _settle(pilot)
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
        async with _run_app(app) as pilot:
            await pilot.press("o")  # ignored outside tab-issues
            app.query_one("#tabs", TabbedContent).active = "tab-issues"
            await pilot.pause()
            app.query_one("#issues-table", DataTable).focus()
            await pilot.press("down", "up")
            assert app.selected_gh_issue_id == 42
            await pilot.press("o")
            await _settle(pilot, "_open_gh_issue_worker")
            assert calls == [("gh", "issue", "view", "42", "--web")]

    asyncio.run(scenario())


def test_repo_search_tab_and_editor_open(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import contextlib
    import shutil
    import subprocess

    ran: list[list[str]] = []
    orig_which = shutil.which
    monkeypatch.delenv("VISUAL", raising=False)
    monkeypatch.setenv("EDITOR", "nano")
    monkeypatch.setattr(
        shutil,
        "which",
        lambda cmd: (
            f"/usr/bin/{cmd}" if cmd == "nano" else (None if cmd == "rg" else orig_which(cmd))
        ),
    )
    monkeypatch.setattr(
        subprocess,
        "run",
        lambda cmd, check=False: ran.append(list(cmd)),
    )

    async def scenario() -> None:
        app = GitRepoBrowserApp(str(repo))
        monkeypatch.setattr(app, "suspend", contextlib.nullcontext)
        async with _run_app(app) as pilot:
            app.query_one("#tabs", TabbedContent).active = "tab-search"
            await pilot.pause()
            inp = app.query_one("#repo-search-input", Input)
            inp.value = "two"
            inp.focus()
            await pilot.press("enter")
            await _settle(pilot)
            await wait_until("search results", lambda: bool(app.search_hits))
            assert app.search_hits
            assert app.selected_search_hit is not None
            await pilot.press("e")
            await _settle(pilot)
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
        async with _run_app(app) as pilot:
            app.query_one("#tabs", TabbedContent).active = "tab-issues"
            await pilot.pause()
            app.query_one("#btn-scan-todos", Button).press()
            await wait_until("TODO scanner", lambda: isinstance(app.screen, TodoScannerModal))
            await pilot.pause()
            assert isinstance(app.screen, TodoScannerModal)
            await pilot.click("#promote")
            await pilot.pause()
            assert isinstance(app.screen, NewIssueModal)
            assert "TODO" in app.screen.query_one("#issue-title", Input).value
            await pilot.click("#create")
            await _settle(pilot)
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

    resolved_repo = repo.resolve()

    async def scenario() -> None:
        app = GitRepoBrowserApp(str(repo))
        async with _run_app(app) as pilot:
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
            await pilot.pause()
            app.query_one("#tasks-table", DataTable).focus()
            await pilot.press("down", "up")
            app.query_one("#btn-run-task", Button).press()
            await wait_until("trust dialog", lambda: isinstance(app.screen, ConfirmModal))
            assert isinstance(app.screen, ConfirmModal)
            assert str(resolved_repo) in app.screen.detail
            await _click_confirm(pilot)
            await _settle(pilot)

            app.query_one("#tabs", TabbedContent).active = "tab-status"
            await pilot.pause()
            app.query_one("#btn-run-checks", Button).press()
            await _settle(pilot)
            await wait_until(
                "checks finished",
                lambda: "PASS" in str(app.query_one("#checks-badge", Static).render()),
            )
            badge = app.query_one("#checks-badge", Static).render()
            assert "PASS" in str(badge)

            # Editing an already modified file preserves its porcelain status.
            assert app.status_map["a.txt"] == " M"
            (repo / "a.txt").write_text("different edit\n", encoding="utf-8")
            app.refresh_all_data()
            await _settle(pilot)
            assert str(app.query_one("#checks-badge", Static).render()).strip() == ""

    asyncio.run(scenario())


def test_commit_modal_draft_with_ai(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import sys

    monkeypatch.setenv(
        "GIT_BROWSER_LLM_CMD",
        f'"{sys.executable}" -c "import sys; sys.stdin.read(); print(\'feat: ai\')"',
    )

    async def scenario() -> None:
        app = GitRepoBrowserApp(str(repo))
        async with _run_app(app) as pilot:
            await app.git.toggle_stage(" M", "a.txt")
            await pilot.press("C")
            assert isinstance(app.screen, CommitModal)
            disclosure = app.screen.query_one("#ai-disclosure", Static).render()
            assert "AI draft sends staged diff" in str(disclosure)
            assert not app.screen.query_one("#draft-ai", Button).disabled
            await pilot.click("#draft-ai")
            await _settle(pilot, "handle_draft_ai")
            assert app.screen.query_one("#commit-msg", TextArea).text.strip() == "feat: ai"
            await pilot.click("#cancel")
            await pilot.pause()

    asyncio.run(scenario())


# -----------------------------------------------------------------
# Audit Pilot Regression Tests (A02, A05, A06, A07, A08, A09, A10, A11, A12)
# -----------------------------------------------------------------


def test_a02_app_launched_from_subdirectory_stages_exact_file(repo: Path) -> None:
    from conftest import run_git

    sub = repo / "sub"
    sub.mkdir()
    (repo / "file.txt").write_text("root\n", encoding="utf-8")
    (sub / "file.txt").write_text("sub\n", encoding="utf-8")
    run_git(repo, "add", "file.txt", "sub/file.txt")
    run_git(repo, "commit", "-m", "siblings")
    (repo / "file.txt").write_text("root-changed\n", encoding="utf-8")
    (sub / "file.txt").write_text("sub-changed\n", encoding="utf-8")

    resolved_repo = repo.resolve()

    async def scenario() -> None:
        app = GitRepoBrowserApp(str(sub))
        async with _run_app(app) as pilot:
            assert Path(app.git.repo_path) == resolved_repo
            app.query_one("#tabs", TabbedContent).active = "tab-status"
            await pilot.pause()
            tbl = app.query_one("#status-table", DataTable)
            tbl.focus()
            await pilot.pause()
            # Find row for root file.txt and move cursor to it
            target_idx = next(
                idx
                for idx, r in enumerate(tbl.ordered_rows)
                if app.status_entries[str(r.key.value)].path == "file.txt"
            )
            tbl.move_cursor(row=target_idx)
            await pilot.pause()
            await pilot.press("space")
            await _settle(pilot)
            assert app.status_map["file.txt"] == "M "
            assert app.status_map["sub/file.txt"] == " M"

    asyncio.run(scenario())


def test_a05_bare_repo_and_failed_status_show_error_not_clean(
    repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from conftest import run_git

    bare = tmp_path / "bare.git"
    bare.mkdir()
    run_git(bare, "init", "--bare")

    async def scenario() -> None:
        app = GitRepoBrowserApp(str(bare))
        async with _run_app(app):
            assert not app.repo_available
            assert app.status_error is not None
            tbl = app.query_one("#status-table", DataTable)
            row = tbl.get_row_at(0)
            assert row[0] == "ERR"
            assert "Working tree clean" not in str(row[1])
            assert app.query_one("#btn-stage-all", Button).disabled

        # Also test failed status query on an otherwise valid repository
        app2 = GitRepoBrowserApp(str(repo))

        async def fail_status():
            from gitcockpit.git import StatusResult

            return StatusResult(ok=False, entries=[], error="git index locked")

        monkeypatch.setattr(app2.git, "get_status_result", fail_status)
        async with _run_app(app2):
            assert app2.status_error == "git index locked"
            row2 = app2.query_one("#status-table", DataTable).get_row_at(0)
            assert row2[0] == "ERR"
            assert "git index locked" in str(row2[1])
            assert app2.query_one("#btn-commit", Button).disabled

    asyncio.run(scenario())


def test_a06_filtered_zero_rows_blocks_commit_and_issue_actions(repo: Path) -> None:
    async def scenario() -> None:
        app = GitRepoBrowserApp(str(repo))
        app.issue_store.add_issue("Tracked bug", "details", "bug")
        async with _run_app(app) as pilot:
            app.query_one("#commits-table", DataTable).focus()
            await pilot.press("down")
            assert app.selected_commit is not None

            # Filter commits to zero rows
            await pilot.press("/")
            await pilot.press("z", "z", "z")
            await pilot.press("enter")
            assert app.query_one("#commits-table", DataTable).row_count == 0
            assert app.selected_commit is None

            for key in ("R", "v", "y"):
                await pilot.press(key)
                assert not isinstance(app.screen, (ResetModal, ConfirmModal))

            # Same invariant for issues filtered to zero rows
            await pilot.press("escape")
            app.query_one("#tabs", TabbedContent).active = "tab-issues"
            await pilot.pause()
            app.query_one("#issues-table", DataTable).focus()
            await pilot.press("down", "up")
            assert app.selected_issue_id == 1

            await pilot.press("/")
            await pilot.press("z", "z", "z")
            await pilot.press("enter")
            assert app.query_one("#issues-table", DataTable).row_count == 0
            assert app.selected_issue_id is None
            await pilot.press("e")
            assert not isinstance(app.screen, NewIssueModal)
            await pilot.press("x")
            assert not isinstance(app.screen, ConfirmModal)

    asyncio.run(scenario())


def test_a07_push_modal_two_remotes_cancel_and_confirm(repo: Path, tmp_path: Path) -> None:
    from conftest import run_git

    origin = tmp_path / "origin.git"
    backup = tmp_path / "backup.git"
    for r in (origin, backup):
        r.mkdir()
        run_git(r, "init", "--bare", "-b", "main")
    run_git(repo, "remote", "add", "origin", str(origin))
    run_git(repo, "remote", "add", "backup", str(backup))
    run_git(repo, "switch", "-c", "topic")

    async def scenario() -> None:
        app = GitRepoBrowserApp(str(repo))
        async with _run_app(app) as pilot:
            await pilot.press("P")
            await _settle(pilot)
            assert isinstance(app.screen, PushUpstreamModal)
            await pilot.click("#cancel")
            await pilot.pause()

            # Neither remote nor upstream changed after cancel
            _, refs_origin = await app.git.run_git("ls-remote", str(origin))
            _, refs_backup = await app.git.run_git("ls-remote", str(backup))
            assert "topic" not in refs_origin
            assert "topic" not in refs_backup
            _, upstream = await app.git.run_git(
                "for-each-ref", "--format=%(upstream:short)", "refs/heads/topic"
            )
            assert upstream == ""

            # Confirm push to backup remote
            await pilot.press("P")
            await _settle(pilot)
            assert isinstance(app.screen, PushUpstreamModal)
            tbl = app.screen.query_one("#remote-table", DataTable)
            tbl.move_cursor(row=1)  # backup (origin is ordered first)
            await pilot.click("#confirm-push")
            await _settle(pilot)
            _, refs_backup_after = await app.git.run_git("ls-remote", str(backup))
            assert "refs/heads/topic" in refs_backup_after

    asyncio.run(scenario())


def test_a08_rebase_modal_shows_accurate_wording_and_replays_current(repo: Path) -> None:
    from conftest import run_git

    run_git(repo, "stash", "-u")
    (repo / "m.txt").write_text("m\n", encoding="utf-8")
    run_git(repo, "add", "m.txt")
    run_git(repo, "commit", "-m", "main diverge")
    run_git(repo, "switch", "-c", "feature", "HEAD~1")
    (repo / "f.txt").write_text("f\n", encoding="utf-8")
    run_git(repo, "add", "f.txt")
    run_git(repo, "commit", "-m", "feature diverge")

    async def scenario() -> None:
        app = GitRepoBrowserApp(str(repo))
        async with _run_app(app) as pilot:
            main_tip_before = (await app.git.run_git("rev-parse", "main"))[1]
            app.query_one("#tabs", TabbedContent).active = "tab-branches"
            await pilot.pause()
            tbl = app.query_one("#branches-table", DataTable)
            tbl.focus()
            main_row = next(
                idx for idx, r in enumerate(tbl.ordered_rows) if str(r.key.value) == "main"
            )
            tbl.move_cursor(row=main_row)
            await pilot.pause()
            await pilot.press("B")
            assert isinstance(app.screen, ConfirmModal)
            assert "Replay current branch 'feature' onto 'main'" in app.screen.detail
            assert "rewrites 'feature'" in app.screen.detail
            # Advance the same branch while confirmation is open.
            run_git(repo, "commit", "--allow-empty", "-m", "concurrent edit")
            moved = await app.git.get_head_hash()
            await _click_confirm(pilot)
            await wait_until("stale rebase rejected", lambda: app.current_head_oid == moved)
            assert await app.git.get_head_hash() == moved
            assert not (repo / "m.txt").exists()
            tbl.focus()
            tbl.move_cursor(row=main_row)
            await pilot.pause()
            await pilot.press("B")
            assert isinstance(app.screen, ConfirmModal)
            await _click_confirm(pilot)
            await _settle(pilot)
            main_tip_after = (await app.git.run_git("rev-parse", "main"))[1]
            assert main_tip_before == main_tip_after
            assert (repo / "m.txt").exists()
            assert (repo / "f.txt").exists()

    asyncio.run(scenario())


def test_a09_cancel_and_quit_terminate_long_running_child(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import sys

    monkeypatch.setattr(
        "gitcockpit.app.detect_check_command",
        lambda _p: [sys.executable, "-c", "import time; time.sleep(30)"],
    )

    resolved_repo = repo.resolve()

    async def scenario() -> None:
        app = GitRepoBrowserApp(str(repo))
        app.trusted_exec_roots.add(str(resolved_repo))
        async with _run_app(app) as pilot:
            app.query_one("#tabs", TabbedContent).active = "tab-status"
            await pilot.pause()
            app.query_one("#btn-run-checks", Button).press()
            await wait_until("child started", lambda: app.process_coordinator.is_running)
            assert app.process_coordinator.is_running
            app.query_one("#btn-cancel-task", Button).press()
            await _settle(pilot)
            assert not app.process_coordinator.is_running
            assert str(app.query_one("#checks-badge", Static).render()).strip() == ""

            # Start again and quit directly: on_unmount must shut down child cleanly
            app.query_one("#btn-run-checks", Button).press()
            await wait_until("child started", lambda: app.process_coordinator.is_running)
            assert app.process_coordinator.is_running
        assert not app.process_coordinator.is_running

    asyncio.run(scenario())


def test_a10_malformed_manifest_and_trust_cancel_do_not_break_app(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import sys

    (repo / "package.json").write_text("[]", encoding="utf-8")
    (repo / "Makefile").write_text("ok:\n\techo ok\n", encoding="utf-8")

    spawned: list[object] = []
    orig_exec = asyncio.create_subprocess_exec

    async def spy_exec(*args: str, **kwargs: object) -> object:
        if args and args[0] == sys.executable:
            spawned.append(args)
        return await orig_exec(*args, **kwargs)  # type: ignore[arg-type]

    monkeypatch.setattr(asyncio, "create_subprocess_exec", spy_exec)

    async def scenario() -> None:
        app = GitRepoBrowserApp(str(repo))
        async with _run_app(app) as pilot:
            # Refresh succeeded despite package.json containing []
            assert app.query_one("#commits-table", DataTable).row_count == 2
            assert any(t["name"] == "ok" for t in app.tasks_cache)

            app.tasks_cache = [{"source": "Makefile", "name": "ok", "cmd": [sys.executable, "-V"]}]
            app._render_tasks()
            app.query_one("#tabs", TabbedContent).active = "tab-tasks"
            await pilot.pause()
            app.query_one("#tasks-table", DataTable).focus()
            await pilot.press("down", "up")
            app.query_one("#btn-run-task", Button).press()
            await pilot.pause()
            assert isinstance(app.screen, ConfirmModal)
            await pilot.click("#cancel")
            await pilot.pause()
            assert spawned == []

    asyncio.run(scenario())


def test_a11_failed_staged_diff_does_not_invoke_drafter(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import sys

    drafter_calls: list[str] = []
    monkeypatch.setenv("GIT_BROWSER_LLM_CMD", f'"{sys.executable}" -c "print(\'nope\')"')

    async def fake_draft(diff: str, _cmd: list[str], _cwd: str) -> tuple[bool, str]:
        drafter_calls.append(diff)
        return True, "unused"

    monkeypatch.setattr("gitcockpit.app.draft_commit_message", fake_draft)

    async def scenario() -> None:
        app = GitRepoBrowserApp(str(repo))

        async def fail_staged_diff() -> tuple[bool, str, bool]:
            return False, "fatal: staged diff error", False

        monkeypatch.setattr(app.git, "get_staged_diff", fail_staged_diff)
        async with _run_app(app) as pilot:
            await pilot.press("C")
            assert isinstance(app.screen, CommitModal)
            await pilot.click("#draft-ai")
            await _settle(pilot, "handle_draft_ai")
            assert drafter_calls == []
            await pilot.click("#cancel")

    asyncio.run(scenario())


def test_a12_filter_uses_cached_issues_and_delayed_save_keeps_ui_responsive(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import time

    async def scenario() -> None:
        app = GitRepoBrowserApp(str(repo))
        app.issue_store.add_issue("Alpha", "body a")
        app.issue_store.add_issue("Beta", "body b")
        async with _run_app(app) as pilot:
            load_calls = 0
            orig_load = app.issue_store.load

            def counting_load() -> list[dict]:
                nonlocal load_calls
                load_calls += 1
                return orig_load()

            monkeypatch.setattr(app.issue_store, "load", counting_load)

            await pilot.press("/")
            await pilot.press(*"Alpha")
            assert load_calls == 0
            await pilot.press("escape")
            assert load_calls == 0

            # Restore original load and simulate a slow disk save
            monkeypatch.setattr(app.issue_store, "load", orig_load)
            orig_add = app.issue_store.add_issue

            def slow_add(title: str, body: str, label: str = "task") -> dict:
                time.sleep(0.35)
                return orig_add(title, body, label)

            monkeypatch.setattr(app.issue_store, "add_issue", slow_add)
            await pilot.press("n")
            app.screen.query_one("#issue-title", Input).value = "Slow save"
            await pilot.click("#create")
            # Immediately switch tabs while slow disk write runs in worker thread
            tabs = app.query_one("#tabs", TabbedContent)
            tabs.active = "tab-branches"
            assert tabs.active == "tab-branches"
            await _settle(pilot)
            assert any(i["title"] == "Slow save" for i in app.local_issues_cache)

    asyncio.run(scenario())


def test_legacy_migration_from_confirmation(repo: Path) -> None:
    legacy = repo / "local_issues.json"
    legacy.write_text('[{"id":1,"title":"private","status":"open"}]', encoding="utf-8")

    async def scenario() -> None:
        app = GitRepoBrowserApp(str(repo))
        async with _run_app(app) as pilot:
            await wait_until("migration dialog", lambda: isinstance(app.screen, ConfirmModal))
            assert isinstance(app.screen, ConfirmModal)
            await _click_confirm(pilot)
            await wait_until(
                "migration refresh",
                lambda: bool(app.local_issues_cache) and legacy.name not in app.status_map,
            )
            assert not legacy.exists()
            assert app.issue_store.load()[0]["title"] == "private"
            assert app.query_one("#issues-table", DataTable).row_count == 1
            assert (await app.git.stage_all())[0]
            ok, names = await app.git.run_git("diff", "--cached", "--name-only")
            assert ok and "local_issues.json" not in names

    asyncio.run(scenario())


def test_refresh_during_locked_issue_save(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import threading

    async def scenario() -> None:
        t0 = time.monotonic()
        milestones: dict[str, float] = {}

        def mark(name: str) -> None:
            milestones[name] = round(time.monotonic() - t0, 4)

        def fail_timeout(step: str, target_app: GitRepoBrowserApp) -> None:
            tasks = [t.get_name() for t in asyncio.all_tasks()]
            pytest.fail(
                f"locked-save timed out at {step}, milestones={milestones}, "
                f"tasks={tasks}, workers={_active_workers(target_app)}"
            )

        app = GitRepoBrowserApp(str(repo))
        async with _run_app(app):
            mark("initial_refresh")
            store = app.issue_store
            save = store._save_unlocked
            configure = store.configure
            saving = threading.Event()
            configuring = threading.Event()
            release = threading.Event()

            def locked_save(rows):
                saving.set()
                assert release.wait(timeout=5)
                save(rows)

            def observe_configure(**kwargs):
                configuring.set()
                configure(**kwargs)

            monkeypatch.setattr(store, "_save_unlocked", locked_save)
            monkeypatch.setattr(store, "configure", observe_configure)
            task = asyncio.create_task(asyncio.to_thread(store.add_issue, "locked", ""))
            worker = None
            try:
                if not await asyncio.to_thread(saving.wait, 5):
                    fail_timeout("lock_acquired", app)
                mark("lock_acquired")
                worker = app.refresh_all_data()
                if not await asyncio.to_thread(configuring.wait, 5):
                    fail_timeout("configure_entered", app)
                mark("configure_entered")
                await asyncio.sleep(0)
                assert not task.done()
            finally:
                release.set()
                mark("save_released")
                try:
                    await asyncio.wait_for(task, 10)
                except TimeoutError:
                    fail_timeout("save_join", app)
            assert worker is not None
            try:
                await asyncio.wait_for(worker.wait(), 10)
            except TimeoutError:
                fail_timeout("worker_finished", app)
            mark("worker_finished")
            assert app.local_issues_cache[0]["title"] == "locked"
        mark("app_shutdown")
        # Late preview completion must be harmless once the detail pane is gone.
        app._show_detail("late result")

    asyncio.run(scenario())


async def _open_tab(app, pilot, name: str) -> DataTable:
    app.query_one("#tabs", TabbedContent).active = f"tab-{name}"
    await pilot.pause()
    table = app.query_one(f"#{name}-table", DataTable)
    table.focus()
    await pilot.pause()
    return table


def test_cursor_follows_file_through_repeated_staging(repo: Path) -> None:
    for name in ("b.txt", "c.txt", "d.txt"):
        (repo / name).write_text("x\n", encoding="utf-8")

    async def scenario() -> None:
        app = GitRepoBrowserApp(str(repo))
        async with _run_app(app) as pilot:
            table = await _open_tab(app, pilot, "status")
            await pilot.press("down", "down")
            assert app.selected_status_path == "c.txt"
            for expected in ("A ", "??", "A "):  # no cursor movement in between
                await pilot.press("space")
                await _settle(pilot)
                assert app.status_map["c.txt"] == expected
                assert app.selected_status_path == "c.txt"
                entry = app._current_status_entry()
                assert entry is not None and entry.path == "c.txt"
            assert table.has_focus

    asyncio.run(scenario())


def test_cursor_moves_to_neighbour_when_file_disappears(repo: Path) -> None:
    (repo / "z.txt").write_text("x\n", encoding="utf-8")

    async def scenario() -> None:
        app = GitRepoBrowserApp(str(repo))
        async with _run_app(app) as pilot:
            await _open_tab(app, pilot, "status")
            await pilot.press("down")
            assert app.selected_status_path == "new.txt"
            await pilot.press("x")
            await _click_confirm(pilot)
            await _settle(pilot)
            assert "new.txt" not in app.status_map
            assert app.selected_status_path == "z.txt"

    asyncio.run(scenario())


def test_commit_cursor_survives_refresh_and_previews_it(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def scenario() -> None:
        app = GitRepoBrowserApp(str(repo))
        async with _run_app(app) as pilot:
            shown: list[str] = []
            original = app._show_detail

            def record(content, *args, **kwargs):
                shown.append(content)
                original(content, *args, **kwargs)

            monkeypatch.setattr(app, "_show_detail", record)
            table = await _open_tab(app, pilot, "commits")
            await pilot.press("down")
            first = app.selected_commit
            assert first
            shown.clear()
            app.refresh_all_data()
            await _settle(pilot)
            await wait_until("preview", lambda: bool(shown) and first in shown[-1])
            assert table.cursor_row == 1
            assert app._current_commit_target() == first

    asyncio.run(scenario())


def test_stash_cursor_follows_message_when_refs_shift(repo: Path) -> None:
    async def scenario() -> None:
        app = GitRepoBrowserApp(str(repo))
        async with _run_app(app) as pilot:
            await app.git.stash_push("older")
            app.refresh_all_data()
            await _settle(pilot)
            await _open_tab(app, pilot, "stashes")
            app.selected_stash = "stash@{0}"
            (repo / "a.txt").write_text("again\n", encoding="utf-8")
            await app.git.stash_push("newer")
            app.refresh_all_data()
            await _settle(pilot)
            assert app.selected_stash == "stash@{1}"

    asyncio.run(scenario())


def test_footer_and_toolbars_fit_active_tab(repo: Path) -> None:
    async def scenario() -> None:
        app = GitRepoBrowserApp(str(repo))
        async with _run_app(app) as pilot:

            def keys() -> set[str]:
                return {b.binding.action for b in app.screen.active_bindings.values()}

            assert "cherry_pick" in keys()
            assert "toggle_stage" not in keys()
            await _open_tab(app, pilot, "status")
            assert "toggle_stage" in keys()
            assert "cherry_pick" not in keys()

            for width in (80, 120):
                await pilot.resize_terminal(width, 40)
                for name in ("commits", "status", "branches", "tags", "stashes", "issues"):
                    table = await _open_tab(app, pilot, name)
                    pane = app.query_one(f"#tab-{name}")
                    buttons = list(pane.query(Button))
                    assert buttons
                    for button in buttons:
                        assert button.region.width > 0
                        assert pane.region.contains_region(button.region), (width, button.id)
                        assert button.region.bottom <= table.region.y
                    if width == 120:
                        await wait_until(
                            f"footer keys ready on {name}",
                            lambda: (
                                bool(app.query("FooterKey.-command-palette"))
                                and bool(app.query("FooterKey").exclude(".-command-palette"))
                                and app.query_one("FooterKey.-command-palette").region.width > 0
                            ),
                        )
                        palette = app.query_one("FooterKey.-command-palette")
                        footer_keys = list(app.query("FooterKey").exclude(".-command-palette"))
                        assert footer_keys
                        # The palette key is docked on top of whatever reaches it.
                        assert all(k.region.right <= palette.region.x for k in footer_keys)

    asyncio.run(scenario())


def test_escape_cancels_every_dialog(repo: Path) -> None:
    async def scenario() -> None:
        app = GitRepoBrowserApp(str(repo))
        async with _run_app(app) as pilot:
            for modal in (
                NewBranchModal(),
                ConfirmDeleteBranchModal("x"),
                ConfirmModal("Sure?"),
                NewStashModal(),
                CommitModal(),
                NewIssueModal(),
                NewTagModal(),
                ResetModal("abc"),
                TodoScannerModal([("a.txt", 1, "TODO")]),
                PushUpstreamModal("main", ["origin"]),
            ):
                results: list[object] = []
                app.push_screen(modal, results.append)
                await pilot.pause()
                assert app.screen is modal
                await pilot.press("escape")
                await pilot.pause()
                assert app.screen is not modal
                assert results == [None]

    asyncio.run(scenario())


def test_commit_message_survives_failure_and_cancel(repo: Path) -> None:
    async def scenario() -> None:
        app = GitRepoBrowserApp(str(repo))
        async with _run_app(app) as pilot:

            async def open_dialog() -> TextArea:
                await pilot.press("C")
                await wait_until("dialog", lambda: isinstance(app.screen, CommitModal))
                await pilot.pause()
                return app.screen.query_one("#commit-msg", TextArea)

            area = await open_dialog()
            assert app.screen.query("#nothing-staged")
            area.text = "kept"
            await pilot.click("#submit-commit")  # nothing staged, so git refuses
            await _settle(pilot)
            assert app.commits_cache[0]["subject"] == "second"

            area = await open_dialog()
            assert area.text == "kept"
            area.text = "kept after cancel"
            app.screen.query_one("#commit-amend", Checkbox).value = True
            await pilot.pause()
            await pilot.press("escape")
            await pilot.pause()

            await app.git.toggle_stage(" M", "a.txt")
            area = await open_dialog()
            assert area.text == "kept after cancel"
            assert not app.screen.query_one("#commit-amend", Checkbox).value
            assert not app.screen.query("#nothing-staged")
            await pilot.click("#submit-commit")
            await _settle(pilot)
            await wait_until(
                "commit", lambda: app.commits_cache[0]["subject"] == "kept after cancel"
            )
            assert (await open_dialog()).text == ""

    asyncio.run(scenario())


@pytest.mark.parametrize("error", [FileNotFoundError("gh"), PermissionError("denied")])
def test_github_sync_without_working_gh(
    repo: Path, monkeypatch: pytest.MonkeyPatch, error: OSError
) -> None:
    original = asyncio.create_subprocess_exec

    async def fake_exec(*args, **kwargs):
        if args[0] == "gh":
            raise error
        return await original(*args, **kwargs)

    monkeypatch.setattr(asyncio, "create_subprocess_exec", fake_exec)

    async def scenario() -> None:
        app = GitRepoBrowserApp(str(repo))
        async with _run_app(app) as pilot:
            messages: list[str] = []
            app.notify = lambda message, **_: messages.append(message)
            app.query_one("#btn-sync-gh", Button).press()
            await _settle(pilot, "btn_sync_gh")
            assert any("gh" in m and "Fetching" not in m for m in messages)
            assert app.is_running

    asyncio.run(scenario())


def test_issue_branch_and_commit_ref_linking(repo: Path) -> None:
    async def scenario() -> None:
        app = GitRepoBrowserApp(str(repo))
        async with _run_app(app) as pilot:
            app.issue_store.add_issue("Fix parser crash", "details", "bug")
            app.refresh_all_data()
            await _settle(pilot)

            app.query_one("#tabs", TabbedContent).active = "tab-issues"
            await pilot.pause()
            table = app.query_one("#issues-table", DataTable)
            table.focus()
            await pilot.pause()
            assert app.selected_issue_id == 1

            await pilot.press("B")
            await wait_until("branch modal", lambda: isinstance(app.screen, NewBranchModal))
            branch_input = app.screen.query_one("#branch-name", Input)
            assert branch_input.value == "issue-1-fix-parser-crash"
            await pilot.press("enter")
            await _settle(pilot)
            await wait_until(
                "issue branch active", lambda: app.current_branch == "issue-1-fix-parser-crash"
            )

            await pilot.press("C")
            await wait_until("commit modal", lambda: isinstance(app.screen, CommitModal))
            commit_text = app.screen.query_one("#commit-msg", TextArea).text
            assert "Refs #1" in commit_text
            await pilot.press("escape")
            await pilot.pause()

    asyncio.run(scenario())


def test_prs_tab_refresh_and_open(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import json
    import shutil

    original_which = shutil.which
    monkeypatch.setattr(
        shutil, "which", lambda name: "/usr/bin/gh" if name == "gh" else original_which(name)
    )

    pr_payload = json.dumps(
        [
            {
                "number": 42,
                "title": "Add PR tab",
                "state": "OPEN",
                "headRefName": "feat/prs",
                "url": "https://github.com/example/repo/pull/42",
                "statusCheckRollup": [{"name": "ci", "conclusion": "SUCCESS"}],
            }
        ]
    )

    async def scenario() -> None:
        app = GitRepoBrowserApp(str(repo))
        gh_calls: list[tuple[str, ...]] = []

        async def fake_run_gh(*args: str) -> str | None:
            gh_calls.append(args)
            if args[:2] == ("pr", "list"):
                return pr_payload
            return ""

        app._run_gh = fake_run_gh
        async with _run_app(app) as pilot:
            app.query_one("#tabs", TabbedContent).active = "tab-prs"
            await pilot.pause()
            app.query_one("#btn-refresh-prs", Button).press()
            await _settle(pilot, "btn_refresh_prs")
            tbl = app.query_one("#prs-table", DataTable)
            assert tbl.row_count == 1
            tbl.focus()
            await pilot.pause()
            assert app.selected_pr_number == 42

            await pilot.press("o")
            await _settle(pilot, "_open_gh_pr_worker")
            assert ("pr", "view", "42", "--web") in gh_calls

    asyncio.run(scenario())


def test_repo_notes_persistence_and_clean_status(repo: Path) -> None:
    async def scenario() -> None:
        app = GitRepoBrowserApp(str(repo))
        async with _run_app(app) as pilot:
            app.query_one("#tabs", TabbedContent).active = "tab-notes"
            await pilot.pause()
            editor = app.query_one("#notes-editor", TextArea)
            editor.text = "# Repo Notes\nRemember to run tests."
            app.query_one("#btn-save-notes", Button).press()
            await _settle(pilot)

            notes_file = repo / ".git" / "repo_notes.md"
            assert notes_file.is_file()
            assert notes_file.read_text(encoding="utf-8") == "# Repo Notes\nRemember to run tests."
            assert "repo_notes.md" not in app.status_map

        app2 = GitRepoBrowserApp(str(repo))
        async with _run_app(app2):
            assert (
                app2.query_one("#notes-editor", TextArea).text
                == "# Repo Notes\nRemember to run tests."
            )

    asyncio.run(scenario())


def test_copy_active_item_fallback(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import gitcockpit.workspace as ws

    monkeypatch.setattr(ws.shutil, "which", lambda _name: None)

    async def scenario() -> None:
        app = GitRepoBrowserApp(str(repo))
        copied: list[str] = []
        app.copy_to_clipboard = copied.append  # type: ignore[method-assign]
        async with _run_app(app) as pilot:
            table = app.query_one("#commits-table", DataTable)
            table.focus()
            await pilot.pause()
            await pilot.press("down")
            await wait_until("commit selected", lambda: app.selected_commit is not None)
            expected = app.selected_commit
            await pilot.press("Y")
            await _settle(pilot)
            assert copied == [expected]

    asyncio.run(scenario())


def test_multi_repo_switcher(repo: Path, repo_template: Path, tmp_path: Path) -> None:
    import shutil

    from conftest import run_git

    repo2 = shutil.copytree(repo_template, tmp_path / "other-repo")
    (repo2 / "extra.txt").write_text("hi\n", encoding="utf-8")
    run_git(repo2, "add", "extra.txt")
    run_git(repo2, "commit", "-m", "other-repo-commit")
    expected_repo2 = str(repo2.resolve())

    async def scenario() -> None:
        app = GitRepoBrowserApp(str(repo))
        async with _run_app(app) as pilot:
            await pilot.press("ctrl+o")
            await wait_until("switcher modal", lambda: isinstance(app.screen, RepoSwitcherModal))
            app.screen.query_one("#repo-filter", Input).value = str(repo2)
            await pilot.press("enter")
            await _settle(pilot)
            await wait_until(
                "switched repo",
                lambda: (
                    bool(app.commits_cache)
                    and app.commits_cache[0]["subject"] == "other-repo-commit"
                ),
            )
            assert app.git.repo_path == expected_repo2

    asyncio.run(scenario())


def test_live_working_tree_watcher(repo: Path) -> None:
    async def scenario() -> None:
        app = GitRepoBrowserApp(str(repo), watch_interval=0.15)
        async with _run_app(app):
            assert "watched.txt" not in app.status_map
            (repo / "watched.txt").write_text("changed externally\n", encoding="utf-8")
            await wait_until("watcher detected new file", lambda: "watched.txt" in app.status_map)

    asyncio.run(scenario())


def test_build_dist_dirty_guard_and_streaming(repo: Path) -> None:
    import sys

    from textual.widgets import RichLog

    from gitcockpit.tasks import format_command

    dist_dir = repo / "dist"
    dist_dir.mkdir()
    stale = dist_dir / "stale.txt"
    stale.write_text("old", encoding="utf-8")

    script = (
        "from pathlib import Path; "
        "print('step-1', flush=True); "
        "Path('dist').mkdir(exist_ok=True); "
        "Path('dist/artifact.txt').write_text('built', encoding='utf-8'); "
        "print('step-2', flush=True)"
    )
    cmd_str = format_command([sys.executable, "-c", script])

    async def scenario() -> None:
        app = GitRepoBrowserApp(str(repo))
        async with _run_app(app) as pilot:
            await pilot.press("ctrl+b")
            await wait_until("build modal", lambda: isinstance(app.screen, BuildDistModal))
            # Dirty repo blocks build until override checkbox is checked.
            app.screen.query_one("#build-cmd", Input).value = cmd_str
            await pilot.click("#start-build")
            button = app.screen.query_one("#start-build", Button)
            await wait_until("build button ready", lambda: not button.has_class("-active"))
            assert isinstance(app.screen, BuildDistModal)

            app.screen.query_one("#allow-dirty", Checkbox).value = True
            await pilot.click("#start-build")
            await wait_until(
                "build modal closed", lambda: not isinstance(app.screen, BuildDistModal)
            )
            await _settle(pilot)

            rendered = "\n".join(line.text for line in app.query_one("#detail-view", RichLog).lines)
            assert "step-1" in rendered
            assert "step-2" in rendered
            assert "[Build succeeded]" in rendered
            assert "Artifact Manifest:" in rendered
            assert "artifact.txt" in rendered

    asyncio.run(scenario())
    assert not stale.exists()
    assert (dist_dir / "artifact.txt").read_text(encoding="utf-8") == "built"


def test_build_dist_twine_check(repo: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    import sys

    from textual.widgets import RichLog

    import gitcockpit.app as app_module
    from gitcockpit.tasks import format_command

    script = (
        "import zipfile; from pathlib import Path; "
        "Path('dist').mkdir(exist_ok=True); "
        "zf = zipfile.ZipFile('dist/demo-0.1.0-py3-none-any.whl', 'w'); "
        "zf.writestr('demo/__init__.py', ''); zf.close()"
    )
    cmd_str = format_command([sys.executable, "-c", script])
    monkeypatch.setattr(
        app_module,
        "detect_twine_check_command",
        lambda _artifacts: [sys.executable, "-c", "print('Checking dist: PASSED')"],
    )
    monkeypatch.setattr(
        app_module.shutil,
        "which",
        lambda name: "/usr/bin/twine" if name == "twine" else None,
    )

    async def scenario() -> None:
        app = GitRepoBrowserApp(str(repo))
        async with _run_app(app) as pilot:
            await pilot.press("ctrl+b")
            await wait_until("build modal", lambda: isinstance(app.screen, BuildDistModal))
            app.screen.query_one("#allow-dirty", Checkbox).value = True
            app.screen.query_one("#check-artifacts", Checkbox).value = True
            app.screen.query_one("#build-cmd", Input).value = cmd_str
            await pilot.click("#start-build")
            await wait_until(
                "build modal closed", lambda: not isinstance(app.screen, BuildDistModal)
            )
            await _settle(pilot)

            rendered = "\n".join(line.text for line in app.query_one("#detail-view", RichLog).lines)
            assert "wheel entries: demo/" in rendered
            assert "Checking dist: PASSED" in rendered
            assert "[Artifact check PASSED]" in rendered

    asyncio.run(scenario())


def test_version_tag_prompts_build_dist(repo: Path) -> None:
    async def scenario() -> None:
        app = GitRepoBrowserApp(str(repo))
        async with _run_app(app) as pilot:
            await pilot.press("t")
            await wait_until("tag modal", lambda: isinstance(app.screen, NewTagModal))
            app.screen.query_one("#tag-name", Input).value = "v0.4.0"
            await pilot.click("#create-tag")
            await wait_until("build prompt", lambda: isinstance(app.screen, ConfirmModal))
            await _click_confirm(pilot)
            await wait_until("build modal opened", lambda: isinstance(app.screen, BuildDistModal))
            await pilot.press("escape")
            await pilot.pause()

    asyncio.run(scenario())


def test_release_handoff_dry_run_and_confirmed_upload(
    repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import sys

    from textual.widgets import RichLog

    import gitcockpit.app as app_module

    dist_dir = repo / "dist"
    dist_dir.mkdir()
    (dist_dir / "demo-0.1.0-py3-none-any.whl").write_bytes(b"wheel")

    monkeypatch.setattr(app_module.shutil, "which", lambda _name: "/usr/bin/tool")
    monkeypatch.setattr(
        app_module,
        "build_pypi_publish_command",
        lambda _artifacts, *, dry_run=True: [
            sys.executable,
            "-c",
            f"print('PYPI_DRY={dry_run}')",
        ],
    )
    monkeypatch.setattr(
        app_module,
        "build_gh_release_upload_command",
        lambda tag, _artifacts: [sys.executable, "-c", f"print('GH_UPLOAD={tag}')"],
    )

    async def scenario() -> None:
        app = GitRepoBrowserApp(str(repo))
        async with _run_app(app) as pilot:
            # PyPI dry-run runs directly without destructive confirmation.
            await pilot.press("ctrl+u")
            await wait_until("release modal", lambda: isinstance(app.screen, ReleaseHandoffModal))
            await pilot.click("#release-pypi-dry")
            await _settle(pilot)
            rendered = "\n".join(line.text for line in app.query_one("#detail-view", RichLog).lines)
            assert "PYPI_DRY=True" in rendered
            assert "[Release action succeeded]" in rendered

            # GitHub Release upload requires explicit confirmation.
            await pilot.press("ctrl+u")
            await wait_until("release modal", lambda: isinstance(app.screen, ReleaseHandoffModal))
            app.screen.query_one("#release-tag", Input).value = "v0.4.0"
            await pilot.click("#release-gh-upload")
            await wait_until("confirm upload", lambda: isinstance(app.screen, ConfirmModal))
            await _click_confirm(pilot)
            await _settle(pilot)
            rendered = "\n".join(line.text for line in app.query_one("#detail-view", RichLog).lines)
            assert "GH_UPLOAD=v0.4.0" in rendered
            assert "[Release action succeeded]" in rendered

    asyncio.run(scenario())


def test_issue_branch_prefill_does_not_leak_on_cancel(repo: Path) -> None:
    from conftest import run_git

    run_git(repo, "switch", "-c", "issue-9-demo")

    async def scenario() -> None:
        app = GitRepoBrowserApp(str(repo))
        async with _run_app(app) as pilot:
            await pilot.press("C")
            await wait_until("commit modal", lambda: isinstance(app.screen, CommitModal))
            assert "Refs #9" in app.screen.query_one("#commit-msg", TextArea).text
            await pilot.press("escape")
            await pilot.pause()

            await app.git.switch_branch("main")
            app.refresh_all_data()
            await _settle(pilot)
            assert app.current_branch == "main"

            await pilot.press("C")
            await wait_until("commit modal on main", lambda: isinstance(app.screen, CommitModal))
            assert app.screen.query_one("#commit-msg", TextArea).text == ""
            await pilot.press("escape")
            await pilot.pause()

    asyncio.run(scenario())


def test_build_dist_cancellation(repo: Path) -> None:
    import sys

    from textual.widgets import RichLog

    from gitcockpit.tasks import format_command

    script = "import time; print('BUILD_READY', flush=True); time.sleep(30)"
    cmd_str = format_command([sys.executable, "-c", script])

    async def scenario() -> None:
        app = GitRepoBrowserApp(str(repo))
        async with _run_app(app) as pilot:
            await pilot.press("ctrl+b")
            await wait_until("build modal", lambda: isinstance(app.screen, BuildDistModal))
            app.screen.query_one("#allow-dirty", Checkbox).value = True
            app.screen.query_one("#clean-output", Checkbox).value = False
            app.screen.query_one("#build-cmd", Input).value = cmd_str
            await pilot.click("#start-build")
            await wait_until("build running", lambda: app.build_coordinator.is_running)

            await pilot.press("ctrl+x")
            await wait_until("build stopped", lambda: not app.build_coordinator.is_running)
            await _settle(pilot)
            rendered = "\n".join(line.text for line in app.query_one("#detail-view", RichLog).lines)
            assert "[Build cancelled]" in rendered

    asyncio.run(scenario())
