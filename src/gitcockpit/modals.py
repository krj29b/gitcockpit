"""Modal dialogs: branch create/delete, commit, new issue, dist build."""

from collections.abc import Awaitable, Callable

from textual import on, work
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical
from textual.screen import ModalScreen
from textual.widgets import Button, Checkbox, DataTable, Input, Label, Select, Static, TextArea

from .runner import split_command_line
from .tasks import MAX_AI_DIFF_CHARS, format_command


class CancellableModal[ResultT](ModalScreen[ResultT | None]):
    """Base dialog: Esc and the `#cancel` button both dismiss with None."""

    BINDINGS = [Binding("escape", "cancel", "Cancel")]

    def action_cancel(self) -> None:
        self.dismiss(None)

    @on(Button.Pressed, "#cancel")
    def handle_cancel(self) -> None:
        self.action_cancel()


class NewBranchModal(CancellableModal[str]):
    CSS = """
    NewBranchModal {
        align: center middle;
    }
    #branch-dialog {
        width: 56;
        height: auto;
        border: thick $primary;
        background: $surface;
        padding: 1 2;
    }
    #branch-dialog Label {
        margin-top: 1;
        text-style: bold;
    }
    #branch-buttons {
        align: right middle;
        height: 3;
        margin-top: 1;
    }
    #branch-buttons Button {
        margin-left: 1;
    }
    """

    def __init__(self, initial_name: str = "") -> None:
        super().__init__()
        self.initial_name = initial_name

    def compose(self) -> ComposeResult:
        with Vertical(id="branch-dialog"):
            yield Static("Create & Switch to New Branch")
            yield Label("Branch Name")
            yield Input(
                value=self.initial_name,
                placeholder="feature/my-new-branch",
                id="branch-name",
            )
            with Horizontal(id="branch-buttons"):
                yield Button("Cancel", variant="default", id="cancel")
                yield Button("Create", variant="primary", id="create-branch")

    def on_mount(self) -> None:
        self.query_one("#branch-name", Input).focus()

    @on(Input.Submitted, "#branch-name")
    def handle_enter(self) -> None:
        self._submit()

    @on(Button.Pressed, "#create-branch")
    def handle_create(self) -> None:
        self._submit()

    def _submit(self) -> None:
        name = self.query_one("#branch-name", Input).value.strip()
        if not name or " " in name:
            self.notify("Enter a valid branch name without spaces.", severity="error")
            return
        self.dismiss(name)


class ConfirmDeleteBranchModal(CancellableModal[str]):
    CSS = """
    ConfirmDeleteBranchModal {
        align: center middle;
    }
    #delete-dialog {
        width: 60;
        height: auto;
        border: thick $error;
        background: $surface;
        padding: 1 2;
    }
    #delete-buttons {
        align: right middle;
        height: 3;
        margin-top: 1;
    }
    #delete-buttons Button {
        margin-left: 1;
    }
    """

    def __init__(self, branch_name: str) -> None:
        super().__init__()
        self.branch_name = branch_name

    def compose(self) -> ComposeResult:
        with Vertical(id="delete-dialog"):
            yield Static(f"Delete local branch '{self.branch_name}'?")
            yield Static("Use Force (-D) only if the branch has unmerged commits.")
            with Horizontal(id="delete-buttons"):
                yield Button("Cancel", variant="default", id="cancel")
                yield Button("Delete (-d)", variant="warning", id="delete-soft")
                yield Button("Force (-D)", variant="error", id="delete-force")

    @on(Button.Pressed, "#delete-soft")
    def handle_soft(self) -> None:
        self.dismiss("soft")

    @on(Button.Pressed, "#delete-force")
    def handle_force(self) -> None:
        self.dismiss("force")


