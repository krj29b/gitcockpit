"""Main Textual application."""

from __future__ import annotations

import asyncio
import json
import os
import shutil
import subprocess
from collections.abc import Awaitable, Callable, Iterable, Sequence
from contextlib import nullcontext
from pathlib import Path

from rich.syntax import Syntax
from rich.text import Text
from textual import on, work
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.widgets import (
    Button,
    DataTable,
    DirectoryTree,
    Footer,
    Header,
    Input,
    RichLog,
    Static,
    TabbedContent,
    TabPane,
    TextArea,
)

from .dist import (
    build_gh_release_upload_command,
    build_pypi_publish_command,
    clean_output_dir,
    collect_artifact_manifest,
    detect_dist_targets,
    detect_twine_check_command,
    format_artifact_manifest,
    is_version_tag,
)
from .git import AsyncGitHelper, RepoContext, StatusEntry, StatusResult
from .issues import IssueStoreError, LocalIssueStore
from .modals import (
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
from .namib_night import use_namib_night
from .runner import (
    MAX_PREVIEW_LINES,
    ProcessCoordinator,
    check_runner_available,
    read_file_preview,
    split_command_line,
    truncate_preview_text,
)
from .tasks import (
    detect_check_command,
    detect_tasks_with_errors,
    draft_commit_message,
    format_command,
    resolve_llm_command,
)
from .widgets import Toolbar
from .workspace import (
    copy_text_to_clipboard,
    extract_branch_issue_ref,
    format_pr_detail,
    load_recent_repos,
    load_repo_notes,
    notes_path_for,
    parse_gh_prs,
    record_recent_repo,
    save_repo_notes,
    slugify_issue_branch,
)

HIDDEN_DIRS = frozenset(
    {".git", "__pycache__", ".venv", "node_modules", ".mypy_cache", ".pytest_cache", ".ruff_cache"}
)
FILE_MODES = ("content", "blame", "history")
PAGE_SIZE = 100
# Actions that only work on some tabs. Elsewhere they are disabled and left out of the footer.
TAB_ACTIONS: dict[str, frozenset[str]] = {
    "load_more": frozenset({"tab-commits"}),
    "cherry_pick": frozenset({"tab-commits"}),
    "revert_commit": frozenset({"tab-commits"}),
    "reset_commit": frozenset({"tab-commits"}),
    "toggle_stage": frozenset({"tab-status"}),
    "stage_all": frozenset({"tab-status"}),
    "unstage_all": frozenset({"tab-status"}),
    "discard_file": frozenset({"tab-status", "tab-issues"}),
    "delete_branch": frozenset({"tab-branches", "tab-tags"}),
    "git_fetch": frozenset({"tab-branches"}),
    "merge_branch": frozenset({"tab-branches"}),
    "rebase_branch": frozenset({"tab-branches", "tab-issues"}),
    "cycle_file_mode": frozenset({"tab-files"}),
    "edit_issue": frozenset({"tab-files", "tab-status", "tab-search", "tab-issues"}),
    "toggle_issue_state": frozenset({"tab-issues"}),
    "open_gh_issue": frozenset({"tab-issues", "tab-prs"}),
    "save_notes": frozenset({"tab-notes"}),
}
_STATUS_ACTION_BUTTONS = (
    "#btn-stage",
    "#btn-stage-all",
    "#btn-unstage-all",
    "#btn-discard",
    "#btn-commit",
)


class RepoDirectoryTree(DirectoryTree):
    """DirectoryTree that hides `.git` and common build/cache directories."""

    def filter_paths(self, paths: Iterable[Path]) -> list[Path]:
        return [p for p in paths if p.name not in HIDDEN_DIRS]


class GitRepoBrowserApp(App):
    TITLE = "Git Repository Browser"
    AUTO_FOCUS = "#commits-table"
    CSS = """
    Screen {
        layout: vertical;
    }
    #top-bar {
        height: 1;
        background: $primary-darken-2;
        color: $text;
        padding: 0 1;
    }
    #main-split {
        height: 1fr;
    }
    #left-pane {
        width: 45%;
        border-right: solid $primary;
    }
    #right-pane {
        width: 55%;
        padding: 0 1;
    }
    #search-input {
        display: none;
        margin: 0 1;
        border: tall $accent;
    }
    #search-input.visible {
        display: block;
    }
    DataTable, DirectoryTree {
        height: 1fr;
    }
    #notes-editor {
        height: 1fr;
    }
    #detail-view {
        height: 1fr;
        border: solid $surface-lighten-1;
        background: $surface;
        padding: 0 1;
    }
    """

    # Tab-specific keys come first so a narrow footer clips the general ones.
    # Keys with show=False are on the toolbars and in the command palette's key list.
    BINDINGS = [
        Binding("space", "toggle_stage", "Stage"),
        Binding("a", "stage_all", "Stage All"),
        Binding("u", "unstage_all", "Unstage All"),
        Binding("x", "discard_file", "Discard"),
        Binding("y", "cherry_pick", "Cherry-pick"),
        Binding("v", "revert_commit", "Revert"),
        Binding("R", "reset_commit", "Reset"),
        Binding("L", "load_more", "Load More"),
        Binding("d", "delete_branch", "Delete"),
        Binding("f", "git_fetch", "Fetch"),
        Binding("M", "merge_branch", "Merge"),
        Binding("B", "rebase_branch", "Rebase"),
        Binding("m", "cycle_file_mode", "View Mode"),
        Binding("e", "edit_issue", "Edit"),
        Binding("c", "toggle_issue_state", "Close/Reopen"),
        Binding("o", "open_gh_issue", "Open in Browser"),
        Binding("ctrl+s", "save_notes", "Save Notes"),
        Binding("C", "open_commit", "Commit"),
        Binding("p", "git_pull", "Pull"),
        Binding("P", "git_push", "Push"),
        Binding("/", "focus_search", "Search"),
        Binding("r", "refresh_all", "Refresh"),
        Binding("q", "quit", "Quit"),
        Binding("Y", "copy_active_item", "Copy", show=False),
        Binding("ctrl+o", "switch_repo", "Switch Repo", show=False),
        Binding("ctrl+b", "open_build_dist", "Build Dist", show=False),
        Binding("ctrl+x", "cancel_build", "Cancel Build", show=False),
        Binding("ctrl+u", "open_release_handoff", "Release / Publish", show=False),
        Binding("b", "new_branch", "New Branch", show=False),
        Binding("t", "new_tag", "New Tag", show=False),
        Binding("s", "stash_push", "Stash", show=False),
        Binding("n", "new_issue", "New Issue", show=False),
        Binding("i", "toggle_issues", "Toggle Issues", show=False),
        Binding("escape", "clear_search", "Clear Search", show=False),
    ]

    def __init__(
        self,
        repo_path: str = ".",
        enable_issues: bool = True,
        commit_limit: int = 100,
        *,
        watch_interval: float = 0.0,
        recent_repos_path: Path | None = None,
    ) -> None:
        super().__init__()
        self.git = AsyncGitHelper(repo_path)
        self.issue_store = LocalIssueStore(repo_path)
        self.issues_enabled = enable_issues
        self.commit_limit = commit_limit
        self.watch_interval = max(0.0, watch_interval)
        self.recent_repos_path = recent_repos_path

        self.repo_available: bool = False
        self.status_error: str | None = None
        self.in_progress_ops: set[str] = set()
        self.search_query: str = ""
        self.commits_cache: list[dict[str, str]] = []
        self.branches_cache: list[dict[str, str]] = []
        self.current_branch: str = ""
        self.current_head_oid = ""
        self.selected_branch: str | None = None
        self.selected_commit: str | None = None
        self.selected_file: Path | None = None
        self.file_mode: str = "content"
        self.status_map: dict[str, str] = {}
        self.status_entries: dict[str, StatusEntry] = {}
        self.selected_status_path: str | None = None
        self.selected_status_entry: StatusEntry | None = None
        self.stashes_cache: list[dict[str, str]] = []
        self.tags_cache: list[dict[str, str]] = []
        self.selected_tag: str | None = None
        self.selected_stash: str | None = None
        self.gh_issues: list[dict] = []
        self.local_issues_cache: list[dict] = []
        self.issues_cache: list[dict] = []
        self.issues_load_error: str | None = None
        self.selected_issue_id: int | None = None
        self.selected_gh_issue_id: int | None = None
        self.prs_cache: list[dict[str, object]] = []
        self.selected_pr_number: int | None = None
        self.search_hits: list[tuple[str, int, str]] = []
        self.selected_search_hit: tuple[str, int] | None = None
        self.tasks_cache: list[dict[str, object]] = []
        self.selected_task_idx: int | None = None

        self.process_coordinator = ProcessCoordinator()
        self.build_coordinator = ProcessCoordinator()
        self.trusted_exec_roots: set[str] = set()
        self._prompted_legacy_paths: set[Path] = set()
        self._git_op_lock = asyncio.Lock()
        self._issue_op_lock = asyncio.Lock()
        self._checks_generation = 0
        self._commit_draft: tuple[str, bool] = ("", False)
        self._notes_path: Path | None = None
        self._notes_loaded_path: Path | None = None
        self._last_status_snapshot: bytes | None = None
        self._last_build_output_dir: str = "dist"
        self._tabs: TabbedContent | None = None

    def compose(self) -> ComposeResult:
        yield Header(show_clock=True)
        yield Static("Loading repository...", id="top-bar")
        with Horizontal(id="main-split"):
            with Vertical(id="left-pane"):
                yield Input(
                    placeholder="Filter commits, branches, issues... (Enter: apply, Esc: clear)",
                    id="search-input",
                )
                with TabbedContent(id="tabs"):
                    with TabPane("Commits", id="tab-commits"):
                        with Toolbar():
                            yield Button("Load More (L)", id="btn-load-more")
                            yield Button("Cherry-pick (y)", id="btn-cherry-pick")
                            yield Button("Revert (v)", id="btn-revert")
                            yield Button("Reset (R)", id="btn-reset", variant="error")
                        yield DataTable(id="commits-table", cursor_type="row")
                    with TabPane("Status", id="tab-status"):
                        with Toolbar():
                            yield Button("Stage / Unstage (Space)", id="btn-stage")
                            yield Button("Stage All (a)", id="btn-stage-all")
                            yield Button("Unstage All (u)", id="btn-unstage-all")
                            yield Button("Discard (x)", id="btn-discard", variant="error")
                            yield Button("Run Checks", id="btn-run-checks")
                            yield Static("", id="checks-badge")
                            yield Button("Commit (Shift+C)", id="btn-commit", variant="primary")
                        yield DataTable(id="status-table", cursor_type="row")
                    with TabPane("Branches", id="tab-branches"):
                        with Toolbar():
                            yield Button("+ New (b)", id="btn-new-branch", variant="primary")
                            yield Button("Switch (Enter)", id="btn-switch-branch")
                            yield Button("Delete (d)", id="btn-delete-branch", variant="error")
                            yield Button("Pull (p)", id="btn-pull")
                            yield Button("Push (P)", id="btn-push")
                            yield Button("Fetch (f)", id="btn-fetch")
                            yield Button("Merge (M)", id="btn-merge")
                            yield Button("Rebase (B)", id="btn-rebase")
                        yield DataTable(id="branches-table", cursor_type="row")
                    with TabPane("Tags", id="tab-tags"):
                        with Toolbar():
                            yield Button("+ New (t)", id="btn-new-tag", variant="primary")
                            yield Button("Delete (d)", id="btn-delete-tag", variant="error")
                            yield Button("Push", id="btn-push-tag")
                            yield Button("Release", id="btn-release-tag")
                        yield DataTable(id="tags-table", cursor_type="row")
                    with TabPane("Stashes", id="tab-stashes"):
                        with Toolbar():
                            yield Button("Stash (s)", id="btn-stash-push", variant="primary")
                            yield Button("Pop", id="btn-stash-pop")
                            yield Button("Apply", id="btn-stash-apply")
                            yield Button("Drop", id="btn-stash-drop", variant="error")
                        yield DataTable(id="stashes-table", cursor_type="row")
                    with TabPane("Files", id="tab-files"):
                        yield RepoDirectoryTree(self.git.repo_path, id="files-tree")
                    with TabPane("Search", id="tab-search"):
                        yield Input(
                            placeholder="Search repository (Enter)...",
                            id="repo-search-input",
                        )
                        yield DataTable(id="repo-search-table", cursor_type="row")
                    with TabPane("Tasks", id="tab-tasks"):
                        with Toolbar():
                            yield Button("Run (Enter)", id="btn-run-task", variant="primary")
                            yield Button("Cancel", id="btn-cancel-task", variant="error")
                        yield DataTable(id="tasks-table", cursor_type="row")
                    with TabPane("PRs", id="tab-prs"):
                        with Toolbar():
                            yield Button("Refresh PRs", id="btn-refresh-prs", variant="primary")
                            yield Button("Open (o)", id="btn-open-pr")
                        yield DataTable(id="prs-table", cursor_type="row")
                    with TabPane("Issues", id="tab-issues"):
                        with Toolbar():
                            yield Button("+ New (n)", id="btn-new-issue", variant="primary")
                            yield Button("Edit (e)", id="btn-edit-issue")
                            yield Button("Delete (x)", id="btn-delete-issue", variant="error")
                            yield Button("Toggle Open/Closed", id="btn-toggle-issue")
                            yield Button("Create Branch (B)", id="btn-issue-branch")
                            yield Button("Open (o)", id="btn-open-issue")
                            yield Button("Scan TODOs", id="btn-scan-todos")
                            yield Button("Sync GitHub (gh)", id="btn-sync-gh")
                        yield DataTable(id="issues-table", cursor_type="row")
                    with TabPane("Notes", id="tab-notes"):
                        with Toolbar():
                            yield Button("Save (Ctrl+S)", id="btn-save-notes", variant="primary")
                        yield TextArea("", id="notes-editor")
            with Vertical(id="right-pane"):
                yield RichLog(id="detail-view", wrap=False, highlight=True, markup=False)
        yield Footer(compact=True)

    def _load_themes(self) -> None:
        use_namib_night(self)

    def on_mount(self) -> None:
        self._tabs = self.query_one("#tabs", TabbedContent)
        self._setup_tables()
        self._apply_issue_tab_visibility()
        self._apply_pr_tab_visibility()
        self.refresh_all_data()
        self._load_themes()
        if self.watch_interval > 0:
            self.set_interval(self.watch_interval, self._poll_status_if_changed)

    def check_action(self, action: str, parameters: tuple[object, ...]) -> bool | None:
        allowed = TAB_ACTIONS.get(action)
        if allowed is None or self._tabs is None:
            return super().check_action(action, parameters)
        return self._tabs.active in allowed

    @on(TabbedContent.TabActivated, "#tabs")
    def on_tab_activated(self) -> None:
        self.refresh_bindings()

    async def on_unmount(self) -> None:
        await self.process_coordinator.shutdown()
        await self.build_coordinator.shutdown()

    def _setup_tables(self) -> None:
        self.query_one("#commits-table", DataTable).add_columns("Hash", "Author", "When", "Subject")
        self.query_one("#status-table", DataTable).add_columns("State", "File Path")
        self.query_one("#branches-table", DataTable).add_columns(
            "*", "Branch", "Commit", "Sync", "Subject"
        )
        self.query_one("#stashes-table", DataTable).add_columns("Ref", "When", "Message")
        self.query_one("#tags-table", DataTable).add_columns("Tag", "Commit", "Date", "Subject")
        self.query_one("#repo-search-table", DataTable).add_columns("File", "Line", "Match")
        self.query_one("#tasks-table", DataTable).add_columns("Source", "Task", "Command")
        self.query_one("#prs-table", DataTable).add_columns("#", "Branch", "Checks", "Title")
        self.query_one("#issues-table", DataTable).add_columns(
            "ID", "Status", "Label", "Source", "Title"
        )

    def _apply_issue_tab_visibility(self) -> None:
        tabs = self.query_one("#tabs", TabbedContent)
        if self.issues_enabled:
            tabs.show_tab("tab-issues")
        else:
            tabs.hide_tab("tab-issues")

    def _apply_pr_tab_visibility(self) -> None:
        tabs = self.query_one("#tabs", TabbedContent)
        if shutil.which("gh") is not None:
            tabs.show_tab("tab-prs")
        else:
            tabs.hide_tab("tab-prs")

    def _show_detail(
        self,
        content: str,
        lexer: str | None = None,
        highlight_lines: set[int] | None = None,
    ) -> None:
        # A preview can finish while Textual is dismantling the screen.
        if not self.is_running:
            return
        bounded, _ = truncate_preview_text(content, max_lines=MAX_PREVIEW_LINES)
        log = self.query_one("#detail-view", RichLog)
        log.clear()
        if lexer:
            log.write(
                Syntax(
                    bounded,
                    lexer,
                    theme="monokai",
                    line_numbers=True,
                    highlight_lines=highlight_lines,
                )
            )
        else:
            log.write(Text(bounded))

    def _focus_active_tab_widget(self) -> None:
        active = self.query_one("#tabs", TabbedContent).active
        target_map = {
            "tab-commits": "#commits-table",
            "tab-status": "#status-table",
            "tab-branches": "#branches-table",
            "tab-stashes": "#stashes-table",
            "tab-tags": "#tags-table",
            "tab-files": "#files-tree",
            "tab-search": "#repo-search-input",
            "tab-tasks": "#tasks-table",
            "tab-prs": "#prs-table",
            "tab-issues": "#issues-table",
            "tab-notes": "#notes-editor",
        }
        selector = target_map.get(active)
        if selector:
            self.query_one(selector).focus()

    # -----------------------------------------------------------------
    # Visible Row / Selection Invariants
    # -----------------------------------------------------------------

    def _visible_row_key(self, table_id: str) -> str | None:
        tbl = self.query_one(table_id, DataTable)
        if tbl.row_count == 0 or tbl.cursor_row is None:
            return None
        if not (0 <= tbl.cursor_row < tbl.row_count):
            return None
        key = tbl.ordered_rows[tbl.cursor_row].key.value
        return key if isinstance(key, str) else None

    def _refill_table(
        self,
        table_id: str,
        rows: Sequence[tuple[str, tuple[str, ...]]],
        selected: str | None,
        *,
        target: str | None = None,
        missing_to_top: bool = False,
    ) -> str | None:
        """Replace all rows, keep the cursor on the selected item, and return its new key.

        `target` is the item's key in the new rows when that differs from `selected`. If the
        item is gone, the cursor stays at the same height unless `missing_to_top` is set.
        """
        tbl = self.query_one(table_id, DataTable)
        keep = selected is not None and self._visible_row_key(table_id) == selected
        old_row = tbl.cursor_row
        # Rebuilding highlights row 0 first, which would briefly select the wrong item.
        with tbl.prevent(DataTable.RowHighlighted) if keep else nullcontext():
            tbl.clear()
            for key, cells in rows:
                tbl.add_row(*cells, key=key)
            if not keep or not rows:
                return None
            keys = [key for key, _ in rows]
            wanted = target or selected
            if wanted in keys:
                row = keys.index(wanted)
            else:
                row = 0 if missing_to_top else min(old_row, len(keys) - 1)
            tbl.move_cursor(row=row)
        self.call_after_refresh(self._preview_current_row, table_id)
        return keys[row]

    def _preview_current_row(self, table_id: str) -> None:
        """Refresh the preview for a refilled table if its tab is showing."""
        tab_id = f"tab-{table_id.removeprefix('#').removesuffix('-table')}"
        if not self.is_running or not self._on_tab(tab_id):
            return
        if self._visible_row_key(table_id) is None:
            return
        tbl = self.query_one(table_id, DataTable)
        row_key = tbl.ordered_rows[tbl.cursor_row].key
        tbl.post_message(DataTable.RowHighlighted(tbl, tbl.cursor_row, row_key))

    def _current_commit_target(self) -> str | None:
        visible = self._visible_row_key("#commits-table")
        if self.selected_commit and visible == self.selected_commit:
            return self.selected_commit
        return None

    def _current_branch_target(self) -> str | None:
        visible = self._visible_row_key("#branches-table")
        if self.selected_branch and visible == self.selected_branch:
            return self.selected_branch
        return None

    def _current_status_entry(self) -> StatusEntry | None:
        visible = self._visible_row_key("#status-table")
        if visible is None or self.selected_status_entry is None:
            return None
        entry = self.status_entries.get(visible)
        return entry if entry == self.selected_status_entry else None

    def _current_local_issue_id(self) -> int | None:
        visible = self._visible_row_key("#issues-table")
        if self.selected_issue_id is not None and visible == f"local:{self.selected_issue_id}":
            return self.selected_issue_id
        return None

    def _current_gh_issue_id(self) -> int | None:
        visible = self._visible_row_key("#issues-table")
        if (
            self.selected_gh_issue_id is not None
            and visible == f"github:{self.selected_gh_issue_id}"
        ):
            return self.selected_gh_issue_id
        return None

    def _current_selected_issue(self) -> dict | None:
        local_id = self._current_local_issue_id()
        if local_id is not None:
            return next(
                (i for i in self.issues_cache if i["source"] == "local" and i["id"] == local_id),
                None,
            )
        gh_id = self._current_gh_issue_id()
        if gh_id is not None:
            return next(
                (i for i in self.issues_cache if i["source"] == "github" and i["id"] == gh_id),
                None,
            )
        return None

    def _current_pr_number(self) -> int | None:
        visible = self._visible_row_key("#prs-table")
        if self.selected_pr_number is not None and visible == str(self.selected_pr_number):
            return self.selected_pr_number
        return None

    def _set_status_actions_enabled(self, enabled: bool) -> None:
        for selector in _STATUS_ACTION_BUTTONS:
            self.query_one(selector, Button).disabled = not enabled

    def _invalidate_checks_badge(self) -> None:
        self._checks_generation += 1
        self.query_one("#checks-badge", Static).update("")

    # -----------------------------------------------------------------
    # Search Bar Handlers
    # -----------------------------------------------------------------

    def action_focus_search(self) -> None:
        search = self.query_one("#search-input", Input)
        search.add_class("visible")
        search.focus()

    def action_clear_search(self) -> None:
        search = self.query_one("#search-input", Input)
        if search.has_class("visible"):
            search.value = ""
            search.remove_class("visible")
            self.search_query = ""
            self._render_commits()
            self._render_branches()
            self._render_prs()
            self._render_issues()
            self._focus_active_tab_widget()

    @on(Input.Changed, "#search-input")
    def on_search_changed(self, event: Input.Changed) -> None:
        self.search_query = event.value.strip().lower()
        self._render_commits()
        self._render_branches()
        self._render_prs()
        self._render_issues()

    @on(Input.Submitted, "#search-input")
    def on_search_submitted(self) -> None:
        self._focus_active_tab_widget()

    # -----------------------------------------------------------------
    # Async Data Loading & Filtered Rendering
    # -----------------------------------------------------------------

    def _load_local_issues_sync(self) -> tuple[list[dict], str | None]:
        try:
            return self.issue_store.load(), None
        except IssueStoreError as exc:
            return [], str(exc)

    def _handle_unavailable_repo(self, ctx: RepoContext) -> None:
        diagnostic = ctx.error or f"Not a Git repository: {ctx.launch_path}"
        self.repo_available = False
        self.status_error = diagnostic
        self.in_progress_ops = set()
        self.commits_cache = []
        self.branches_cache = []
        self.stashes_cache = []
        self.tags_cache = []
        self.tasks_cache = []
        self.prs_cache = []
        self.selected_pr_number = None
        self.local_issues_cache = []
        self.issues_load_error = diagnostic
        self._notes_path = None
        self._notes_loaded_path = None
        self._last_status_snapshot = None
        self.query_one("#top-bar", Static).update(diagnostic)
        self._render_commits()
        self._render_status(StatusResult(ok=False, entries=[], error=diagnostic))
        self._render_branches()
        self._render_stashes()
        self._render_tags()
        self._render_tasks()
        self._render_prs()
        self._render_issues()
        self._invalidate_checks_badge()

    def _sync_files_tree_root(self, worktree_root: Path | None) -> None:
        if worktree_root is None:
            return
        tree = self.query_one("#files-tree", RepoDirectoryTree)
        if tree.path != worktree_root:
            tree.path = worktree_root

    def _maybe_prompt_legacy_migration(self, legacy_paths: list[Path]) -> None:
        if not self.issues_enabled:
            return
        for legacy in legacy_paths:
            if legacy in self._prompted_legacy_paths:
                continue
            self._prompted_legacy_paths.add(legacy)

            def on_confirm(ok: bool | None, path: Path = legacy) -> None:
                if ok:
                    self._run_issue_mutation(
                        lambda: self._migrate_and_load(path),
                        refresh=True,
                    )

            self.push_screen(
                ConfirmModal(
                    "Migrate legacy local issues?",
                    (
                        f"Found working-tree notes at:\n{legacy}\n\n"
                        f"Move them into Git metadata ({self.issue_store.store_path}) "
                        "so Stage All cannot commit them?"
                    ),
                    "Migrate",
                ),
                on_confirm,
            )
            break

    def _migrate_and_load(self, legacy_path: Path) -> tuple[list[dict], str]:
        count = self.issue_store.migrate_legacy_file(legacy_path)
        return self.issue_store.load(), f"Migrated {count} local issue(s) into Git metadata."

    @work(exclusive=True, group="refresh")
    async def refresh_all_data(self) -> None:
        # A Git operation can queue a refresh as the screen is being dismantled.
        if not self.is_running:
            return
        # Contents can change without changing the porcelain status codes.
        self._invalidate_checks_badge()
        ctx = await self.git.resolve_context()
        await asyncio.to_thread(
            self.issue_store.configure, git_dir=ctx.git_dir, worktree_root=ctx.worktree_root
        )
        if not self.is_running:
            return
        if not ctx.is_work_tree:
            self._handle_unavailable_repo(ctx)
            return

        self.repo_available = True
        self._sync_files_tree_root(ctx.worktree_root)
        (
            (repo_name, branch, head_hash, in_progress),
            (commits, status_result, branches),
            (stashes, tags),
            (tasks, task_warnings),
            (local_issues, issue_err),
        ) = await asyncio.gather(
            asyncio.gather(
                self.git.get_repo_name(),
                self.git.get_current_branch(),
                self.git.get_head_hash(),
                self.git.get_in_progress_ops(),
            ),
            asyncio.gather(
                self.git.get_commits(max(self.commit_limit, len(self.commits_cache))),
                self.git.get_status_result(),
                self.git.get_branches(),
            ),
            asyncio.gather(self.git.get_stashes(), self.git.get_tags()),
            asyncio.to_thread(detect_tasks_with_errors, self.git.repo_path),
            asyncio.to_thread(self._load_local_issues_sync),
        )

        if not self.is_running:
            return
        self.current_branch = branch
        self.current_head_oid = head_hash
        self.in_progress_ops = in_progress
        self.tags_cache = tags
        self.stashes_cache = stashes
        self.commits_cache = commits
        self.branches_cache = branches
        self.tasks_cache = tasks
        self.local_issues_cache = local_issues
        self.issues_load_error = issue_err
        self._last_status_snapshot = status_result.raw if status_result.ok else None
        self._notes_path = notes_path_for(ctx.git_dir)

        self._update_top_bar(repo_name, branch, branches)
        self._render_all_tabs(status_result)
        self._notify_refresh_warnings(task_warnings, issue_err)
        await self._sync_workspace_metadata(ctx)

    async def _sync_workspace_metadata(self, ctx: RepoContext) -> None:
        if ctx.worktree_root is not None:
            await asyncio.to_thread(self._record_recent_repo_safe, ctx.worktree_root)
        if self._notes_path != self._notes_loaded_path:
            notes_text = await asyncio.to_thread(load_repo_notes, self._notes_path)
            if self.is_running:
                self.query_one("#notes-editor", TextArea).text = notes_text
                self._notes_loaded_path = self._notes_path
        legacy_paths = await asyncio.to_thread(self.issue_store.find_legacy_paths, ctx.launch_path)
        if self.is_running:
            self._maybe_prompt_legacy_migration(legacy_paths)

    def _record_recent_repo_safe(self, worktree_root: Path) -> None:
        try:
            record_recent_repo(worktree_root, self.recent_repos_path)
        except OSError:
            return

    def _update_top_bar(self, repo_name: str, branch: str, branches: list[dict[str, str]]) -> None:
        issue_badge = "ON" if self.issues_enabled else "OFF"
        sync = next((b["sync"] for b in branches if b["current"] and b["sync"]), "")
        sync_badge = f" [{sync}]" if sync else ""
        op_badge = (
            f"  |  IN PROGRESS: {', '.join(sorted(self.in_progress_ops))}"
            if self.in_progress_ops
            else ""
        )
        self.query_one("#top-bar", Static).update(
            f"Repo: {repo_name}  |  Branch: {branch}{sync_badge}  |  Issues: {issue_badge}"
            f"{op_badge} ('/' to search)"
        )

    def _render_all_tabs(self, status_result: StatusResult) -> None:
        self._render_commits()
        self._render_status(status_result)
        self._render_branches()
        self._render_stashes()
        self._render_tags()
        self._render_tasks()
        self._render_prs()
        self._render_issues()

    def _notify_refresh_warnings(self, task_warnings: list[str], issue_err: str | None) -> None:
        for warn in task_warnings:
            self.notify(f"Task discovery warning ({warn})", severity="warning")
        if issue_err and self.issues_enabled:
            self.notify(f"Local issues error: {issue_err}", severity="error")

    def _status_key_for(self, path: str) -> str | None:
        return next((k for k, e in self.status_entries.items() if e.path == path), None)

    def _render_status(self, result: StatusResult) -> None:
        self.status_error = None if result.ok else result.error
        self._set_status_actions_enabled(result.ok)
        entries = result.entries if result.ok else []
        self._fill_status_rows(entries)
        table = self.query_one("#status-table", DataTable)
        if not result.ok:
            table.add_row("ERR", f"Status unavailable: {result.error}")
        elif not entries:
            table.add_row("--", "Working tree clean")

    def _fill_status_rows(self, entries: list[StatusEntry]) -> None:
        previous = self._current_status_entry()
        previous_key = self._visible_row_key("#status-table") if previous else None
        self.status_entries = {str(idx): entry for idx, entry in enumerate(entries)}
        self.status_map = {entry.path: entry.status for entry in entries}
        # Row keys are positions, so find the same file by path. "gone" matches no row.
        target = (self._status_key_for(previous.path) if previous else None) or "gone"
        rows = [(k, (e.status, e.display_path)) for k, e in self.status_entries.items()]
        key = self._refill_table("#status-table", rows, previous_key, target=target)
        selected = self.status_entries[key] if key else None
        self.selected_status_entry = selected
        self.selected_status_path = selected.path if selected else None

    def _render_tasks(self) -> None:
        rows = []
        for idx, task in enumerate(self.tasks_cache):
            cmd = task["cmd"]
            cmd_str = " ".join(str(part) for part in cmd) if isinstance(cmd, list) else str(cmd)
            rows.append((str(idx), (str(task["source"]), str(task["name"]), cmd_str)))
        selected = None if self.selected_task_idx is None else str(self.selected_task_idx)
        key = self._refill_table("#tasks-table", rows, selected)
        self.selected_task_idx = None if key is None else int(key)

    def _render_tags(self) -> None:
        rows = [
            (t["name"], (t["name"], t["hash"], t["date"], t["subject"])) for t in self.tags_cache
        ]
        self.selected_tag = self._refill_table("#tags-table", rows, self.selected_tag)

    def _render_stashes(self) -> None:
        rows = [(s["ref"], (s["ref"], s["date"], s["message"])) for s in self.stashes_cache]
        self.selected_stash = self._refill_table(
            "#stashes-table", rows, self.selected_stash, target=self._moved_stash_ref()
        )

    def _moved_stash_ref(self) -> str | None:
        """Stash refs are positions that shift on push/drop, so follow the message."""
        selected = self.selected_stash
        if selected is None or self._visible_row_key("#stashes-table") != selected:
            return None
        message = self.query_one("#stashes-table", DataTable).get_row(selected)[2]
        refs = [s["ref"] for s in self.stashes_cache if s["message"] == message]
        return refs[0] if refs and selected not in refs else None

    def _render_commits(self) -> None:
        q = self.search_query
        rows = [
            (c.get("full_hash") or c["hash"], (c["hash"], c["author"], c["date"], c["subject"]))
            for c in self.commits_cache
            if not q
            or any(q in c.get(f, "").lower() for f in ("hash", "full_hash", "author", "subject"))
        ]
        self.selected_commit = self._refill_table(
            "#commits-table", rows, self.selected_commit, missing_to_top=True
        )

    def _render_branches(self) -> None:
        q = self.search_query
        rows = [
            (
                b["name"],
                ("*" if b["current"] else "", b["name"], b["hash"], b["sync"], b["subject"]),
            )
            for b in self.branches_cache
            if not q or any(q in b[f].lower() for f in ("name", "hash", "subject"))
        ]
        self.selected_branch = self._refill_table("#branches-table", rows, self.selected_branch)

    def _render_prs(self) -> None:
        q = self.search_query
        rows = [
            (
                str(pr["number"]),
                (
                    f"#{pr['number']}",
                    str(pr["branch"]),
                    str(pr["checks_summary"]),
                    str(pr["title"]),
                ),
            )
            for pr in self.prs_cache
            if not q
            or q in f"#{pr['number']} {pr['branch']} {pr['checks_summary']} {pr['title']}".lower()
        ]
        selected = None if self.selected_pr_number is None else str(self.selected_pr_number)
        key = self._refill_table("#prs-table", rows, selected)
        self.selected_pr_number = None if key is None else int(key)

    def _render_issues(self) -> None:
        self.issues_cache = self.local_issues_cache + self.gh_issues
        q = self.search_query
        rows = []
        for item in self.issues_cache:
            label, source = item.get("label", ""), item.get("source", "local")
            haystack = f"#{item['id']} {item['status']} {label} {source} {item['title']}".lower()
            if not q or q in haystack:
                cells = (f"#{item['id']}", item["status"].upper(), label, source, item["title"])
                rows.append((f"{item['source']}:{item['id']}", cells))

        selected = None
        if self.selected_issue_id is not None:
            selected = f"local:{self.selected_issue_id}"
        elif self.selected_gh_issue_id is not None:
            selected = f"github:{self.selected_gh_issue_id}"
        self._select_issue_key(self._refill_table("#issues-table", rows, selected))

    def _select_issue_key(self, key: str | None) -> None:
        source, _, raw_id = (key or "").partition(":")
        self.selected_issue_id = int(raw_id) if source == "local" else None
        self.selected_gh_issue_id = int(raw_id) if source == "github" else None

    # -----------------------------------------------------------------
    # Selection & Preview Workers
    # -----------------------------------------------------------------

    @on(DataTable.RowHighlighted, "#commits-table")
    @work(exclusive=True, group="detail")
    async def on_commit_highlighted(self, event: DataTable.RowHighlighted) -> None:
        if event.row_key and isinstance(event.row_key.value, str) and event.row_key.value:
            self.selected_commit = event.row_key.value
            diff_text = await self.git.get_commit_diff(event.row_key.value)
            self._show_detail(diff_text, lexer="diff")
        else:
            self.selected_commit = None

    @on(DataTable.RowHighlighted, "#status-table")
    @work(exclusive=True, group="detail")
    async def on_status_highlighted(self, event: DataTable.RowHighlighted) -> None:
        key = event.row_key.value if event.row_key else None
        entry = self.status_entries.get(key) if isinstance(key, str) else None
        if entry is None:
            self.selected_status_path = None
            self.selected_status_entry = None
            return
        self.selected_status_entry = entry
        self.selected_status_path = entry.path
        if not entry.actionable:
            self._show_detail(
                f"Path contains non-UTF-8 bytes and cannot be previewed:\n{entry.display_path}"
            )
            return
        diff_text = await self.git.get_file_diff(entry.path, orig_path=entry.orig_path)
        self._show_detail(diff_text, lexer="diff")

    @on(DataTable.RowHighlighted, "#branches-table")
    @work(exclusive=True, group="detail")
    async def on_branch_highlighted(self, event: DataTable.RowHighlighted) -> None:
        if event.row_key and isinstance(event.row_key.value, str) and event.row_key.value:
            self.selected_branch = event.row_key.value
            _, out = await self.git.run_git("log", "-n", "15", "--oneline", event.row_key.value)
            self._show_detail(f"Recent commits on {event.row_key.value}:\n\n{out}")
        else:
            self.selected_branch = None

    @on(DataTable.RowHighlighted, "#tags-table")
    @work(exclusive=True, group="detail")
    async def on_tag_highlighted(self, event: DataTable.RowHighlighted) -> None:
        if event.row_key and isinstance(event.row_key.value, str) and event.row_key.value:
            self.selected_tag = event.row_key.value
            self._show_detail(await self.git.show_tag(event.row_key.value), lexer="diff")
        else:
            self.selected_tag = None

    @on(DataTable.RowHighlighted, "#stashes-table")
    @work(exclusive=True, group="detail")
    async def on_stash_highlighted(self, event: DataTable.RowHighlighted) -> None:
        if event.row_key and isinstance(event.row_key.value, str) and event.row_key.value:
            self.selected_stash = event.row_key.value
            self._show_detail(await self.git.stash_show(event.row_key.value), lexer="diff")
        else:
            self.selected_stash = None

    @on(DataTable.RowSelected, "#branches-table")
    def on_branch_selected(self, event: DataTable.RowSelected) -> None:
        if event.row_key and isinstance(event.row_key.value, str) and event.row_key.value:
            self._switch_branch_worker(event.row_key.value)

    @on(DirectoryTree.FileSelected, "#files-tree")
    def on_file_selected(self, event: DirectoryTree.FileSelected) -> None:
        self.selected_file = event.path
        self._load_file_view()

    @work(exclusive=True, group="detail")
    async def _load_file_view(self) -> None:
        path = self.selected_file
        if path is None:
            return
        if self.file_mode == "blame":
            self._show_detail(await self.git.get_blame(str(path)))
        elif self.file_mode == "history":
            self._show_detail(await self.git.get_file_history(str(path)), lexer="diff")
        else:
            try:
                preview = await asyncio.to_thread(read_file_preview, path)
                if preview.is_binary:
                    self._show_detail(preview.text)
                    return
                lexer = Syntax.guess_lexer(str(path), code=preview.text)
                self._show_detail(preview.text, lexer=lexer)
            except Exception as exc:
                self._show_detail(f"Could not read {path}:\n{exc}")

    @on(DataTable.RowHighlighted, "#prs-table")
    def on_pr_highlighted(self, event: DataTable.RowHighlighted) -> None:
        if not event.row_key or not isinstance(event.row_key.value, str) or not event.row_key.value:
            self.selected_pr_number = None
            return
        pr_num = int(event.row_key.value)
        self.selected_pr_number = pr_num
        pr = next((item for item in self.prs_cache if item["number"] == pr_num), None)
        if pr is not None:
            self._show_detail(format_pr_detail(pr))

    @on(DataTable.RowHighlighted, "#issues-table")
    def on_issue_highlighted(self, event: DataTable.RowHighlighted) -> None:
        if not event.row_key or not isinstance(event.row_key.value, str) or not event.row_key.value:
            self.selected_issue_id = None
            self.selected_gh_issue_id = None
            return
        source, raw_id = event.row_key.value.split(":", 1)
        issue_id = int(raw_id)
        self.selected_issue_id = issue_id if source == "local" else None
        self.selected_gh_issue_id = issue_id if source == "github" else None
        for item in self.issues_cache:
            if item["source"] == source and item["id"] == issue_id:
                details = (
                    f"Issue #{item['id']} [{item['status'].upper()}] ({item['source']})\n"
                    f"Title: {item['title']}\n"
                    f"Label: {item.get('label', 'none')}\n"
                    f"{'-' * 60}\n\n"
                    f"{item.get('body', '(No description)')}"
                )
                self._show_detail(details)
                break

    # -----------------------------------------------------------------
    # Actions & Serialized Interactive Git Commands
    # -----------------------------------------------------------------

    def action_refresh_all(self) -> None:
        self.refresh_all_data()
        self.notify("Repository refreshed.")

    def action_new_branch(self) -> None:
        if not self.repo_available:
            return

        def on_modal_close(branch_name: str | None) -> None:
            if branch_name:
                self._git_op_worker(
                    f"Create branch {branch_name}",
                    lambda: self.git.create_branch(branch_name),
                    success_msg=f"Created and switched to '{branch_name}'.",
                )

        self.push_screen(NewBranchModal(), on_modal_close)

    def action_delete_branch(self) -> None:
        tabs = self.query_one("#tabs", TabbedContent)
        if tabs.active == "tab-tags":
            self._delete_tag()
            return
        if tabs.active != "tab-branches":
            return
        target = self._current_branch_target()
        if not target:
            self.notify("Select a branch to delete first.", severity="warning")
            return
        if target == self.current_branch:
            self.notify("Cannot delete the currently checked-out branch.", severity="error")
            return
        if target.startswith("origin/"):
            self.notify("Remote branches cannot be deleted locally.", severity="warning")
            return

        def on_confirm(mode: str | None) -> None:
            if mode in ("soft", "force"):
                force = mode == "force"
                self._git_op_worker(
                    f"Delete branch {target}",
                    lambda: self.git.delete_branch(target, force=force),
                    success_msg=f"Deleted branch '{target}'.",
                )

        self.push_screen(ConfirmDeleteBranchModal(target), on_confirm)

    @work(group="git_ops")
    async def _switch_branch_worker(self, branch_name: str) -> None:
        async with self._git_op_lock:
            if branch_name == self.current_branch:
                self.notify(f"Already on branch '{branch_name}'.")
                return
            self.notify(f"Switching to '{branch_name}'...")
            ok, out = await self.git.switch_branch(branch_name)
            self._invalidate_checks_badge()
            if ok:
                self.notify(f"Switched to '{branch_name}'.")
            else:
                self.notify(f"Switch failed: {out}", severity="error")
            self.refresh_all_data()

    @work(group="git_ops")
    async def action_git_pull(self) -> None:
        if not self.repo_available:
            return
        async with self._git_op_lock:
            self.notify("Running git pull...")
            ok, out = await self.git.pull()
            self._invalidate_checks_badge()
            if ok:
                summary = out.splitlines()[-1] if out else "Up to date."
                self.notify(f"Pull complete: {summary}")
            else:
                self.notify(f"Pull failed: {out}", severity="error")
            self.refresh_all_data()

    @work(group="git_ops")
    async def action_git_push(self) -> None:
        if not self.repo_available:
            return
        async with self._git_op_lock:
            self.notify("Running git push...")
            ok, out = await self.git.push()
            if ok:
                self.notify("Push complete.")
                self.refresh_all_data()
                return
            if "no upstream branch" in out.lower():
                branch = await self.git.get_current_branch()
                remotes = await self.git.get_remotes()
                if branch and not branch.startswith("HEAD") and remotes:
                    self._prompt_push_upstream(branch, remotes)
                    return
            self.notify(f"Push failed: {out}", severity="error")
            self.refresh_all_data()

    def _prompt_push_upstream(self, branch: str, remotes: list[str]) -> None:
        def on_selected(remote: str | None) -> None:
            if remote:
                self._git_op_worker(
                    f"Push {remote}/{branch}",
                    lambda: self.git.push_set_upstream(remote, branch),
                    success_msg=f"Pushed '{branch}' and set upstream to '{remote}/{branch}'.",
                )
            else:
                self.notify("Push cancelled.")

        self.push_screen(PushUpstreamModal(branch, remotes), on_selected)

    @work(group="git_ops")
    async def action_toggle_stage(self) -> None:
        if not self._on_tab("tab-status"):
            return
        if not self.repo_available or self.status_error is not None:
            self.notify("Status is unavailable.", severity="error")
            return
        entry = self._current_status_entry()
        if entry is None:
            self.notify("Select a changed file in the Status tab first.", severity="warning")
            return
        if not entry.actionable:
            self.notify(f"Cannot stage non-UTF-8 path: {entry.display_path}", severity="error")
            return
        async with self._git_op_lock:
            ok, msg = await self.git.toggle_stage(
                entry.status, entry.path, orig_path=entry.orig_path
            )
            self._invalidate_checks_badge()
            self.notify(msg, severity="information" if ok else "error")
            self.refresh_all_data()

    def _initial_commit_draft(self) -> tuple[tuple[str, bool], bool]:
        if self._commit_draft != ("", False):
            return self._commit_draft, False
        issue_ref = extract_branch_issue_ref(self.current_branch)
        if issue_ref is not None:
            return (f"\n\nRefs #{issue_ref}", False), True
        return ("", False), False

    async def action_open_commit(self) -> None:
        if not self.repo_available or self.status_error is not None:
            self.notify(
                "Commit is unavailable while repository status is invalid.", severity="error"
            )
            return
        last = await self.git.get_last_commit_message()
        llm_cmd = resolve_llm_command()

        ai_drafter: Callable[[], Awaitable[tuple[bool, str]]] | None = None
        ai_tool_label: str | None = None
        if llm_cmd is not None:
            cmd = llm_cmd
            ai_tool_label = format_command(cmd)

            async def _draft() -> tuple[bool, str]:
                ok, diff, _ = await self.git.get_staged_diff()
                if not ok:
                    return False, f"Could not read staged diff: {diff}"
                return await draft_commit_message(diff, cmd, self.git.repo_path)

            ai_drafter = _draft

        draft, is_auto_prefill = self._initial_commit_draft()
        modal = CommitModal(
            last,
            ai_drafter=ai_drafter,
            ai_tool_label=ai_tool_label,
            draft=draft,
            nothing_staged=not await self.git.has_staged_changes(),
        )

        def on_commit_close(result: tuple[str, bool] | None) -> None:
            if result is None:
                if is_auto_prefill and modal.cancelled_message == draft[0]:
                    self._commit_draft = ("", False)
                else:
                    self._commit_draft = (modal.cancelled_message, False)
                return
            msg, amend = result
            # Kept until git accepts it, so a failing hook does not lose the message.
            self._commit_draft = result

            async def commit() -> tuple[bool, str]:
                ok, out = await self.git.commit(msg, amend=amend)
                if ok:
                    self._commit_draft = ("", False)
                    return ok, out
                return ok, f"{out}\nYour message is kept. Reopen the commit dialog to retry."

            self._git_op_worker(
                "Commit", commit, success_msg="Commit amended." if amend else "Commit created."
            )

        self.push_screen(modal, on_commit_close)

    @work(group="git_ops")
    async def _git_op_worker(
        self,
        label: str,
        op: Callable[[], Awaitable[tuple[bool, str]]],
        *,
        success_msg: str | None = None,
        on_success: Callable[[], object] | None = None,
    ) -> None:
        async with self._git_op_lock:
            ok, out = await op()
            self._invalidate_checks_badge()
            if ok:
                self.notify(success_msg or f"{label} complete.")
            else:
                self.notify(f"{label} failed: {out}", severity="error")
            self.refresh_all_data()
            if ok and on_success is not None and self.is_running:
                on_success()

    def _on_tab(self, tab_id: str) -> bool:
        return self.query_one("#tabs", TabbedContent).active == tab_id

    def action_cycle_file_mode(self) -> None:
        if not self._on_tab("tab-files"):
            return
        self.file_mode = FILE_MODES[(FILE_MODES.index(self.file_mode) + 1) % len(FILE_MODES)]
        self.notify(f"File view: {self.file_mode}")
        self._load_file_view()

    def _confirm_commit_op(
        self,
        verb: str,
        op: Callable[[str], Awaitable[tuple[bool, str]]],
    ) -> None:
        if not self._on_tab("tab-commits"):
            return
        target = self._current_commit_target()
        if not target:
            self.notify("Select a commit first.", severity="warning")
            return
        short = target[:7]

        def on_confirm(ok: bool | None) -> None:
            if ok:
                self._git_op_worker(f"{verb} {short}", lambda: op(target))

        self.push_screen(
            ConfirmModal(f"{verb} commit {short}?", "Applies on the current branch.", verb),
            on_confirm,
        )

    def action_cherry_pick(self) -> None:
        self._confirm_commit_op("Cherry-pick", self.git.cherry_pick)

    def action_revert_commit(self) -> None:
        self._confirm_commit_op("Revert", self.git.revert)

    def action_load_more(self) -> None:
        if self._on_tab("tab-commits") and self.repo_available:
            self._load_more_commits()

    @work(exclusive=True, group="commits_page")
    async def _load_more_commits(self) -> None:
        more = await self.git.get_commits(PAGE_SIZE, skip=len(self.commits_cache))
        if not more:
            self.notify("No more commits.")
            return
        self.commits_cache.extend(more)
        self._render_commits()
        self.notify(f"Loaded {len(more)} more commits.")

    def action_reset_commit(self) -> None:
        if not self._on_tab("tab-commits"):
            return
        target = self._current_commit_target()
        if not target:
            self.notify("Select a commit first.", severity="warning")
            return
        short = target[:7]

        def on_mode(mode: str | None) -> None:
            if mode:
                self._git_op_worker(
                    f"Reset --{mode} to {short}", lambda: self.git.reset(mode, target)
                )

        self.push_screen(ResetModal(short), on_mode)

    def _confirm_branch_op(self, verb: str) -> None:
        if not self._on_tab("tab-branches"):
            return
        target = self._current_branch_target()
        if not target:
            self.notify("Select a branch first.", severity="warning")
            return
        expected_head = self.current_branch
        expected_oid = self.current_head_oid
        if not expected_oid:
            self.notify("Cannot verify HEAD. Refresh before continuing.", severity="warning")
            return
        if target == expected_head:
            self.notify(f"Cannot {verb.lower()} a branch into itself.", severity="error")
            return

        if verb == "Rebase":
            title = f"Rebase '{expected_head}' onto '{target}'?"
            detail = (
                f"Replay current branch '{expected_head}' onto '{target}'? "
                f"This rewrites '{expected_head}'."
            )

            def op() -> Awaitable[tuple[bool, str]]:
                return self.git.rebase(
                    target, expected_head=expected_head, expected_oid=expected_oid
                )
        else:
            title = f"Merge '{target}' into '{expected_head}'?"
            detail = f"Merge '{target}' into current branch '{expected_head}'."

            def op() -> Awaitable[tuple[bool, str]]:
                return self.git.merge(
                    target, expected_head=expected_head, expected_oid=expected_oid
                )

        def on_confirm(ok: bool | None) -> None:
            if ok:
                self._git_op_worker(f"{verb} {target}", op)

        self.push_screen(ConfirmModal(title, detail, verb), on_confirm)

    def action_merge_branch(self) -> None:
        self._confirm_branch_op("Merge")

    def action_rebase_branch(self) -> None:
        if self._on_tab("tab-issues"):
            self._create_branch_from_issue()
            return
        self._confirm_branch_op("Rebase")

    def _create_branch_from_issue(self) -> None:
        if not self.repo_available:
            return
        issue = self._current_selected_issue()
        if issue is None:
            self.notify("Select an issue first.", severity="warning")
            return
        suggested = slugify_issue_branch(int(issue["id"]), str(issue["title"]))

        def on_modal_close(branch_name: str | None) -> None:
            if branch_name:
                self._git_op_worker(
                    f"Create branch {branch_name}",
                    lambda: self.git.create_branch(branch_name),
                    success_msg=f"Created and switched to '{branch_name}'.",
                )

        self.push_screen(NewBranchModal(initial_name=suggested), on_modal_close)

    def action_new_tag(self) -> None:
        if not self.repo_available:
            return

        def on_close(result: dict[str, str] | None) -> None:
            if result:
                name, message = result["name"], result["message"]
                prompt = (lambda: self._prompt_tag_build(name)) if is_version_tag(name) else None
                self._git_op_worker(
                    f"Tag {name}",
                    lambda: self.git.create_tag(name, message),
                    on_success=prompt,
                )

        self.push_screen(NewTagModal(), on_close)

    def _prompt_tag_build(self, tag_name: str) -> None:
        def on_confirm(ok: bool | None) -> None:
            if ok:
                self.run_worker(self.action_open_build_dist())

        self.push_screen(
            ConfirmModal(
                f"Build dist artifacts for '{tag_name}'?",
                "Open the Dist Artifact Builder for this version tag?",
                "Build",
            ),
            on_confirm,
        )

    def _delete_tag(self) -> None:
        name = self.selected_tag
        if not name:
            self.notify("Select a tag first.", severity="warning")
            return

        def on_confirm(ok: bool | None) -> None:
            if ok:
                self._git_op_worker(f"Delete tag {name}", lambda: self.git.delete_tag(name))

        self.push_screen(ConfirmModal(f"Delete tag '{name}'?", "", "Delete"), on_confirm)

    @work(exclusive=True, group="git_ops")
    async def _push_tag(self) -> None:
        name = self.selected_tag
        if not name:
            self.notify("Select a tag first.", severity="warning")
            return
        remotes = await self.git.get_remotes()
        if not remotes:
            self.notify("No git remotes configured.", severity="error")
            return
        if len(remotes) == 1:
            remote = remotes[0]
            self._git_op_worker(f"Push tag {name}", lambda: self.git.push_tag(name, remote=remote))
            return

        def on_selected(remote: str | None) -> None:
            if remote:
                self._git_op_worker(
                    f"Push tag {name}", lambda: self.git.push_tag(name, remote=remote)
                )
            else:
                self.notify("Tag push cancelled.")

        self.push_screen(
            PushUpstreamModal(
                name,
                remotes,
                heading=f"Push tag '{name}'",
                prompt=f"Select a remote to push tag '{name}' (git push <remote> {name}):",
                confirm_label="Push Tag",
            ),
            on_selected,
        )

    @on(Button.Pressed, "#btn-load-more")
    def btn_load_more(self) -> None:
        self.action_load_more()

    @on(Button.Pressed, "#btn-cherry-pick")
    def btn_cherry_pick(self) -> None:
        self.action_cherry_pick()

    @on(Button.Pressed, "#btn-revert")
    def btn_revert(self) -> None:
        self.action_revert_commit()

    @on(Button.Pressed, "#btn-reset")
    def btn_reset(self) -> None:
        self.action_reset_commit()

    @on(Button.Pressed, "#btn-merge")
    def btn_merge(self) -> None:
        self.action_merge_branch()

    @on(Button.Pressed, "#btn-rebase")
    def btn_rebase(self) -> None:
        self.action_rebase_branch()

    @on(Button.Pressed, "#btn-new-tag")
    def btn_new_tag(self) -> None:
        self.action_new_tag()

    @on(Button.Pressed, "#btn-delete-tag")
    def btn_delete_tag(self) -> None:
        self._delete_tag()

    @on(Button.Pressed, "#btn-push-tag")
    def btn_push_tag(self) -> None:
        self._push_tag()

    @on(Button.Pressed, "#btn-release-tag")
    def btn_release_tag(self) -> None:
        self.action_open_release_handoff()

    def action_stage_all(self) -> None:
        if self._on_tab("tab-status") and self.repo_available and self.status_error is None:
            self._git_op_worker("Stage all", self.git.stage_all)

    def action_unstage_all(self) -> None:
        if self._on_tab("tab-status") and self.repo_available and self.status_error is None:
            self._git_op_worker("Unstage all", self.git.unstage_all)

    def action_git_fetch(self) -> None:
        if self._on_tab("tab-branches") and self.repo_available:
            self.notify("Running git fetch...")
            self._git_op_worker("Fetch", self.git.fetch)

    def action_discard_file(self) -> None:
        if self._on_tab("tab-issues"):
            self.action_delete_issue()
            return
        if not self._on_tab("tab-status"):
            return
        if not self.repo_available or self.status_error is not None:
            self.notify("Status is unavailable.", severity="error")
            return
        entry = self._current_status_entry()
        if entry is None:
            self.notify("Select a changed file in the Status tab first.", severity="warning")
            return
        if not entry.actionable:
            self.notify(f"Cannot discard non-UTF-8 path: {entry.display_path}", severity="error")
            return
        if entry.is_dir or (Path(self.git.repo_path) / entry.path).is_dir():
            self.notify(f"Refusing to discard directory '{entry.path}'.", severity="error")
            return
        detail = (
            "The untracked file will be deleted."
            if entry.status == "??"
            else "Unstaged changes will be lost."
        )

        def on_confirm(ok: bool | None) -> None:
            if ok:
                self._git_op_worker(
                    f"Discard {entry.path}",
                    lambda: self.git.discard(entry.status, entry.path),
                )

        self.push_screen(
            ConfirmModal(f"Discard changes to '{entry.path}'?", detail, "Discard"), on_confirm
        )

    def action_stash_push(self) -> None:
        if not self.repo_available:
            return

        def on_close(message: str | None) -> None:
            if message is not None:
                self._git_op_worker("Stash", lambda: self.git.stash_push(message))

        self.push_screen(NewStashModal(), on_close)

    def _stash_action(self, label: str, op: Callable[[str], Awaitable[tuple[bool, str]]]) -> None:
        ref = self.selected_stash
        if not ref:
            self.notify("Select a stash first.", severity="warning")
            return
        self._git_op_worker(f"{label} {ref}", lambda: op(ref))

    def _stash_drop(self) -> None:
        ref = self.selected_stash
        if not ref:
            self.notify("Select a stash first.", severity="warning")
            return

        def on_confirm(ok: bool | None) -> None:
            if ok:
                self._stash_action("Drop", self.git.stash_drop)

        self.push_screen(ConfirmModal(f"Drop {ref}?", "This cannot be undone.", "Drop"), on_confirm)

    # -----------------------------------------------------------------
    # Issue Tracking (Async Serialized Store + In-Memory Filter)
    # -----------------------------------------------------------------

    @work(group="issue_ops")
    async def _run_issue_mutation(
        self,
        op: Callable[[], tuple[list[dict], str]],
        *,
        refresh: bool = False,
    ) -> None:
        async with self._issue_op_lock:
            try:
                snapshot, message = await asyncio.to_thread(op)
            except IssueStoreError as exc:
                self.notify(f"Local issue operation failed: {exc}", severity="error")
                return
            self.local_issues_cache = snapshot
            self.issues_load_error = None
            self._render_issues()
            self.notify(message)
            if refresh:
                self.refresh_all_data()

    def _op_add_issue(self, title: str, body: str, label: str) -> tuple[list[dict], str]:
        self.issue_store.add_issue(title, body, label)
        return self.issue_store.load(), f"Created issue: {title}"

    def _op_toggle_issue(self, issue_id: int) -> tuple[list[dict], str]:
        self.issue_store.toggle_status(issue_id)
        return self.issue_store.load(), f"Toggled status for local issue #{issue_id}."

    def _op_update_issue(
        self, issue_id: int, title: str, body: str, label: str
    ) -> tuple[list[dict], str]:
        self.issue_store.update_issue(issue_id, title, body, label)
        return self.issue_store.load(), f"Updated local issue #{issue_id}."

    def _op_delete_issue(self, issue_id: int) -> tuple[list[dict], str]:
        self.issue_store.delete_issue(issue_id)
        return self.issue_store.load(), f"Deleted local issue #{issue_id}."

    def _require_writable_issues(self) -> bool:
        if not self.issues_enabled:
            self.notify("Enable the Issue Tracker first (press 'i').", severity="warning")
            return False
        if not self.issue_store.is_available:
            self.notify(
                "Local issues are disabled outside a Git working tree.",
                severity="error",
            )
            return False
        if self.issues_load_error is not None:
            self.notify(
                f"Local issue store is unreadable ({self.issues_load_error}); writes disabled.",
                severity="error",
            )
            return False
        return True

    def action_toggle_issues(self) -> None:
        self.issues_enabled = not self.issues_enabled
        self._apply_issue_tab_visibility()
        self.refresh_all_data()
        self.notify(f"Issue tracker {'enabled' if self.issues_enabled else 'hidden'}.")

    def action_new_issue(self) -> None:
        if not self._require_writable_issues():
            return

        def on_modal_close(result: dict[str, str] | None) -> None:
            if result:
                self._run_issue_mutation(
                    lambda: self._op_add_issue(result["title"], result["body"], result["label"])
                )

        self.push_screen(NewIssueModal(), on_modal_close)

    def action_toggle_issue_state(self) -> None:
        if not self._require_writable_issues():
            return
        issue_id = self._current_local_issue_id()
        if issue_id is None:
            self.notify("Select a local issue first.", severity="warning")
            return
        self._run_issue_mutation(lambda: self._op_toggle_issue(issue_id))

    @on(Input.Submitted, "#repo-search-input")
    @work(exclusive=True, group="search")
    async def on_repo_search_submitted(self, event: Input.Submitted) -> None:
        query = event.value.strip()
        tbl = self.query_one("#repo-search-table", DataTable)
        tbl.clear()
        self.selected_search_hit = None
        res = await self.git.search_repo_result(query)
        self.search_hits = res.hits
        for idx, (path, line_num, text) in enumerate(self.search_hits):
            tbl.add_row(path, str(line_num), text, key=str(idx))
        if self.search_hits:
            tbl.focus()
            if res.truncated:
                self.notify(
                    f"Showing first {len(self.search_hits)} matches (truncated).",
                    severity="warning",
                )
        elif query:
            self.notify(f"No matches for '{query}'.")

    @on(DataTable.RowHighlighted, "#repo-search-table")
    @work(exclusive=True, group="detail")
    async def on_repo_search_highlighted(self, event: DataTable.RowHighlighted) -> None:
        if not event.row_key or event.row_key.value is None:
            self.selected_search_hit = None
            return
        rel_path, line_num, _ = self.search_hits[int(event.row_key.value)]
        self.selected_search_hit = (rel_path, line_num)
        full_path = Path(self.git.repo_path) / rel_path
        try:
            preview = await asyncio.to_thread(read_file_preview, full_path)
            if preview.is_binary:
                self._show_detail(preview.text)
                return
            lexer = Syntax.guess_lexer(str(full_path), code=preview.text)
            self._show_detail(preview.text, lexer=lexer, highlight_lines={line_num})
        except Exception as exc:
            self._show_detail(f"Could not read {rel_path}:\n{exc}")

    def action_edit_issue(self) -> None:
        if any(self._on_tab(t) for t in ("tab-files", "tab-status", "tab-search")):
            self._open_in_editor()
            return
        if self.issues_enabled and self._on_tab("tab-issues"):
            self._edit_selected_issue()

    def _edit_selected_issue(self) -> None:
        if not self._require_writable_issues():
            return
        issue_id = self._current_local_issue_id()
        if issue_id is None:
            self.notify("Select a local issue first.", severity="warning")
            return
        target = next(
            (i for i in self.issues_cache if i["source"] == "local" and i["id"] == issue_id),
            None,
        )
        if target is None:
            return

        def on_modal_close(result: dict[str, str] | None) -> None:
            if result:
                self._run_issue_mutation(
                    lambda: self._op_update_issue(
                        issue_id, result["title"], result["body"], result["label"]
                    )
                )

        self.push_screen(NewIssueModal(target), on_modal_close)

    def action_delete_issue(self) -> None:
        if not self.issues_enabled or not self._on_tab("tab-issues"):
            return
        if not self._require_writable_issues():
            return
        issue_id = self._current_local_issue_id()
        if issue_id is None:
            self.notify("Select a local issue first.", severity="warning")
            return

        def on_confirm(ok: bool | None) -> None:
            if ok:
                self._run_issue_mutation(lambda: self._op_delete_issue(issue_id))

        self.push_screen(
            ConfirmModal(f"Delete local issue #{issue_id}?", "This cannot be undone.", "Delete"),
            on_confirm,
        )

    def action_open_gh_issue(self) -> None:
        if self._on_tab("tab-prs"):
            self._open_selected_pr()
            return
        if not self.issues_enabled or not self._on_tab("tab-issues"):
            return
        gh_id = self._current_gh_issue_id()
        if gh_id is None:
            self.notify("Select a GitHub issue first.", severity="warning")
            return
        self._open_gh_issue_worker(gh_id)

    def _open_selected_pr(self) -> None:
        pr_num = self._current_pr_number()
        if pr_num is None:
            self.notify("Select a pull request first.", severity="warning")
            return
        self._open_gh_pr_worker(pr_num)

    async def _run_gh(self, *args: str) -> str | None:
        """Run the GitHub CLI and return its output, or notify and return None on failure."""
        try:
            proc = await asyncio.create_subprocess_exec(
                "gh",
                *args,
                cwd=self.git.repo_path,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
            )
        except FileNotFoundError:
            self.notify(
                "GitHub CLI (gh) not found. Install it from https://cli.github.com.",
                severity="error",
            )
            return None
        except OSError as exc:
            self.notify(f"Could not start gh: {exc}", severity="error")
            return None
        stdout, stderr = await proc.communicate()
        if proc.returncode != 0:
            message = stderr.decode(errors="replace").strip()
            self.notify(f"gh CLI failed: {message}", severity="error")
            return None
        return stdout.decode(errors="replace")

    @work(exclusive=True)
    async def _open_gh_issue_worker(self, issue_id: int) -> None:
        if await self._run_gh("issue", "view", str(issue_id), "--web") is not None:
            self.notify(f"Opened GitHub issue #{issue_id} in browser.")

    @work(exclusive=True)
    async def _open_gh_pr_worker(self, pr_num: int) -> None:
        if await self._run_gh("pr", "view", str(pr_num), "--web") is not None:
            self.notify(f"Opened PR #{pr_num} in browser.")

    @on(Button.Pressed, "#btn-stage")
    def btn_stage(self) -> None:
        self.action_toggle_stage()

    @on(Button.Pressed, "#btn-stage-all")
    def btn_stage_all(self) -> None:
        self.action_stage_all()

    @on(Button.Pressed, "#btn-unstage-all")
    def btn_unstage_all(self) -> None:
        self.action_unstage_all()

    @on(Button.Pressed, "#btn-discard")
    def btn_discard(self) -> None:
        self.action_discard_file()

    @on(Button.Pressed, "#btn-fetch")
    def btn_fetch(self) -> None:
        self.action_git_fetch()

    @on(Button.Pressed, "#btn-stash-push")
    def btn_stash_push(self) -> None:
        self.action_stash_push()

    @on(Button.Pressed, "#btn-stash-pop")
    def btn_stash_pop(self) -> None:
        self._stash_action("Pop", self.git.stash_pop)

    @on(Button.Pressed, "#btn-stash-apply")
    def btn_stash_apply(self) -> None:
        self._stash_action("Apply", self.git.stash_apply)

    @on(Button.Pressed, "#btn-stash-drop")
    def btn_stash_drop(self) -> None:
        self._stash_drop()

    @on(Button.Pressed, "#btn-commit")
    async def btn_commit(self) -> None:
        await self.action_open_commit()

    @on(Button.Pressed, "#btn-new-branch")
    def btn_new_branch(self) -> None:
        self.action_new_branch()

    @on(Button.Pressed, "#btn-delete-branch")
    def btn_delete_branch(self) -> None:
        self.action_delete_branch()

    @on(Button.Pressed, "#btn-switch-branch")
    def btn_switch_branch(self) -> None:
        target = self._current_branch_target()
        if not target:
            self.notify("Select a branch first.", severity="warning")
            return
        self._switch_branch_worker(target)

    @on(Button.Pressed, "#btn-pull")
    def btn_pull(self) -> None:
        self.action_git_pull()

    @on(Button.Pressed, "#btn-push")
    def btn_push(self) -> None:
        self.action_git_push()

    @on(Button.Pressed, "#btn-new-issue")
    def btn_new_issue(self) -> None:
        self.action_new_issue()

    @on(Button.Pressed, "#btn-edit-issue")
    def btn_edit_issue(self) -> None:
        self.action_edit_issue()

    @on(Button.Pressed, "#btn-delete-issue")
    def btn_delete_issue(self) -> None:
        self.action_delete_issue()

    @on(Button.Pressed, "#btn-toggle-issue")
    def btn_toggle_issue(self) -> None:
        self.action_toggle_issue_state()

    def _resolve_status_editor_target(self) -> tuple[Path, int | None] | None:
        entry = self._current_status_entry()
        if entry is None or not entry.actionable or entry.is_dir:
            return None
        return Path(self.git.repo_path) / entry.path, None

    def _resolve_editor_target(self) -> tuple[Path, int | None] | None:
        if self._on_tab("tab-files") and self.selected_file is not None:
            return self.selected_file, None
        if self._on_tab("tab-status"):
            return self._resolve_status_editor_target()
        if self._on_tab("tab-search") and self.selected_search_hit:
            rel_path, line_num = self.selected_search_hit
            return Path(self.git.repo_path) / rel_path, line_num
        return None

    @work(exclusive=True, group="editor")
    async def _open_in_editor(self) -> None:
        target = self._resolve_editor_target()
        if target is None or not await asyncio.to_thread(target[0].is_file):
            self.notify("Select a file first.", severity="warning")
            return
        editor = os.environ.get("VISUAL") or os.environ.get("EDITOR") or "vi"
        try:
            parts = split_command_line(editor)
        except ValueError as exc:
            self.notify(f"Invalid editor command '{editor}': {exc}", severity="error")
            return
        if not parts or check_runner_available(parts) is not None:
            self.notify(f"Editor '{editor}' not found.", severity="warning")
            return
        filepath, line_num = target
        cmd = list(parts)
        if line_num is not None and Path(parts[0]).stem.lower() in {"vi", "vim", "nvim", "nano"}:
            cmd.append(f"+{line_num}")
        cmd.append(str(filepath))
        self._run_interactive_editor(cmd)
        self.refresh_all_data()

    def _run_interactive_editor(self, cmd: list[str]) -> None:
        with self.suspend():
            subprocess.run(cmd, check=False)  # noqa: S603

    @on(Button.Pressed, "#btn-scan-todos")
    @work(exclusive=True)
    async def btn_scan_todos(self) -> None:
        if not self._require_writable_issues():
            return
        todos = await self.git.scan_todos()
        if not todos:
            self.notify("No TODO/FIXME/HACK comments found.")
            return

        def on_todo_selected(hit: tuple[str, int, str] | None) -> None:
            if not hit:
                return
            rel_path, line_num, text = hit
            prefill = {
                "title": text[:80],
                "label": "task",
                "body": f"Found at {rel_path}:{line_num}\n\n{text}",
            }

            def on_issue_close(result: dict[str, str] | None) -> None:
                if result:
                    self._run_issue_mutation(
                        lambda: self._op_add_issue(result["title"], result["body"], result["label"])
                    )

            self.push_screen(NewIssueModal(prefill), on_issue_close)

        self.push_screen(TodoScannerModal(todos), on_todo_selected)

    # -----------------------------------------------------------------
    # Tasks, Pre-commit Checks & Trust Decisions
    # -----------------------------------------------------------------

    def _request_trusted_execution(self, cmd: list[str], on_approved: Callable[[], object]) -> None:
        missing = check_runner_available(cmd)
        if missing is not None:
            self.notify(missing, severity="error")
            return
        if self.git.repo_path in self.trusted_exec_roots:
            on_approved()
            return

        def on_confirm(ok: bool | None) -> None:
            if ok:
                self.trusted_exec_roots.add(self.git.repo_path)
                on_approved()
            else:
                self.notify("Execution cancelled.")

        detail = (
            "This runs repository code with your user permissions.\n"
            f"Working directory: {self.git.repo_path}\n"
            f"Command: {format_command(cmd)}"
        )
        self.push_screen(
            ConfirmModal("Trust and run repository command?", detail, "Trust & Run"),
            on_confirm,
        )

    @on(DataTable.RowHighlighted, "#tasks-table")
    def on_task_highlighted(self, event: DataTable.RowHighlighted) -> None:
        self.selected_task_idx = (
            int(event.row_key.value) if event.row_key and event.row_key.value is not None else None
        )

    @on(DataTable.RowSelected, "#tasks-table")
    def on_task_selected(self, event: DataTable.RowSelected) -> None:
        if event.row_key and event.row_key.value is not None:
            cmd = self.tasks_cache[int(event.row_key.value)]["cmd"]
            if isinstance(cmd, list):
                resolved = [str(c) for c in cmd]
                self._request_trusted_execution(resolved, lambda: self._run_task_worker(resolved))

    @on(Button.Pressed, "#btn-run-task")
    def btn_run_task(self) -> None:
        if self.selected_task_idx is None:
            self.notify("Select a task first.", severity="warning")
            return
        cmd = self.tasks_cache[self.selected_task_idx]["cmd"]
        if isinstance(cmd, list):
            resolved = [str(c) for c in cmd]
            self._request_trusted_execution(resolved, lambda: self._run_task_worker(resolved))

    @on(Button.Pressed, "#btn-cancel-task")
    @work(group="task_cancel")
    async def btn_cancel_task(self) -> None:
        if not self.process_coordinator.is_running:
            self.notify("No running task.", severity="warning")
            return
        if await self.process_coordinator.cancel():
            self.notify("Task cancelled.", severity="warning")

    @work(exclusive=True, group="task_run")
    async def _run_task_worker(self, cmd: list[str]) -> None:
        log = self.query_one("#detail-view", RichLog)
        log.clear()
        self._invalidate_checks_badge()
        log.write(Text(f"$ {format_command(cmd)}\n"))
        result = await self.process_coordinator.run(
            cmd,
            self.git.repo_path,
            on_line=lambda line: log.write(Text(line)),
        )
        if result.error:
            log.write(Text(f"Failed to start task: {result.error}"))
            self.notify(f"Task failed: {result.error}", severity="error")
            return
        if result.cancelled:
            log.write(Text("\n[CANCELLED]"))
            return
        status = "PASS" if result.returncode == 0 else f"FAIL (exit {result.returncode})"
        log.write(Text(f"\n[{status}]"))
        self.notify(f"Task {status}", severity="information" if result.returncode == 0 else "error")

    @on(Button.Pressed, "#btn-run-checks")
    def btn_run_checks(self) -> None:
        if not self.repo_available:
            return
        cmd = detect_check_command(self.git.repo_path)
        if not cmd:
            self.notify("No check runner (pre-commit, ruff, pytest) detected.", severity="warning")
            return
        self._request_trusted_execution(cmd, lambda: self._run_checks_worker(cmd))

    @work(exclusive=True, group="task_run")
    async def _run_checks_worker(self, cmd: list[str]) -> None:
        badge = self.query_one("#checks-badge", Static)
        generation = self._checks_generation
        badge.update(" Checks: ... ")
        log = self.query_one("#detail-view", RichLog)
        log.clear()
        log.write(Text(f"$ {format_command(cmd)}\n"))
        result = await self.process_coordinator.run(cmd, self.git.repo_path)
        if result.error:
            badge.update("")
            self._show_detail(f"$ {format_command(cmd)}\n\nFailed: {result.error}")
            self.notify(f"Checks failed: {result.error}", severity="error")
            return
        if result.output:
            self._show_detail(f"$ {format_command(cmd)}\n\n{result.output}")
        if result.cancelled:
            badge.update("")
            return
        if generation != self._checks_generation:
            self.notify("Repository refreshed during checks. Run checks again.", severity="warning")
            return
        passed = result.returncode == 0
        badge.update(" Checks: PASS " if passed else " Checks: FAIL ")
        self.notify(
            "Checks passed." if passed else "Checks failed.",
            severity="information" if passed else "error",
        )

    @on(Button.Pressed, "#btn-open-issue")
    def btn_open_issue(self) -> None:
        self.action_open_gh_issue()

    @on(Button.Pressed, "#btn-issue-branch")
    def btn_issue_branch(self) -> None:
        self._create_branch_from_issue()

    @on(Button.Pressed, "#btn-open-pr")
    def btn_open_pr(self) -> None:
        self._open_selected_pr()

    @on(Button.Pressed, "#btn-refresh-prs")
    @work(exclusive=True)
    async def btn_refresh_prs(self) -> None:
        self.notify("Fetching pull requests via `gh` CLI...")
        out = await self._run_gh(
            "pr",
            "list",
            "--limit",
            "20",
            "--json",
            "number,title,state,headRefName,statusCheckRollup,url",
        )
        if out is None:
            return
        try:
            self.prs_cache = parse_gh_prs(out)
            self._render_prs()
            self.notify(f"Loaded {len(self.prs_cache)} pull request(s).")
        except Exception as exc:
            self.notify(f"PR parse error: {exc}", severity="error")

    @on(Button.Pressed, "#btn-save-notes")
    def btn_save_notes(self) -> None:
        self.action_save_notes()

    def action_save_notes(self) -> None:
        if not self.repo_available or self._notes_path is None:
            self.notify("Notes are unavailable outside a Git working tree.", severity="error")
            return
        content = self.query_one("#notes-editor", TextArea).text
        self._save_notes_worker(self._notes_path, content)

    @work(exclusive=True, group="notes")
    async def _save_notes_worker(self, path: Path, content: str) -> None:
        try:
            await asyncio.to_thread(save_repo_notes, path, content)
            self.notify("Saved repository notes.")
        except Exception as exc:
            self.notify(f"Failed to save notes: {exc}", severity="error")

    def _copy_value_for_status(self) -> str | None:
        entry = self._current_status_entry()
        return entry.path if entry else None

    def _copy_value_for_issue(self) -> str | None:
        issue = self._current_selected_issue()
        return f"#{issue['id']}" if issue is not None else None

    def _active_copy_value(self) -> str | None:
        active = self.query_one("#tabs", TabbedContent).active
        resolvers: dict[str, Callable[[], str | None]] = {
            "tab-commits": self._current_commit_target,
            "tab-status": self._copy_value_for_status,
            "tab-branches": self._current_branch_target,
            "tab-tags": lambda: self.selected_tag,
            "tab-stashes": lambda: self.selected_stash,
            "tab-files": lambda: str(self.selected_file) if self.selected_file else None,
            "tab-search": lambda: (
                f"{self.selected_search_hit[0]}:{self.selected_search_hit[1]}"
                if self.selected_search_hit
                else None
            ),
            "tab-prs": lambda: (
                f"#{pr_num}" if (pr_num := self._current_pr_number()) is not None else None
            ),
            "tab-issues": self._copy_value_for_issue,
        }
        resolver = resolvers.get(active)
        return resolver() if resolver is not None else None

    def action_copy_active_item(self) -> None:
        value = self._active_copy_value()
        if not value:
            self.notify("Nothing selected to copy.", severity="warning")
            return
        self._copy_value_worker(value)

    @work(exclusive=True, group="clipboard")
    async def _copy_value_worker(self, value: str) -> None:
        ok, msg = await copy_text_to_clipboard(value, fallback=self.copy_to_clipboard)
        self.notify(msg, severity="information" if ok else "error")

    @work(exclusive=True, group="repo_switch")
    async def action_switch_repo(self) -> None:
        repos, current = await asyncio.to_thread(
            lambda: (
                load_recent_repos(self.recent_repos_path),
                str(Path(self.git.repo_path).resolve()),
            )
        )
        if not self.is_running:
            return
        if current not in repos:
            repos = [current, *repos]

        def on_selected(target: str | None) -> None:
            if target:
                self._switch_to_repo_worker(target)

        self.push_screen(RepoSwitcherModal(repos, current_repo=current), on_selected)

    @work(exclusive=True, group="repo_switch")
    async def _switch_to_repo_worker(self, repo_path: str) -> None:
        resolved_path = await asyncio.to_thread(self._resolve_repo_dir, repo_path)
        if not self.is_running:
            return
        if resolved_path is None:
            self.notify(f"Directory not found: {repo_path}", severity="error")
            return
        await self.process_coordinator.cancel()
        await self.build_coordinator.cancel()
        resolved = str(resolved_path)
        self.git = AsyncGitHelper(resolved)
        self.issue_store = LocalIssueStore(resolved)
        self._reset_repo_ui_state()
        self._sync_files_tree_root(resolved_path)
        self.refresh_all_data()
        self.notify(f"Switched repository to {resolved_path.name}.")

    @staticmethod
    def _resolve_repo_dir(repo_path: str) -> Path | None:
        target = Path(repo_path).expanduser()
        return target.resolve() if target.is_dir() else None

    def _reset_repo_ui_state(self) -> None:
        self.commits_cache = []
        self.gh_issues = []
        self.prs_cache = []
        self.selected_pr_number = None
        self.selected_file = None
        self.search_hits = []
        self.selected_search_hit = None
        self._commit_draft = ("", False)
        self._notes_loaded_path = None
        self._last_status_snapshot = None
        self._last_build_output_dir = "dist"
        self._prompted_legacy_paths.clear()
        self.query_one("#repo-search-input", Input).value = ""
        self.query_one("#repo-search-table", DataTable).clear()
        self.query_one("#detail-view", RichLog).clear()

    @work(exclusive=True, group="watch")
    async def _poll_status_if_changed(self) -> None:
        if not self.is_running or not self.repo_available or self._git_op_lock.locked():
            return
        ok, snapshot = await self.git.get_status_snapshot()
        if not ok or self._last_status_snapshot is None:
            return
        if snapshot != self._last_status_snapshot:
            self._last_status_snapshot = snapshot
            self.refresh_all_data()

    # -----------------------------------------------------------------
    # Dist Artifact Builder (Plan 003 Phase 1)
    # -----------------------------------------------------------------

    async def action_open_build_dist(self) -> None:
        if not self.repo_available:
            self.notify("Build is unavailable outside a Git working tree.", severity="error")
            return
        ctx = self.git.context
        git_dir = ctx.git_dir if ctx is not None else None
        targets, status_res = await asyncio.gather(
            asyncio.to_thread(detect_dist_targets, self.git.repo_path, git_dir),
            self.git.get_status_result(),
        )
        is_dirty = (not status_res.ok) or bool(status_res.entries)
        twine_available = shutil.which("twine") is not None or shutil.which("uvx") is not None

        def on_close(result: dict[str, object] | None) -> None:
            if not result:
                return
            raw_cmd = result.get("command")
            if not isinstance(raw_cmd, list) or not raw_cmd:
                return
            cmd = [str(part) for part in raw_cmd]
            output_dir = str(result.get("output_dir", ""))
            clean = bool(result.get("clean", False))
            check_artifacts = bool(result.get("check_artifacts", False))
            self._run_build_worker(cmd, output_dir, clean, check_artifacts=check_artifacts)

        self.push_screen(
            BuildDistModal(targets, is_dirty=is_dirty, twine_available=twine_available),
            on_close,
        )

    @work(group="build_cancel")
    async def action_cancel_build(self) -> None:
        if not self.build_coordinator.is_running:
            self.notify("No running build.", severity="warning")
            return
        if await self.build_coordinator.cancel():
            self.notify("Build cancelled.", severity="warning")

    @work(exclusive=True, group="build")
    async def _run_build_worker(
        self,
        cmd: list[str],
        output_dir: str,
        clean: bool,
        *,
        check_artifacts: bool = False,
    ) -> None:
        missing = check_runner_available(cmd)
        if missing is not None:
            self.notify(missing, severity="error")
            return
        log = self.query_one("#detail-view", RichLog)
        log.clear()
        if clean and output_dir and not await self._clean_build_dir(log, output_dir):
            return
        if output_dir:
            self._last_build_output_dir = output_dir
        log.write(Text(f"$ {format_command(cmd)}\n"))
        result = await self.build_coordinator.run(
            cmd,
            self.git.repo_path,
            on_line=lambda line: log.write(Text(line)),
        )
        if result.error:
            log.write(Text(f"Failed to start build: {result.error}"))
            self.notify(f"Build failed: {result.error}", severity="error")
            return
        if result.cancelled:
            log.write(Text("\n[Build cancelled]"))
            return
        if result.returncode != 0:
            log.write(Text(f"\n[Build failed (exit {result.returncode})]"))
            self.notify(f"Build failed (exit {result.returncode}).", severity="error")
            return
        log.write(Text("\n[Build succeeded]"))
        self.notify("Build succeeded.")
        await self._post_build_verify(log, output_dir, check_artifacts)

    async def _clean_build_dir(self, log: RichLog, output_dir: str) -> bool:
        try:
            await asyncio.to_thread(clean_output_dir, self.git.repo_path, output_dir)
            log.write(Text(f"Cleaned output directory: {output_dir}\n"))
            return True
        except (OSError, ValueError) as exc:
            log.write(Text(f"Failed to clean {output_dir}: {exc}\n"))
            self.notify(f"Clean failed: {exc}", severity="error")
            return False

    async def _post_build_verify(
        self, log: RichLog, output_dir: str, check_artifacts: bool
    ) -> None:
        if not output_dir or not self.is_running:
            return
        artifacts = await asyncio.to_thread(
            collect_artifact_manifest, self.git.repo_path, output_dir
        )
        if not self.is_running:
            return
        log.write(Text(f"\n{format_artifact_manifest(artifacts)}"))
        if not check_artifacts:
            return
        twine_cmd = detect_twine_check_command(artifacts)
        if twine_cmd is None:
            self.notify("No Python artifacts or twine/uvx found to check.", severity="warning")
            return
        log.write(Text(f"\n$ {format_command(twine_cmd)}\n"))
        check_res = await self.build_coordinator.run(
            twine_cmd,
            self.git.repo_path,
            on_line=lambda line: log.write(Text(line)),
        )
        if check_res.error:
            log.write(Text(f"\n[Artifact check failed: {check_res.error}]"))
            self.notify(f"Artifact check failed: {check_res.error}", severity="error")
        elif check_res.returncode == 0:
            log.write(Text("\n[Artifact check PASSED]"))
            self.notify("Artifact check passed.")
        else:
            log.write(Text(f"\n[Artifact check FAILED (exit {check_res.returncode})]"))
            self.notify("Artifact check failed.", severity="error")

    def action_open_release_handoff(self) -> None:
        if not self.repo_available:
            self.notify(
                "Release handoff is unavailable outside a Git working tree.", severity="error"
            )
            return
        default_tag = self.selected_tag or next(
            (t["name"] for t in self.tags_cache if is_version_tag(t["name"])),
            "",
        )

        def on_close(result: dict[str, str] | None) -> None:
            if not result:
                return
            self._confirm_release_handoff(result["mode"], result["tag"], result["output_dir"])

        self.push_screen(
            ReleaseHandoffModal(
                default_tag=default_tag,
                output_dir=self._last_build_output_dir,
                gh_available=shutil.which("gh") is not None,
                uv_available=shutil.which("uv") is not None,
            ),
            on_close,
        )

    def _confirm_release_handoff(self, mode: str, tag: str, output_dir: str) -> None:
        if mode == "pypi_dry":
            self._run_release_worker(mode, tag, output_dir)
            return
        if mode == "gh_upload":
            title = f"Upload artifacts to GitHub Release '{tag}'?"
            detail = f"Runs `gh release upload {tag}` with files from '{output_dir}'."
            label = "Upload"
        else:
            title = "Publish artifacts to PyPI?"
            detail = (
                f"Runs `uv publish` with distributions from '{output_dir}'. This cannot be undone."
            )
            label = "Publish"

        def on_confirm(ok: bool | None) -> None:
            if ok:
                self._run_release_worker(mode, tag, output_dir)

        self.push_screen(ConfirmModal(title, detail, label), on_confirm)

    @work(exclusive=True, group="build")
    async def _run_release_worker(self, mode: str, tag: str, output_dir: str) -> None:
        artifacts = await asyncio.to_thread(
            collect_artifact_manifest, self.git.repo_path, output_dir
        )
        if mode == "gh_upload":
            cmd = build_gh_release_upload_command(tag, artifacts)
        else:
            cmd = build_pypi_publish_command(artifacts, dry_run=mode == "pypi_dry")
        if cmd is None:
            self.notify(
                f"No eligible artifacts in '{output_dir}' or required CLI tool is missing.",
                severity="warning",
            )
            return
        log = self.query_one("#detail-view", RichLog)
        log.clear()
        log.write(Text(f"$ {format_command(cmd)}\n"))
        result = await self.build_coordinator.run(
            cmd,
            self.git.repo_path,
            on_line=lambda line: log.write(Text(line)),
        )
        if result.error:
            log.write(Text(f"\n[Release action failed: {result.error}]"))
            self.notify(f"Release action failed: {result.error}", severity="error")
        elif result.returncode == 0:
            log.write(Text("\n[Release action succeeded]"))
            self.notify("Release action succeeded.")
        else:
            log.write(Text(f"\n[Release action failed (exit {result.returncode})]"))
            self.notify(f"Release action failed (exit {result.returncode}).", severity="error")

    @on(Button.Pressed, "#btn-sync-gh")
    @work(exclusive=True)
    async def btn_sync_gh(self) -> None:
        self.notify("Fetching GitHub issues via `gh` CLI...")
        out = await self._run_gh(
            "issue", "list", "--limit", "30", "--json", "number,title,state,body,labels"
        )
        if out is None:
            return
        try:
            raw = json.loads(out)
            self.gh_issues = [
                {
                    "id": item["number"],
                    "title": item["title"],
                    "status": item["state"].lower(),
                    "body": item.get("body", ""),
                    "label": ",".join(lbl["name"] for lbl in item.get("labels", [])),
                    "source": "github",
                }
                for item in raw
            ]
            self._render_issues()
            self.notify(f"Loaded {len(self.gh_issues)} GitHub issues.")
        except Exception as exc:
            self.notify(f"Parse error: {exc}", severity="error")
