"""Main Textual application."""

import asyncio
import json
import os
import shlex
import shutil
import subprocess
from collections.abc import Awaitable, Callable, Iterable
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
)

from .git import AsyncGitHelper
from .issues import LocalIssueStore
from .modals import (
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
from .namib_night import use_namib_night
from .tasks import (
    detect_check_command,
    detect_tasks,
    draft_commit_message,
    resolve_llm_command,
)

MAX_PREVIEW_LINES = 800
HIDDEN_DIRS = frozenset(
    {".git", "__pycache__", ".venv", "node_modules", ".mypy_cache", ".pytest_cache", ".ruff_cache"}
)
FILE_MODES = ("content", "blame", "history")
PAGE_SIZE = 100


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
    #detail-view {
        height: 1fr;
        border: solid $surface-lighten-1;
        background: $surface;
        padding: 0 1;
    }
    .toolbar {
        height: 3;
        padding: 0 1;
        align: left middle;
        background: $surface-darken-1;
    }
    .toolbar Button {
        margin-right: 1;
    }
    """

    BINDINGS = [
        Binding("q", "quit", "Quit"),
        Binding("/", "focus_search", "Search"),
        Binding("escape", "clear_search", "Clear Search", show=False),
        Binding("r", "refresh_all", "Refresh"),
        Binding("b", "new_branch", "New Branch"),
        Binding("d", "delete_branch", "Delete Branch"),
        Binding("p", "git_pull", "Pull"),
        Binding("P", "git_push", "Push"),
        Binding("space", "toggle_stage", "Stage/Unstage"),
        Binding("C", "open_commit", "Commit"),
        Binding("a", "stage_all", "Stage All"),
        Binding("u", "unstage_all", "Unstage All"),
        Binding("x", "discard_file", "Discard"),
        Binding("f", "git_fetch", "Fetch"),
        Binding("y", "cherry_pick", "Cherry-pick"),
        Binding("v", "revert_commit", "Revert"),
        Binding("m", "cycle_file_mode", "File View Mode"),
        Binding("L", "load_more", "Load More"),
        Binding("R", "reset_commit", "Reset"),
        Binding("M", "merge_branch", "Merge"),
        Binding("B", "rebase_branch", "Rebase"),
        Binding("t", "new_tag", "New Tag"),
        Binding("s", "stash_push", "Stash"),
        Binding("i", "toggle_issues", "Toggle Issues"),
        Binding("n", "new_issue", "New Issue"),
        Binding("e", "edit_issue", "Edit Issue"),
        Binding("c", "toggle_issue_state", "Close/Reopen Issue"),
        Binding("o", "open_gh_issue", "Open in Browser"),
    ]

    def __init__(
        self, repo_path: str = ".", enable_issues: bool = True, commit_limit: int = 100
    ) -> None:
        super().__init__()
        self.git = AsyncGitHelper(repo_path)
        self.issue_store = LocalIssueStore(repo_path)
        self.issues_enabled = enable_issues
        self.commit_limit = commit_limit

        self.search_query: str = ""
        self.commits_cache: list[dict[str, str]] = []
        self.branches_cache: list[dict[str, str]] = []
        self.current_branch: str = ""
        self.selected_branch: str | None = None
        self.selected_commit: str | None = None
        self.selected_file: Path | None = None
        self.file_mode: str = "content"
        self.status_map: dict[str, str] = {}
        self.selected_status_path: str | None = None
        self.stashes_cache: list[dict[str, str]] = []
        self.tags_cache: list[dict[str, str]] = []
        self.selected_tag: str | None = None
        self.selected_stash: str | None = None
        self.gh_issues: list[dict] = []
        self.issues_cache: list[dict] = []
        self.selected_issue_id: int | None = None
        self.selected_gh_issue_id: int | None = None
        self.search_hits: list[tuple[str, int, str]] = []
        self.selected_search_hit: tuple[str, int] | None = None
        self.tasks_cache: list[dict[str, object]] = []
        self.selected_task_idx: int | None = None
        self.active_task_proc: asyncio.subprocess.Process | None = None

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
                        with Horizontal(classes="toolbar"):
                            yield Button("Load More (L)", id="btn-load-more")
                            yield Button("Cherry-pick (y)", id="btn-cherry-pick")
                            yield Button("Revert (v)", id="btn-revert")
                            yield Button("Reset (R)", id="btn-reset", variant="error")
                        yield DataTable(id="commits-table", cursor_type="row")
                    with TabPane("Status", id="tab-status"):
                        with Horizontal(classes="toolbar"):
                            yield Button("Stage / Unstage (Space)", id="btn-stage")
                            yield Button("Stage All (a)", id="btn-stage-all")
                            yield Button("Unstage All (u)", id="btn-unstage-all")
                            yield Button("Discard (x)", id="btn-discard", variant="error")
                            yield Button("Run Checks", id="btn-run-checks")
                            yield Static("", id="checks-badge")
                            yield Button("Commit (Shift+C)", id="btn-commit", variant="primary")
                        yield DataTable(id="status-table", cursor_type="row")
                    with TabPane("Branches", id="tab-branches"):
                        with Horizontal(classes="toolbar"):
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
                        with Horizontal(classes="toolbar"):
                            yield Button("+ New (t)", id="btn-new-tag", variant="primary")
                            yield Button("Delete (d)", id="btn-delete-tag", variant="error")
                            yield Button("Push", id="btn-push-tag")
                        yield DataTable(id="tags-table", cursor_type="row")
                    with TabPane("Stashes", id="tab-stashes"):
                        with Horizontal(classes="toolbar"):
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
                        with Horizontal(classes="toolbar"):
                            yield Button("Run (Enter)", id="btn-run-task", variant="primary")
                            yield Button("Cancel", id="btn-cancel-task", variant="error")
                        yield DataTable(id="tasks-table", cursor_type="row")
                    with TabPane("Issues", id="tab-issues"):
                        with Horizontal(classes="toolbar"):
                            yield Button("+ New (n)", id="btn-new-issue", variant="primary")
                            yield Button("Edit (e)", id="btn-edit-issue")
                            yield Button("Delete (x)", id="btn-delete-issue", variant="error")
                            yield Button("Toggle Open/Closed", id="btn-toggle-issue")
                            yield Button("Open (o)", id="btn-open-issue")
                            yield Button("Scan TODOs", id="btn-scan-todos")
                            yield Button("Sync GitHub (gh)", id="btn-sync-gh")
                        yield DataTable(id="issues-table", cursor_type="row")
            with Vertical(id="right-pane"):
                yield RichLog(id="detail-view", wrap=False, highlight=True, markup=False)
        yield Footer()

    def _load_themes(self) -> None:
        use_namib_night(self)

    def on_mount(self) -> None:
        self._setup_tables()
        self._apply_issue_tab_visibility()
        self.refresh_all_data()

        self._load_themes()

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
        self.query_one("#issues-table", DataTable).add_columns(
            "ID", "Status", "Label", "Source", "Title"
        )

    def _apply_issue_tab_visibility(self) -> None:
        tabs = self.query_one("#tabs", TabbedContent)
        if self.issues_enabled:
            tabs.show_tab("tab-issues")
        else:
            tabs.hide_tab("tab-issues")

    def _show_detail(
        self,
        content: str,
        lexer: str | None = None,
        highlight_lines: set[int] | None = None,
    ) -> None:
        lines = content.splitlines()
        if len(lines) > MAX_PREVIEW_LINES:
            content = (
                "\n".join(lines[:MAX_PREVIEW_LINES])
                + f"\n\n... [Truncated {len(lines) - MAX_PREVIEW_LINES} lines for performance]"
            )
        log = self.query_one("#detail-view", RichLog)
        log.clear()
        if lexer:
            log.write(
                Syntax(
                    content,
                    lexer,
                    theme="monokai",
                    line_numbers=True,
                    highlight_lines=highlight_lines,
                )
            )
        else:
            log.write(Text(content))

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
            "tab-issues": "#issues-table",
        }
        selector = target_map.get(active)
        if selector:
            self.query_one(selector).focus()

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
            self._render_issues()
            self._focus_active_tab_widget()

    @on(Input.Changed, "#search-input")
    def on_search_changed(self, event: Input.Changed) -> None:
        self.search_query = event.value.strip().lower()
        self._render_commits()
        self._render_branches()
        self._render_issues()

    @on(Input.Submitted, "#search-input")
    def on_search_submitted(self) -> None:
        self._focus_active_tab_widget()

    # -----------------------------------------------------------------
    # Async Data Loading & Filtered Rendering
    # -----------------------------------------------------------------

    @work(exclusive=True)
    async def refresh_all_data(self) -> None:
        if not await self.git.is_git_repo():
            self.query_one("#top-bar", Static).update(f"Not a Git repository: {self.git.repo_path}")
            return

        (
            (repo_name, branch, commits, status_files, branches),
            (stashes, tags),
        ) = await asyncio.gather(
            asyncio.gather(
                self.git.get_repo_name(),
                self.git.get_current_branch(),
                self.git.get_commits(max(self.commit_limit, len(self.commits_cache))),
                self.git.get_status_files(),
                self.git.get_branches(),
            ),
            asyncio.gather(self.git.get_stashes(), self.git.get_tags()),
        )
        self.current_branch = branch
        self.tags_cache = tags
        self.stashes_cache = stashes
        self.commits_cache = commits
        self.branches_cache = branches

        issue_badge = "ON" if self.issues_enabled else "OFF"
        sync = next((b["sync"] for b in branches if b["current"] and b["sync"]), "")
        sync_badge = f" [{sync}]" if sync else ""
        self.query_one("#top-bar", Static).update(
            f"Repo: {repo_name}  |  Branch: {branch}{sync_badge}  |  Issues: {issue_badge} "
            "('/' to search)"
        )

        self._render_commits()

        status_tbl = self.query_one("#status-table", DataTable)
        status_tbl.clear()
        self.status_map.clear()
        self.selected_status_path = None
        if status_files:
            for f in status_files:
                self.status_map[f["path"]] = f["status"]
                status_tbl.add_row(f["status"], f["path"], key=f["path"])
        else:
            status_tbl.add_row("--", "Working tree clean")

        self._render_branches()
        self._render_stashes()
        self._render_tags()
        self.tasks_cache = await asyncio.to_thread(detect_tasks, self.git.repo_path)
        self._render_tasks()
        self._render_issues()

    def _render_tasks(self) -> None:
        tbl = self.query_one("#tasks-table", DataTable)
        tbl.clear()
        self.selected_task_idx = None
        for idx, task in enumerate(self.tasks_cache):
            cmd = task["cmd"]
            cmd_str = " ".join(cmd) if isinstance(cmd, list) else str(cmd)
            tbl.add_row(str(task["source"]), str(task["name"]), cmd_str, key=str(idx))

    def _render_tags(self) -> None:
        tbl = self.query_one("#tags-table", DataTable)
        tbl.clear()
        self.selected_tag = None
        for t in self.tags_cache:
            tbl.add_row(t["name"], t["hash"], t["date"], t["subject"], key=t["name"])

    def _render_stashes(self) -> None:
        tbl = self.query_one("#stashes-table", DataTable)
        tbl.clear()
        self.selected_stash = None
        for s in self.stashes_cache:
            tbl.add_row(s["ref"], s["date"], s["message"], key=s["ref"])

    def _render_commits(self) -> None:
        commits_tbl = self.query_one("#commits-table", DataTable)
        commits_tbl.clear()
        q = self.search_query
        for c in self.commits_cache:
            if (
                not q
                or q in c["hash"].lower()
                or q in c["author"].lower()
                or q in c["subject"].lower()
            ):
                commits_tbl.add_row(c["hash"], c["author"], c["date"], c["subject"], key=c["hash"])

    def _render_branches(self) -> None:
        branches_tbl = self.query_one("#branches-table", DataTable)
        branches_tbl.clear()
        self.selected_branch = None
        q = self.search_query
        for b in self.branches_cache:
            if (
                not q
                or q in b["name"].lower()
                or q in b["hash"].lower()
                or q in b["subject"].lower()
            ):
                marker = "*" if b["current"] else ""
                branches_tbl.add_row(
                    marker, b["name"], b["hash"], b["sync"], b["subject"], key=b["name"]
                )

    def _render_issues(self) -> None:
        local = self.issue_store.load()
        self.issues_cache = local + self.gh_issues
        issues_tbl = self.query_one("#issues-table", DataTable)
        issues_tbl.clear()
        q = self.search_query
        for item in self.issues_cache:
            haystack = (
                f"#{item['id']} {item['status']} {item.get('label', '')} "
                f"{item.get('source', 'local')} {item['title']}"
            ).lower()
            if not q or q in haystack:
                key = f"{item['source']}:{item['id']}"
                issues_tbl.add_row(
                    f"#{item['id']}",
                    item["status"].upper(),
                    item.get("label", ""),
                    item.get("source", "local"),
                    item["title"],
                    key=key,
                )

    # -----------------------------------------------------------------
    # Selection & Preview Workers
    # -----------------------------------------------------------------

    @on(DataTable.RowHighlighted, "#commits-table")
    @work(exclusive=True, group="detail")
    async def on_commit_highlighted(self, event: DataTable.RowHighlighted) -> None:
        if event.row_key and event.row_key.value:
            self.selected_commit = event.row_key.value
            diff_text = await self.git.get_commit_diff(event.row_key.value)
            self._show_detail(diff_text, lexer="diff")
        else:
            self.selected_commit = None

    @on(DataTable.RowHighlighted, "#status-table")
    @work(exclusive=True, group="detail")
    async def on_status_highlighted(self, event: DataTable.RowHighlighted) -> None:
        if event.row_key and event.row_key.value:
            self.selected_status_path = event.row_key.value
            diff_text = await self.git.get_file_diff(event.row_key.value)
            self._show_detail(diff_text, lexer="diff")
        else:
            self.selected_status_path = None

    @on(DataTable.RowHighlighted, "#branches-table")
    @work(exclusive=True, group="detail")
    async def on_branch_highlighted(self, event: DataTable.RowHighlighted) -> None:
        if event.row_key and event.row_key.value:
            self.selected_branch = event.row_key.value
            _, out = await self.git.run_git("log", "-n", "15", "--oneline", event.row_key.value)
            self._show_detail(f"Recent commits on {event.row_key.value}:\n\n{out}")
        else:
            self.selected_branch = None

    @on(DataTable.RowHighlighted, "#tags-table")
    @work(exclusive=True, group="detail")
    async def on_tag_highlighted(self, event: DataTable.RowHighlighted) -> None:
        if event.row_key and event.row_key.value:
            self.selected_tag = event.row_key.value
            self._show_detail(await self.git.show_tag(event.row_key.value), lexer="diff")
        else:
            self.selected_tag = None

    @on(DataTable.RowHighlighted, "#stashes-table")
    @work(exclusive=True, group="detail")
    async def on_stash_highlighted(self, event: DataTable.RowHighlighted) -> None:
        if event.row_key and event.row_key.value:
            self.selected_stash = event.row_key.value
            self._show_detail(await self.git.stash_show(event.row_key.value), lexer="diff")
        else:
            self.selected_stash = None

    @on(DataTable.RowSelected, "#branches-table")
    def on_branch_selected(self, event: DataTable.RowSelected) -> None:
        if event.row_key and event.row_key.value:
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
                content = await asyncio.to_thread(
                    path.read_text, encoding="utf-8", errors="replace"
                )
                lexer = Syntax.guess_lexer(str(path), code=content)
                self._show_detail(content, lexer=lexer)
            except Exception as e:
                self._show_detail(f"Could not read {path}:\n{e}")

    @on(DataTable.RowHighlighted, "#issues-table")
    def on_issue_highlighted(self, event: DataTable.RowHighlighted) -> None:
        if not event.row_key or not event.row_key.value:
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
    # Actions & Interactive Git Commands
    # -----------------------------------------------------------------

    def action_refresh_all(self) -> None:
        self.refresh_all_data()
        self.notify("Repository refreshed.")

    def action_new_branch(self) -> None:
        def on_modal_close(branch_name: str | None) -> None:
            if branch_name:
                self._create_branch_worker(branch_name)

        self.push_screen(NewBranchModal(), on_modal_close)

    @work(exclusive=True, group="git_ops")
    async def _create_branch_worker(self, branch_name: str) -> None:
        ok, out = await self.git.create_branch(branch_name)
        if ok:
            self.notify(f"Created and switched to '{branch_name}'.")
            self.refresh_all_data()
        else:
            self.notify(f"Create branch failed: {out}", severity="error")

    def action_delete_branch(self) -> None:
        tabs = self.query_one("#tabs", TabbedContent)
        if tabs.active == "tab-tags":
            self._delete_tag()
            return
        if tabs.active != "tab-branches":
            return
        if not self.selected_branch:
            self.notify("Select a branch to delete first.", severity="warning")
            return
        if self.selected_branch == self.current_branch:
            self.notify("Cannot delete the currently checked-out branch.", severity="error")
            return
        if self.selected_branch.startswith("origin/"):
            self.notify("Remote branches cannot be deleted locally.", severity="warning")
            return

        target = self.selected_branch

        def on_confirm(mode: str | None) -> None:
            if mode in ("soft", "force"):
                self._delete_branch_worker(target, force=(mode == "force"))

        self.push_screen(ConfirmDeleteBranchModal(target), on_confirm)

    @work(exclusive=True, group="git_ops")
    async def _delete_branch_worker(self, branch_name: str, force: bool = False) -> None:
        ok, out = await self.git.delete_branch(branch_name, force=force)
        if ok:
            self.notify(f"Deleted branch '{branch_name}'.")
            self.refresh_all_data()
        else:
            self.notify(f"Delete failed: {out}", severity="error")

    @work(exclusive=True, group="git_ops")
    async def _switch_branch_worker(self, branch_name: str) -> None:
        if branch_name == self.current_branch:
            self.notify(f"Already on branch '{branch_name}'.")
            return
        self.notify(f"Switching to '{branch_name}'...")
        ok, out = await self.git.switch_branch(branch_name)
        if ok:
            self.notify(f"Switched to '{branch_name}'.")
            self.refresh_all_data()
        else:
            self.notify(f"Switch failed: {out}", severity="error")

    @work(exclusive=True, group="git_ops")
    async def action_git_pull(self) -> None:
        self.notify("Running git pull...")
        ok, out = await self.git.pull()
        if ok:
            summary = out.splitlines()[-1] if out else "Up to date."
            self.notify(f"Pull complete: {summary}")
            self.refresh_all_data()
        else:
            self.notify(f"Pull failed: {out}", severity="error")

    @work(exclusive=True, group="git_ops")
    async def action_git_push(self) -> None:
        self.notify("Running git push...")
        ok, out = await self.git.push()
        if ok:
            self.notify("Push complete.")
            self.refresh_all_data()
        else:
            self.notify(f"Push failed: {out}", severity="error")

    @work(exclusive=True, group="git_ops")
    async def action_toggle_stage(self) -> None:
        tabs = self.query_one("#tabs", TabbedContent)
        if tabs.active != "tab-status":
            return
        if not self.selected_status_path or self.selected_status_path not in self.status_map:
            self.notify("Select a changed file in the Status tab first.", severity="warning")
            return
        code = self.status_map[self.selected_status_path]
        ok, msg = await self.git.toggle_stage(code, self.selected_status_path)
        self.notify(msg, severity="information" if ok else "error")
        self.refresh_all_data()

    async def action_open_commit(self) -> None:
        last = await self.git.get_last_commit_message()
        llm_cmd = resolve_llm_command()

        ai_drafter: Callable[[], Awaitable[tuple[bool, str]]] | None = None
        if llm_cmd is not None:
            cmd = llm_cmd

            async def _draft() -> tuple[bool, str]:
                _, diff = await self.git.run_git("diff", "--cached")
                return await draft_commit_message(diff, cmd, self.git.repo_path)

            ai_drafter = _draft

        def on_commit_close(result: tuple[str, bool] | None) -> None:
            if result:
                self._perform_commit(*result)

        self.push_screen(
            CommitModal(last, ai_drafter=ai_drafter),
            on_commit_close,
        )

    @work(exclusive=True, group="git_ops")
    async def _perform_commit(self, message: str, amend: bool = False) -> None:
        ok, out = await self.git.commit(message, amend=amend)
        if ok:
            self.notify("Commit amended." if amend else "Commit created.")
            self.refresh_all_data()
        else:
            self.notify(f"Commit failed: {out}", severity="error")

    @work(exclusive=True, group="git_ops")
    async def _git_op_worker(
        self, label: str, op: Callable[[], Awaitable[tuple[bool, str]]]
    ) -> None:
        ok, out = await op()
        if ok:
            self.notify(f"{label} complete.")
            self.refresh_all_data()
        else:
            self.notify(f"{label} failed: {out}", severity="error")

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
        target = self.selected_commit
        if not target:
            self.notify("Select a commit first.", severity="warning")
            return

        def on_confirm(ok: bool | None) -> None:
            if ok:
                self._git_op_worker(f"{verb} {target}", lambda: op(target))

        self.push_screen(
            ConfirmModal(f"{verb} commit {target}?", "Applies on the current branch.", verb),
            on_confirm,
        )

    def action_cherry_pick(self) -> None:
        self._confirm_commit_op("Cherry-pick", self.git.cherry_pick)

    def action_revert_commit(self) -> None:
        self._confirm_commit_op("Revert", self.git.revert)

    def action_load_more(self) -> None:
        if self._on_tab("tab-commits"):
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
        target = self.selected_commit
        if not target:
            self.notify("Select a commit first.", severity="warning")
            return

        def on_mode(mode: str | None) -> None:
            if mode:
                self._git_op_worker(
                    f"Reset --{mode} to {target}", lambda: self.git.reset(mode, target)
                )

        self.push_screen(ResetModal(target), on_mode)

    def _confirm_branch_op(
        self, verb: str, op: Callable[[str], Awaitable[tuple[bool, str]]]
    ) -> None:
        if not self._on_tab("tab-branches"):
            return
        target = self.selected_branch
        if not target:
            self.notify("Select a branch first.", severity="warning")
            return
        if target == self.current_branch:
            self.notify(f"Cannot {verb.lower()} a branch into itself.", severity="error")
            return

        def on_confirm(ok: bool | None) -> None:
            if ok:
                self._git_op_worker(f"{verb} {target}", lambda: op(target))

        detail = f"{verb} '{target}' into '{self.current_branch}'. Conflicts abort the operation."
        self.push_screen(ConfirmModal(f"{verb} {target}?", detail, verb), on_confirm)

    def action_merge_branch(self) -> None:
        self._confirm_branch_op("Merge", self.git.merge)

    def action_rebase_branch(self) -> None:
        self._confirm_branch_op("Rebase", self.git.rebase)

    def action_new_tag(self) -> None:
        def on_close(result: dict[str, str] | None) -> None:
            if result:
                name, message = result["name"], result["message"]
                self._git_op_worker(f"Tag {name}", lambda: self.git.create_tag(name, message))

        self.push_screen(NewTagModal(), on_close)

    def _delete_tag(self) -> None:
        name = self.selected_tag
        if not name:
            self.notify("Select a tag first.", severity="warning")
            return

        def on_confirm(ok: bool | None) -> None:
            if ok:
                self._git_op_worker(f"Delete tag {name}", lambda: self.git.delete_tag(name))

        self.push_screen(ConfirmModal(f"Delete tag '{name}'?", "", "Delete"), on_confirm)

    def _push_tag(self) -> None:
        name = self.selected_tag
        if not name:
            self.notify("Select a tag first.", severity="warning")
            return
        self._git_op_worker(f"Push tag {name}", lambda: self.git.push_tag(name))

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

    def action_stage_all(self) -> None:
        if self._on_tab("tab-status"):
            self._git_op_worker("Stage all", self.git.stage_all)

    def action_unstage_all(self) -> None:
        if self._on_tab("tab-status"):
            self._git_op_worker("Unstage all", self.git.unstage_all)

    def action_git_fetch(self) -> None:
        if self._on_tab("tab-branches"):
            self.notify("Running git fetch...")
            self._git_op_worker("Fetch", self.git.fetch)

    def action_discard_file(self) -> None:
        if self._on_tab("tab-issues"):
            self.action_delete_issue()
            return
        if not self._on_tab("tab-status"):
            return
        path = self.selected_status_path
        if not path or path not in self.status_map:
            self.notify("Select a changed file in the Status tab first.", severity="warning")
            return
        code = self.status_map[path]
        detail = (
            "The untracked file will be deleted."
            if code == "??"
            else "Unstaged changes will be lost."
        )

        def on_confirm(ok: bool | None) -> None:
            if ok:
                self._git_op_worker(f"Discard {path}", lambda: self.git.discard(code, path))

        self.push_screen(
            ConfirmModal(f"Discard changes to '{path}'?", detail, "Discard"), on_confirm
        )

    def action_stash_push(self) -> None:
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

    def action_toggle_issues(self) -> None:
        self.issues_enabled = not self.issues_enabled
        self._apply_issue_tab_visibility()
        self.refresh_all_data()
        self.notify(f"Issue tracker {'enabled' if self.issues_enabled else 'hidden'}.")

    def action_new_issue(self) -> None:
        if not self.issues_enabled:
            self.notify("Enable the Issue Tracker first (press 'i').", severity="warning")
            return

        def on_modal_close(result: dict[str, str] | None) -> None:
            if result:
                self.issue_store.add_issue(result["title"], result["body"], result["label"])
                self._render_issues()
                self.notify(f"Created issue: {result['title']}")

        self.push_screen(NewIssueModal(), on_modal_close)

    def action_toggle_issue_state(self) -> None:
        if self.selected_issue_id is None:
            self.notify("Select a local issue first.", severity="warning")
            return
        self.issue_store.toggle_status(self.selected_issue_id)
        self._render_issues()
        self.notify(f"Toggled status for local issue #{self.selected_issue_id}.")

    @on(Input.Submitted, "#repo-search-input")
    @work(exclusive=True, group="search")
    async def on_repo_search_submitted(self, event: Input.Submitted) -> None:
        query = event.value.strip()
        tbl = self.query_one("#repo-search-table", DataTable)
        tbl.clear()
        self.selected_search_hit = None
        self.search_hits = await self.git.search_repo(query)
        for idx, (path, line_num, text) in enumerate(self.search_hits):
            tbl.add_row(path, str(line_num), text, key=str(idx))
        if self.search_hits:
            tbl.focus()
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
            content = await asyncio.to_thread(
                full_path.read_text, encoding="utf-8", errors="replace"
            )
            lexer = Syntax.guess_lexer(str(full_path), code=content)
            self._show_detail(content, lexer=lexer, highlight_lines={line_num})
        except Exception as e:
            self._show_detail(f"Could not read {rel_path}:\n{e}")

    def action_edit_issue(self) -> None:
        if any(self._on_tab(t) for t in ("tab-files", "tab-status", "tab-search")):
            self._open_in_editor()
            return
        if self.issues_enabled and self._on_tab("tab-issues"):
            self._edit_selected_issue()

    def _edit_selected_issue(self) -> None:
        if self.selected_issue_id is None:
            self.notify("Select a local issue first.", severity="warning")
            return
        issue_id = self.selected_issue_id
        target = next(
            (i for i in self.issues_cache if i["source"] == "local" and i["id"] == issue_id),
            None,
        )
        if target is None:
            return

        def on_modal_close(result: dict[str, str] | None) -> None:
            if result:
                self.issue_store.update_issue(
                    issue_id, result["title"], result["body"], result["label"]
                )
                self._render_issues()
                self.notify(f"Updated local issue #{issue_id}.")

        self.push_screen(NewIssueModal(target), on_modal_close)

    def action_delete_issue(self) -> None:
        if not self.issues_enabled or not self._on_tab("tab-issues"):
            return
        if self.selected_issue_id is None:
            self.notify("Select a local issue first.", severity="warning")
            return
        issue_id = self.selected_issue_id

        def on_confirm(ok: bool | None) -> None:
            if ok:
                self.issue_store.delete_issue(issue_id)
                self.selected_issue_id = None
                self._render_issues()
                self.notify(f"Deleted local issue #{issue_id}.")

        self.push_screen(
            ConfirmModal(f"Delete local issue #{issue_id}?", "This cannot be undone.", "Delete"),
            on_confirm,
        )

    def action_open_gh_issue(self) -> None:
        if not self.issues_enabled or not self._on_tab("tab-issues"):
            return
        if self.selected_gh_issue_id is None:
            self.notify("Select a GitHub issue first.", severity="warning")
            return
        self._open_gh_issue_worker(self.selected_gh_issue_id)

    @work(exclusive=True)
    async def _open_gh_issue_worker(self, issue_id: int) -> None:
        proc = await asyncio.create_subprocess_exec(
            "gh",
            "issue",
            "view",
            str(issue_id),
            "--web",
            cwd=self.git.repo_path,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        _, stderr = await proc.communicate()
        if proc.returncode != 0:
            self.notify(f"gh CLI failed: {stderr.decode().strip()}", severity="error")
        else:
            self.notify(f"Opened GitHub issue #{issue_id} in browser.")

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
        if not self.selected_branch:
            self.notify("Select a branch first.", severity="warning")
            return
        self._switch_branch_worker(self.selected_branch)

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

    def _resolve_editor_target(self) -> tuple[Path, int | None] | None:
        if self._on_tab("tab-files") and self.selected_file and self.selected_file.is_file():
            return self.selected_file, None
        if self._on_tab("tab-status") and self.selected_status_path:
            path = Path(self.git.repo_path) / self.selected_status_path
            return (path, None) if path.is_file() else None
        if self._on_tab("tab-search") and self.selected_search_hit:
            rel_path, line_num = self.selected_search_hit
            path = Path(self.git.repo_path) / rel_path
            return (path, line_num) if path.is_file() else None
        return None

    def _open_in_editor(self) -> None:
        target = self._resolve_editor_target()
        if target is None:
            self.notify("Select a file first.", severity="warning")
            return
        editor = os.environ.get("VISUAL") or os.environ.get("EDITOR") or "vi"
        parts = shlex.split(editor)
        if not parts or shutil.which(parts[0]) is None:
            self.notify(f"Editor '{editor}' not found.", severity="warning")
            return
        filepath, line_num = target
        cmd = list(parts)
        if line_num is not None and Path(parts[0]).stem.lower() in {"vi", "vim", "nvim", "nano"}:
            cmd.append(f"+{line_num}")
        cmd.append(str(filepath))
        with self.suspend():
            subprocess.run(cmd, check=False)  # noqa: S603
        self.refresh_all_data()

    @on(Button.Pressed, "#btn-scan-todos")
    @work(exclusive=True)
    async def btn_scan_todos(self) -> None:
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
                    self.issue_store.add_issue(result["title"], result["body"], result["label"])
                    self._render_issues()
                    self.notify(f"Created issue: {result['title']}")

            self.push_screen(NewIssueModal(prefill), on_issue_close)

        self.push_screen(TodoScannerModal(todos), on_todo_selected)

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
                self._run_task_worker([str(c) for c in cmd])

    @on(Button.Pressed, "#btn-run-task")
    def btn_run_task(self) -> None:
        if self.selected_task_idx is None:
            self.notify("Select a task first.", severity="warning")
            return
        cmd = self.tasks_cache[self.selected_task_idx]["cmd"]
        if isinstance(cmd, list):
            self._run_task_worker([str(c) for c in cmd])

    @on(Button.Pressed, "#btn-cancel-task")
    def btn_cancel_task(self) -> None:
        if self.active_task_proc is not None and self.active_task_proc.returncode is None:
            self.active_task_proc.terminate()
            self.notify("Task cancelled.", severity="warning")
        else:
            self.notify("No running task.", severity="warning")

    @work(exclusive=True, group="task_run")
    async def _run_task_worker(self, cmd: list[str]) -> None:
        log = self.query_one("#detail-view", RichLog)
        log.clear()
        log.write(Text(f"$ {' '.join(cmd)}\n"))
        try:
            proc = await asyncio.create_subprocess_exec(
                *cmd,
                cwd=self.git.repo_path,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.STDOUT,
            )
        except Exception as e:
            log.write(Text(f"Failed to start task: {e}"))
            return
        self.active_task_proc = proc
        if proc.stdout is not None:
            while line := await proc.stdout.readline():
                log.write(Text(line.decode("utf-8", errors="replace").rstrip()))
        rc = await proc.wait()
        self.active_task_proc = None
        status = "PASS" if rc == 0 else f"FAIL (exit {rc})"
        log.write(Text(f"\n[{status}]"))
        self.notify(f"Task {status}", severity="information" if rc == 0 else "error")

    @on(Button.Pressed, "#btn-run-checks")
    @work(exclusive=True, group="task_run")
    async def btn_run_checks(self) -> None:
        cmd = detect_check_command(self.git.repo_path)
        if not cmd:
            self.notify("No check runner (pre-commit, ruff, pytest) detected.", severity="warning")
            return
        badge = self.query_one("#checks-badge", Static)
        badge.update(" Checks: ... ")
        log = self.query_one("#detail-view", RichLog)
        log.clear()
        log.write(Text(f"$ {' '.join(cmd)}\n"))
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            cwd=self.git.repo_path,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
        )
        stdout, _ = await proc.communicate()
        output = stdout.decode("utf-8", errors="replace")
        if output:
            self._show_detail(f"$ {' '.join(cmd)}\n\n{output}")
        passed = proc.returncode == 0
        badge.update(" Checks: PASS " if passed else " Checks: FAIL ")
        self.notify(
            "Checks passed." if passed else "Checks failed.",
            severity="information" if passed else "error",
        )

    @on(Button.Pressed, "#btn-open-issue")
    def btn_open_issue(self) -> None:
        self.action_open_gh_issue()

    @on(Button.Pressed, "#btn-sync-gh")
    @work(exclusive=True)
    async def btn_sync_gh(self) -> None:
        self.notify("Fetching GitHub issues via `gh` CLI...")
        proc = await asyncio.create_subprocess_exec(
            "gh",
            "issue",
            "list",
            "--limit",
            "30",
            "--json",
            "number,title,state,body,labels",
            cwd=self.git.repo_path,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout, stderr = await proc.communicate()
        if proc.returncode != 0:
            self.notify(f"gh CLI failed: {stderr.decode().strip()}", severity="error")
            return
        try:
            raw = json.loads(stdout.decode())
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
        except Exception as e:
            self.notify(f"Parse error: {e}", severity="error")