class ConfirmModal(CancellableModal[bool]):
    """Generic yes/no confirmation for destructive actions."""

    CSS = """
    ConfirmModal {
        align: center middle;
    }
    #confirm-dialog {
        width: 60;
        height: auto;
        border: thick $error;
        background: $surface;
        padding: 1 2;
    }
    #confirm-buttons {
        align: right middle;
        height: 3;
        margin-top: 1;
    }
    #confirm-buttons Button {
        margin-left: 1;
    }
    """

    def __init__(self, title: str, detail: str = "", confirm_label: str = "Confirm") -> None:
        super().__init__()
        self.title_text = title
        self.detail = detail
        self.confirm_label = confirm_label

    def compose(self) -> ComposeResult:
        with Vertical(id="confirm-dialog"):
            yield Static(self.title_text)
            if self.detail:
                yield Static(self.detail)
            with Horizontal(id="confirm-buttons"):
                yield Button("Cancel", variant="default", id="cancel")
                yield Button(self.confirm_label, variant="error", id="confirm")

    @on(Button.Pressed, "#confirm")
    def handle_confirm(self) -> None:
        self.dismiss(True)


class NewStashModal(CancellableModal[str]):
    CSS = """
    NewStashModal {
        align: center middle;
    }
    #stash-dialog {
        width: 56;
        height: auto;
        border: thick $primary;
        background: $surface;
        padding: 1 2;
    }
    #stash-buttons {
        align: right middle;
        height: 3;
        margin-top: 1;
    }
    #stash-buttons Button {
        margin-left: 1;
    }
    """

    def compose(self) -> ComposeResult:
        with Vertical(id="stash-dialog"):
            yield Static("Stash working tree changes")
            yield Label("Message (optional)")
            yield Input(placeholder="WIP: ...", id="stash-msg")
            with Horizontal(id="stash-buttons"):
                yield Button("Cancel", variant="default", id="cancel")
                yield Button("Stash", variant="primary", id="submit-stash")

    def on_mount(self) -> None:
        self.query_one("#stash-msg", Input).focus()

    @on(Input.Submitted, "#stash-msg")
    def handle_enter(self) -> None:
        self.handle_submit()

    @on(Button.Pressed, "#submit-stash")
    def handle_submit(self) -> None:
        self.dismiss(self.query_one("#stash-msg", Input).value.strip())


class CommitModal(CancellableModal[tuple[str, bool]]):
    CSS = """
    CommitModal {
        align: center middle;
    }
    #commit-dialog {
        width: 64;
        height: auto;
        border: thick $primary;
        background: $surface;
        padding: 1 2;
    }
    #commit-dialog Label {
        margin-top: 1;
        text-style: bold;
    }
    #nothing-staged {
        color: $text-warning;
    }
    #commit-msg {
        height: 6;
        margin-bottom: 1;
    }
    #commit-buttons {
        align: right middle;
        height: 3;
    }
    #commit-buttons Button {
        margin-left: 1;
    }
    """

    def __init__(
        self,
        last_message: str = "",
        ai_drafter: Callable[[], Awaitable[tuple[bool, str]]] | None = None,
        ai_tool_label: str | None = None,
        *,
        draft: tuple[str, bool] = ("", False),
        nothing_staged: bool = False,
    ) -> None:
        super().__init__()
        self.last_message = last_message
        self.ai_drafter = ai_drafter
        self.ai_tool_label = ai_tool_label
        self.initial_message, self.initial_amend = draft
        self.nothing_staged = nothing_staged
        self.cancelled_message = ""
        self._draft = self.initial_message if self.initial_amend else ""

    def compose(self) -> ComposeResult:
        with Vertical(id="commit-dialog"):
            yield Static("Commit Staged Changes")
            if self.nothing_staged:
                yield Static("Nothing is staged. Stage files first, or amend.", id="nothing-staged")
            yield Label("Commit Message")
            yield TextArea(self.initial_message, id="commit-msg")
            yield Checkbox("Amend last commit", self.initial_amend, id="commit-amend")
            if self.ai_drafter is not None and self.ai_tool_label:
                yield Static(
                    f"AI draft sends staged diff (up to {MAX_AI_DIFF_CHARS} chars) to: {self.ai_tool_label}",
                    id="ai-disclosure",
                )
            with Horizontal(id="commit-buttons"):
                yield Button("Draft with AI", id="draft-ai", disabled=self.ai_drafter is None)
                yield Button("Cancel", variant="default", id="cancel")
                yield Button("Commit", variant="primary", id="submit-commit")

    def on_mount(self) -> None:
        self.query_one("#commit-msg", TextArea).focus()

    def action_cancel(self) -> None:
        # While amending, the box holds the old commit's message, so keep the draft under it.
        amend = self.query_one("#commit-amend", Checkbox).value
        text = self.query_one("#commit-msg", TextArea).text
        self.cancelled_message = self._draft if amend else text
        super().action_cancel()

    @on(Checkbox.Changed, "#commit-amend")
    def handle_amend_toggled(self, event: Checkbox.Changed) -> None:
        area = self.query_one("#commit-msg", TextArea)
        if event.value:
            self._draft = area.text
            area.text = self.last_message
        else:
            area.text = self._draft

    @on(Button.Pressed, "#draft-ai")
    @work(exclusive=True)
    async def handle_draft_ai(self) -> None:
        if self.ai_drafter is None:
            return
        btn = self.query_one("#draft-ai", Button)
        btn.disabled = True
        try:
            ok, result = await self.ai_drafter()
            if ok:
                self.query_one("#commit-msg", TextArea).text = result
            else:
                self.notify(f"AI draft failed: {result}", severity="error")
        finally:
            btn.disabled = False

    @on(Button.Pressed, "#submit-commit")
    def handle_submit(self) -> None:
        msg = self.query_one("#commit-msg", TextArea).text.strip()
        if not msg:
            self.notify("Commit message cannot be empty.", severity="error")
            return
        self.dismiss((msg, self.query_one("#commit-amend", Checkbox).value))


