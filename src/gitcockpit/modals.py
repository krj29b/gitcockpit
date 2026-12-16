"""Modal dialogs: branch create/delete, commit, new issue."""

from typing import Dict, Optional

from textual import on
from textual.app import ComposeResult
from textual.containers import Horizontal, Vertical
from textual.screen import ModalScreen
from textual.widgets import Button, Input, Label, Static, TextArea


class NewBranchModal(ModalScreen[Optional[str]]):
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

    def compose(self) -> ComposeResult:
        with Vertical(id="branch-dialog"):
            yield Static("Create & Switch to New Branch")
            yield Label("Branch Name")
            yield Input(placeholder="feature/my-new-branch", id="branch-name")
            with Horizontal(id="branch-buttons"):
                yield Button("Cancel", variant="default", id="cancel")
                yield Button("Create", variant="primary", id="create-branch")

    def on_mount(self) -> None:
        self.query_one("#branch-name", Input).focus()

    @on(Input.Submitted, "#branch-name")
    def handle_enter(self) -> None:
        self._submit()

    @on(Button.Pressed, "#cancel")
    def handle_cancel(self) -> None:
        self.dismiss(None)

    @on(Button.Pressed, "#create-branch")
    def handle_create(self) -> None:
        self._submit()

    def _submit(self) -> None:
        name = self.query_one("#branch-name", Input).value.strip()
        if not name or " " in name:
            self.notify("Enter a valid branch name without spaces.", severity="error")
            return
        self.dismiss(name)


class ConfirmDeleteBranchModal(ModalScreen[Optional[str]]):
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

    def __init__(self, branch_name: str):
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

    @on(Button.Pressed, "#cancel")
    def handle_cancel(self) -> None:
        self.dismiss(None)

    @on(Button.Pressed, "#delete-soft")
    def handle_soft(self) -> None:
        self.dismiss("soft")

    @on(Button.Pressed, "#delete-force")
    def handle_force(self) -> None:
        self.dismiss("force")


class CommitModal(ModalScreen[Optional[str]]):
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

    def compose(self) -> ComposeResult:
        with Vertical(id="commit-dialog"):
            yield Static("Commit Staged Changes")
            yield Label("Commit Message")
            yield TextArea(id="commit-msg")
            with Horizontal(id="commit-buttons"):
                yield Button("Cancel", variant="default", id="cancel")
                yield Button("Commit", variant="primary", id="submit-commit")

    def on_mount(self) -> None:
        self.query_one("#commit-msg", TextArea).focus()

    @on(Button.Pressed, "#cancel")
    def handle_cancel(self) -> None:
        self.dismiss(None)

    @on(Button.Pressed, "#submit-commit")
    def handle_submit(self) -> None:
        msg = self.query_one("#commit-msg", TextArea).text.strip()
        if not msg:
            self.notify("Commit message cannot be empty.", severity="error")
            return
        self.dismiss(msg)


class NewIssueModal(ModalScreen[Optional[Dict[str, str]]]):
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

    def compose(self) -> ComposeResult:
        with Vertical(id="dialog"):
            yield Static("Create New Local Issue")
            yield Label("Title")
            yield Input(placeholder="Bug: crash on empty commit...", id="issue-title")
            yield Label("Label (e.g., bug, feature, task)")
            yield Input(value="task", id="issue-label")
            yield Label("Description")
            yield TextArea(id="issue-body")
            with Horizontal(id="buttons"):
                yield Button("Cancel", variant="default", id="cancel")
                yield Button("Create Issue", variant="primary", id="create")

    @on(Button.Pressed, "#cancel")
    def handle_cancel(self) -> None:
        self.dismiss(None)

    @on(Button.Pressed, "#create")
    def handle_create(self) -> None:
        title = self.query_one("#issue-title", Input).value.strip()
        label = self.query_one("#issue-label", Input).value.strip() or "task"
        body = self.query_one("#issue-body", TextArea).text.strip()
        if not title:
            self.notify("Title is required.", severity="error")
            return
        self.dismiss({"title": title, "label": label, "body": body})