class NewIssueModal(CancellableModal[dict[str, str]]):
    CSS = """
    NewIssueModal {
        align: center middle;
    }
    #dialog {
        width: 64;
        height: auto;
        border: thick $primary;
        background: $surface;
        padding: 1 2;
    }
    #dialog Label {
        margin-top: 1;
        text-style: bold;
    }
    #issue-body {
        height: 8;
        margin-bottom: 1;
    }
    #buttons {
        align: right middle;
        height: 3;
    }
    #buttons Button {
        margin-left: 1;
    }
    """

    def __init__(self, issue: dict | None = None) -> None:
        super().__init__()
        self.issue = issue

    def compose(self) -> ComposeResult:
        heading = "Edit Local Issue" if self.issue else "Create New Local Issue"
        submit_label = "Save" if self.issue else "Create Issue"
        title_val = self.issue["title"] if self.issue else ""
        label_val = self.issue.get("label", "task") if self.issue else "task"
        body_val = self.issue.get("body", "") if self.issue else ""
        with Vertical(id="dialog"):
            yield Static(heading)
            yield Label("Title")
            yield Input(
                value=title_val, placeholder="Bug: crash on empty commit...", id="issue-title"
            )
            yield Label("Label (e.g., bug, feature, task)")
            yield Input(value=label_val, id="issue-label")
            yield Label("Description")
            yield TextArea(body_val, id="issue-body")
            with Horizontal(id="buttons"):
                yield Button("Cancel", variant="default", id="cancel")
                yield Button(submit_label, variant="primary", id="create")

    @on(Button.Pressed, "#create")
    def handle_create(self) -> None:
        title = self.query_one("#issue-title", Input).value.strip()
        label = self.query_one("#issue-label", Input).value.strip() or "task"
        body = self.query_one("#issue-body", TextArea).text.strip()
        if not title:
            self.notify("Title is required.", severity="error")
            return
        self.dismiss({"title": title, "label": label, "body": body})


class NewTagModal(CancellableModal[dict[str, str]]):
    CSS = """
    NewTagModal {
        align: center middle;
    }
    #tag-dialog {
        width: 56;
        height: auto;
        border: thick $primary;
        background: $surface;
        padding: 1 2;
    }
    #tag-dialog Label {
        margin-top: 1;
        text-style: bold;
    }
    #tag-buttons {
        align: right middle;
        height: 3;
        margin-top: 1;
    }
    #tag-buttons Button {
        margin-left: 1;
    }
    """

    def compose(self) -> ComposeResult:
        with Vertical(id="tag-dialog"):
            yield Static("Create annotated tag at HEAD")
            yield Label("Tag Name")
            yield Input(placeholder="v1.0.0", id="tag-name")
            yield Label("Message (optional)")
            yield Input(id="tag-msg")
            with Horizontal(id="tag-buttons"):
                yield Button("Cancel", variant="default", id="cancel")
                yield Button("Create", variant="primary", id="create-tag")

    def on_mount(self) -> None:
        self.query_one("#tag-name", Input).focus()

    @on(Input.Submitted)
    @on(Button.Pressed, "#create-tag")
    def handle_create(self) -> None:
        name = self.query_one("#tag-name", Input).value.strip()
        if not name or " " in name:
            self.notify("Enter a valid tag name without spaces.", severity="error")
            return
        self.dismiss({"name": name, "message": self.query_one("#tag-msg", Input).value.strip()})


class ResetModal(CancellableModal[str]):
    CSS = """
    ResetModal {
        align: center middle;
    }
    #reset-dialog {
        width: 64;
        height: auto;
        border: thick $error;
        background: $surface;
        padding: 1 2;
    }
    #reset-buttons {
        align: right middle;
        height: 3;
        margin-top: 1;
    }
    #reset-buttons Button {
        margin-left: 1;
    }
    """

    def __init__(self, commit_hash: str) -> None:
        super().__init__()
        self.commit_hash = commit_hash

    def compose(self) -> ComposeResult:
        with Vertical(id="reset-dialog"):
            yield Static(f"Reset current branch to {self.commit_hash}?")
            yield Static(
                "Soft keeps index and files; Mixed keeps files; Hard DISCARDS all changes."
            )
            with Horizontal(id="reset-buttons"):
                yield Button("Cancel", variant="default", id="cancel")
                yield Button("Soft", variant="primary", id="reset-soft")
                yield Button("Mixed", variant="warning", id="reset-mixed")
                yield Button("Hard", variant="error", id="reset-hard")

    @on(Button.Pressed, "#reset-soft")
    def handle_soft(self) -> None:
        self.dismiss("soft")

    @on(Button.Pressed, "#reset-mixed")
    def handle_mixed(self) -> None:
        self.dismiss("mixed")

    @on(Button.Pressed, "#reset-hard")
    def handle_hard(self) -> None:
        self.dismiss("hard")


class TodoScannerModal(CancellableModal[tuple[str, int, str]]):
    CSS = """
    TodoScannerModal {
        align: center middle;
    }
    #todo-dialog {
        width: 90;
        height: 28;
        border: thick $primary;
        background: $surface;
        padding: 1 2;
    }
    #todo-table {
        height: 1fr;
        margin-top: 1;
    }
    #todo-buttons {
        align: right middle;
        height: 3;
        margin-top: 1;
    }
    #todo-buttons Button {
        margin-left: 1;
    }
    """

    def __init__(self, todos: list[tuple[str, int, str]]) -> None:
        super().__init__()
        self.todos = todos

    def compose(self) -> ComposeResult:
        with Vertical(id="todo-dialog"):
            yield Static(f"Found {len(self.todos)} TODO / FIXME / HACK comments")
            yield DataTable(id="todo-table", cursor_type="row")
            with Horizontal(id="todo-buttons"):
                yield Button("Cancel", variant="default", id="cancel")
                yield Button("Promote to Issue", variant="primary", id="promote")

    def on_mount(self) -> None:
        tbl = self.query_one("#todo-table", DataTable)
        tbl.add_columns("File", "Line", "Comment")
        for idx, (path, line_num, text) in enumerate(self.todos):
            tbl.add_row(path, str(line_num), text, key=str(idx))
        tbl.focus()

    @on(DataTable.RowSelected, "#todo-table")
    def handle_row_selected(self, event: DataTable.RowSelected) -> None:
        if event.row_key and event.row_key.value is not None:
            self.dismiss(self.todos[int(event.row_key.value)])

    @on(Button.Pressed, "#promote")
    def handle_promote(self) -> None:
        tbl = self.query_one("#todo-table", DataTable)
        if tbl.cursor_row is not None and 0 <= tbl.cursor_row < len(self.todos):
            self.dismiss(self.todos[tbl.cursor_row])


class PushUpstreamModal(CancellableModal[str]):
    """Confirm destination remote and tracking branch change before pushing with `-u`."""

    CSS = """
    PushUpstreamModal {
        align: center middle;
    }
    #push-upstream-dialog {
        width: 72;
        height: auto;
        border: thick $primary;
        background: $surface;
        padding: 1 2;
    }
    #remote-table {
        height: auto;
        max-height: 10;
        margin-top: 1;
    }
    #push-upstream-buttons {
        align: right middle;
        height: 3;
        margin-top: 1;
    }
    #push-upstream-buttons Button {
        margin-left: 1;
    }
    """

    def __init__(
        self,
        branch: str,
        remotes: list[str],
        *,
        heading: str | None = None,
        prompt: str | None = None,
        confirm_label: str = "Push & Set Upstream",
    ) -> None:
        super().__init__()
        self.branch = branch
        self.heading = heading or f"No upstream configured for '{branch}'"
        self.prompt = (
            prompt or f"Select a remote to push and set tracking (git push -u <remote> {branch}):"
        )
        self.confirm_label = confirm_label
        ordered = (
            ["origin", *(r for r in remotes if r != "origin")]
            if "origin" in remotes
            else list(remotes)
        )
        self.remotes = ordered

    def compose(self) -> ComposeResult:
        with Vertical(id="push-upstream-dialog"):
            yield Static(self.heading)
            yield Static(self.prompt)
            yield DataTable(id="remote-table", cursor_type="row")
            with Horizontal(id="push-upstream-buttons"):
                yield Button("Cancel", variant="default", id="cancel")
                yield Button(self.confirm_label, variant="primary", id="confirm-push")

    def on_mount(self) -> None:
        tbl = self.query_one("#remote-table", DataTable)
        tbl.add_columns("Remote", "Destination")
        for remote in self.remotes:
            tbl.add_row(remote, f"{remote}/{self.branch}", key=remote)
        tbl.focus()

    @on(DataTable.RowSelected, "#remote-table")
    def handle_row_selected(self, event: DataTable.RowSelected) -> None:
        if event.row_key and isinstance(event.row_key.value, str):
            self.dismiss(event.row_key.value)

    @on(Button.Pressed, "#confirm-push")
    def handle_confirm(self) -> None:
        tbl = self.query_one("#remote-table", DataTable)
        if tbl.cursor_row is not None and 0 <= tbl.cursor_row < len(self.remotes):
            self.dismiss(self.remotes[tbl.cursor_row])


class RepoSwitcherModal(CancellableModal[str]):
    """Filter recent repositories or enter a path to switch without restarting."""

    CSS = """
    RepoSwitcherModal {
        align: center middle;
    }
    #repo-switcher-dialog {
        width: 84;
        height: 24;
        border: thick $primary;
        background: $surface;
        padding: 1 2;
    }
    #repo-table {
        height: 1fr;
        margin-top: 1;
    }
    #repo-switcher-buttons {
        align: right middle;
        height: 3;
        margin-top: 1;
    }
    #repo-switcher-buttons Button {
        margin-left: 1;
    }
    """

    def __init__(self, repos: list[str], current_repo: str = "") -> None:
        super().__init__()
        self.repos = list(repos)
        self.current_repo = current_repo
        self._filtered: list[str] = list(repos)

    def compose(self) -> ComposeResult:
        with Vertical(id="repo-switcher-dialog"):
            yield Static("Switch Repository")
            yield Input(
                placeholder="Filter recent repos or enter a path (Enter)...",
                id="repo-filter",
            )
            yield DataTable(id="repo-table", cursor_type="row")
            with Horizontal(id="repo-switcher-buttons"):
                yield Button("Cancel", variant="default", id="cancel")
                yield Button("Switch", variant="primary", id="switch-repo")

    def on_mount(self) -> None:
        tbl = self.query_one("#repo-table", DataTable)
        tbl.add_columns("Current", "Repository Path")
        self._render_repos("")
        self.query_one("#repo-filter", Input).focus()

    def _render_repos(self, query: str) -> None:
        tbl = self.query_one("#repo-table", DataTable)
        tbl.clear()
        q = query.strip().lower()
        self._filtered = [r for r in self.repos if not q or q in r.lower()]
        for idx, path in enumerate(self._filtered):
            marker = "*" if path == self.current_repo else ""
            tbl.add_row(marker, path, key=str(idx))

    @on(Input.Changed, "#repo-filter")
    def handle_filter_changed(self, event: Input.Changed) -> None:
        self._render_repos(event.value)

    @on(Input.Submitted, "#repo-filter")
    def handle_filter_submitted(self) -> None:
        self._confirm_selection()

    @on(DataTable.RowSelected, "#repo-table")
    def handle_row_selected(self, event: DataTable.RowSelected) -> None:
        if event.row_key and event.row_key.value is not None:
            self.dismiss(self._filtered[int(event.row_key.value)])

    @on(Button.Pressed, "#switch-repo")
    def handle_switch(self) -> None:
        self._confirm_selection()

    def _confirm_selection(self) -> None:
        tbl = self.query_one("#repo-table", DataTable)
        if (
            self._filtered
            and tbl.cursor_row is not None
            and 0 <= tbl.cursor_row < len(self._filtered)
        ):
            self.dismiss(self._filtered[tbl.cursor_row])
            return
        typed = self.query_one("#repo-filter", Input).value.strip()
        if typed:
            self.dismiss(typed)
            return
        self.notify("Select a repository or enter a path.", severity="warning")


class BuildDistModal(CancellableModal[dict[str, object]]):
    """Configure and launch a dist artifact build with dirty-tree guard."""

    CSS = """
    BuildDistModal {
        align: center middle;
    }
    #build-dialog {
        width: 76;
        height: auto;
        border: thick $primary;
        background: $surface;
        padding: 1 2;
    }
    #build-dialog Label {
        margin-top: 1;
        text-style: bold;
    }
    #dirty-warning {
        color: $text-warning;
        margin-top: 1;
    }
    #build-buttons {
        align: right middle;
        height: 3;
        margin-top: 1;
    }
    #build-buttons Button {
        margin-left: 1;
    }
    """

    def __init__(
        self,
        targets: list[dict[str, object]],
        *,
        is_dirty: bool = False,
        twine_available: bool = False,
    ) -> None:
        super().__init__()
        self.targets = list(targets)
        self.is_dirty = is_dirty
        self.twine_available = twine_available

    def _target_command_str(self, target: dict[str, object]) -> str:
        raw_cmd = target.get("command")
        if isinstance(raw_cmd, list):
            return format_command([str(part) for part in raw_cmd])
        return ""

    def compose(self) -> ComposeResult:
        default_cmd = self._target_command_str(self.targets[0]) if self.targets else ""
        default_out = str(self.targets[0].get("output_dir", "dist")) if self.targets else "dist"
        with Vertical(id="build-dialog"):
            yield Static("Build Distribution Artifacts")
            if self.is_dirty:
                yield Static("Warning: Working tree has uncommitted changes.", id="dirty-warning")
                yield Checkbox("Allow build on dirty working tree", value=False, id="allow-dirty")
            if len(self.targets) > 1:
                yield Label("Detected Profile")
                options = [(str(t["name"]), idx) for idx, t in enumerate(self.targets)]
                yield Select(options, value=0, allow_blank=False, id="build-target")
            yield Label("Build Command")
            yield Input(value=default_cmd, placeholder="uv build --clear", id="build-cmd")
            yield Label("Output Directory")
            yield Input(value=default_out, placeholder="dist", id="build-output-dir")
            yield Checkbox("Clean output directory before build", value=True, id="clean-output")
            yield Checkbox(
                "Check artifacts with twine after build",
                value=False,
                disabled=not self.twine_available,
                id="check-artifacts",
            )
            with Horizontal(id="build-buttons"):
                yield Button("Cancel", variant="default", id="cancel")
                yield Button("Build", variant="primary", id="start-build")

    def on_mount(self) -> None:
        self.query_one("#build-cmd", Input).focus()

    @on(Select.Changed, "#build-target")
    def handle_target_changed(self, event: Select.Changed) -> None:
        if isinstance(event.value, int) and 0 <= event.value < len(self.targets):
            target = self.targets[event.value]
            self.query_one("#build-cmd", Input).value = self._target_command_str(target)
            self.query_one("#build-output-dir", Input).value = str(target.get("output_dir", "dist"))

    @on(Input.Submitted, "#build-cmd")
    @on(Input.Submitted, "#build-output-dir")
    @on(Button.Pressed, "#start-build")
    def handle_submit(self) -> None:
        if self.is_dirty and not self.query_one("#allow-dirty", Checkbox).value:
            self.notify(
                "Working tree has uncommitted changes. Check the override box to build.",
                severity="warning",
            )
            return
        raw_cmd = self.query_one("#build-cmd", Input).value.strip()
        try:
            cmd = split_command_line(raw_cmd)
        except ValueError as exc:
            self.notify(f"Invalid build command: {exc}", severity="error")
            return
        if not cmd:
            self.notify("Build command cannot be empty.", severity="error")
            return
        output_dir = self.query_one("#build-output-dir", Input).value.strip()
        clean = self.query_one("#clean-output", Checkbox).value
        check_artifacts = self.query_one("#check-artifacts", Checkbox).value
        self.dismiss(
            {
                "command": cmd,
                "output_dir": output_dir,
                "clean": clean,
                "check_artifacts": check_artifacts,
            }
        )


class ReleaseHandoffModal(CancellableModal[dict[str, str]]):
    """Choose a release/publish action (PyPI dry-run, GitHub Release upload, or PyPI publish)."""

    CSS = """
    ReleaseHandoffModal {
        align: center middle;
    }
    #release-dialog {
        width: 76;
        height: auto;
        border: thick $primary;
        background: $surface;
        padding: 1 2;
    }
    #release-dialog Label {
        margin-top: 1;
        text-style: bold;
    }
    #release-buttons {
        align: right middle;
        height: 3;
        margin-top: 1;
    }
    #release-buttons Button {
        margin-left: 1;
    }
    """

    def __init__(
        self,
        *,
        default_tag: str = "",
        output_dir: str = "dist",
        gh_available: bool = False,
        uv_available: bool = False,
    ) -> None:
        super().__init__()
        self.default_tag = default_tag
        self.output_dir = output_dir
        self.gh_available = gh_available
        self.uv_available = uv_available

    def compose(self) -> ComposeResult:
        with Vertical(id="release-dialog"):
            yield Static("Release Upload & Publish Handoff")
            yield Label("Release Tag (for GitHub Release upload)")
            yield Input(value=self.default_tag, placeholder="v1.0.0", id="release-tag")
            yield Label("Artifact Directory")
            yield Input(value=self.output_dir, placeholder="dist", id="release-output-dir")
            with Horizontal(id="release-buttons"):
                yield Button("Cancel", variant="default", id="cancel")
                yield Button(
                    "PyPI Dry-Run",
                    variant="primary",
                    id="release-pypi-dry",
                    disabled=not self.uv_available,
                )
                yield Button(
                    "GH Upload",
                    variant="warning",
                    id="release-gh-upload",
                    disabled=not self.gh_available,
                )
                yield Button(
                    "Publish PyPI",
                    variant="error",
                    id="release-pypi-live",
                    disabled=not self.uv_available,
                )

    def on_mount(self) -> None:
        self.query_one("#release-tag", Input).focus()

    def _submit(self, mode: str) -> None:
        tag = self.query_one("#release-tag", Input).value.strip()
        output_dir = self.query_one("#release-output-dir", Input).value.strip() or "dist"
        if mode == "gh_upload" and not tag:
            self.notify("Enter a release tag for GitHub upload.", severity="error")
            return
        self.dismiss({"mode": mode, "tag": tag, "output_dir": output_dir})

    @on(Button.Pressed, "#release-pypi-dry")
    def handle_pypi_dry(self) -> None:
        self._submit("pypi_dry")

    @on(Button.Pressed, "#release-gh-upload")
    def handle_gh_upload(self) -> None:
        self._submit("gh_upload")

    @on(Button.Pressed, "#release-pypi-live")
    def handle_pypi_live(self) -> None:
        self._submit("pypi_live")
