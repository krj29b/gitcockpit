"""Namib Night for Textual: blue-black backgrounds, warm sand text, amber accent.

Use it in your app:

    from namib_night import use_namib_night

    class MyApp(App):
        def on_mount(self) -> None:
            use_namib_night(self)

Textual draws the active-tab underline in the selected-row colour. For an amber
one, add this to your app's CSS:

    Underline > .underline--bar { color: $primary; }

Preview it:  python namib_night.py
"""

from __future__ import annotations

import contextlib
from typing import ClassVar

from rich.style import Style
from rich.terminal_theme import TerminalTheme
from textual.app import App
from textual.theme import Theme
from textual.widgets.text_area import TextAreaTheme

NAMIB_NIGHT = Theme(
    name="namib-night",
    dark=True,
    primary="#faaa49",  # amber
    secondary="#6da9eb",  # blue
    accent="#74cbd4",  # cyan
    success="#7ccd93",
    warning="#f0bf61",
    error="#f46f68",
    foreground="#e2d9cb",  # sand
    background="#0a111a",
    surface="#161e2a",
    panel="#1e2836",
    variables={
        # Darker shades: stay blue-black instead of collapsing to pure black
        "background-darken-1": "#080d16",
        "background-darken-2": "#060a11",
        "background-darken-3": "#04070c",
        # Text ("auto" picks light or dark to suit what is behind it)
        "text-muted": "auto 65%",
        "text-disabled": "auto 50%",
        "foreground-muted": "#959faf",
        "foreground-disabled": "#758194",
        # Borders: amber on focus, quiet slate otherwise
        "border": "#faaa49",
        "border-blurred": "#273140",
        # Selected rows in lists, tables and trees
        "block-cursor-foreground": "#f9f5eb",
        "block-cursor-background": "#34496a",
        "block-cursor-text-style": "bold",
        "block-cursor-blurred-foreground": "#e2d9cb",
        "block-cursor-blurred-background": "#1e2836",
        "block-hover-background": "#1e2836",
        # Inputs and mouse selection
        "input-cursor-background": "#faaa49",
        "input-cursor-foreground": "#0a111a",
        "input-selection-background": "#34496a",
        "screen-selection-background": "#34496a",
        # Buttons: dark text on the coloured variants
        "button-color-foreground": "#1b0e04",
        "button-foreground": "#ebe4d8",
        # Footer
        "footer-background": "#0e151f",
        "footer-foreground": "#beb6a9",
        "footer-description-foreground": "#beb6a9",
        "footer-key-foreground": "#faaa49",
        # Scrollbars
        "scrollbar": "#273549",
        "scrollbar-hover": "#3b4c66",
        "scrollbar-active": "#faaa49",
        "scrollbar-background": "#0e151f",
        "scrollbar-corner-color": "#0e151f",
        # Links
        "link-color": "#92c6fc",
        "link-color-hover": "#1b0e04",
        "link-background-hover": "#faaa49",
        # Markdown headings
        "markdown-h1-color": "#faaa49",
        "markdown-h2-color": "#ffc576",
        "markdown-h3-color": "#92c6fc",
    },
)


def _rgb(*colors: str) -> list[tuple[int, int, int]]:
    return [(int(c[1:3], 16), int(c[3:5], 16), int(c[5:7], 16)) for c in colors]


# The 16 terminal colours, for Rich/ANSI output shown inside the app.
NAMIB_NIGHT_ANSI = TerminalTheme(
    _rgb("#0a111a")[0],
    _rgb("#e2d9cb")[0],
    _rgb(
        "#252e3c",
        "#f46f68",
        "#7ccd93",
        "#f0bf61",
        "#6da9eb",
        "#c993da",
        "#74cbd4",
        "#cfc6b8",
    ),
    _rgb(
        "#758194",
        "#fe9789",
        "#93e8a5",
        "#feda81",
        "#92c6fc",
        "#e3b3f2",
        "#96e8ec",
        "#f9f5eb",
    ),
)

# Syntax colours for TextArea (needs: pip install "textual[syntax]").
NAMIB_NIGHT_TEXT_AREA = TextAreaTheme(
    name="namib-night",
    base_style=Style(color="#e2d9cb", bgcolor="#0e151f"),
    gutter_style=Style(color="#758194", bgcolor="#0e151f"),
    cursor_style=Style(color="#0a111a", bgcolor="#faaa49"),
    cursor_line_style=Style(bgcolor="#161e2a"),
    cursor_line_gutter_style=Style(color="#faaa49", bgcolor="#161e2a"),
    bracket_matching_style=Style(bgcolor="#3b4c66", bold=True),
    selection_style=Style(bgcolor="#34496a"),
    syntax_styles={
        name: Style.parse(style)
        for style, names in {
            "italic #758194": "comment",
            "#7ccd93": "string string.documentation css.property",
            "#96e8ec": "string.special escape regex.punctuation.bracket regex.operator",
            "#c993da": "keyword keyword.function keyword.return keyword.operator "
            "conditional repeat exception include",
            "#f0bf61": "number float boolean constant.builtin json.null",
            "#6da9eb": "function function.call method method.call",
            "#74cbd4": "type type.class type.builtin class constructor tag json.label "
            "yaml.field toml.type",
            "#fe9789": "variable.builtin constant",
            "#beb6a9": "operator punctuation.bracket punctuation.delimiter",
            "bold #faaa49": "heading heading.marker",
            "bold": "bold",
            "italic": "italic",
            "underline #92c6fc": "link.uri link.label",
            "#93e8a5": "inline_code",
        }.items()
        for name in names.split()
    },
)


def use_namib_night(app: App) -> None:
    """Register and activate the theme, including its 16 ANSI colours."""
    app.register_theme(NAMIB_NIGHT)
    app.ansi_theme_dark = NAMIB_NIGHT_ANSI
    app.theme = NAMIB_NIGHT.name


def _demo() -> App:
    from rich.text import Text
    from textual.app import ComposeResult
    from textual.containers import Horizontal, Vertical
    from textual.widgets import (
        Button,
        Checkbox,
        DataTable,
        Footer,
        Header,
        Input,
        ProgressBar,
        RichLog,
        Switch,
        TabbedContent,
        TabPane,
        TextArea,
    )

    class Demo(App):
        TITLE = "Namib Night"
        BINDINGS: ClassVar = [
            ("q", "quit", "Quit"),
            ("r", "refresh", "Refresh"),
            ("/", "search", "Search"),
        ]
        CSS = """
        #side { width: 36; padding: 1 2; background: $background-darken-1; border-right: solid $border-blurred; }
        #side > * { margin-bottom: 1; }
        #main { padding: 1 2; }
        #buttons { height: 3; margin: 1 0; }
        #buttons Button { margin-right: 1; min-width: 12; }
        DataTable { height: 8; }
        TabbedContent { height: 1fr; }
        Underline > .underline--bar { color: $primary; }
        RichLog { background: $background; }
        """

        def compose(self) -> ComposeResult:
            yield Header()
            with Horizontal():
                with Vertical(id="side"):
                    yield Input(placeholder="Search hosts")
                    yield Input("edge-01")
                    yield Checkbox("Forward agent", value=True)
                    yield Checkbox("Compression")
                    yield Switch(value=True)
                    yield ProgressBar(total=100, show_eta=False)
                with Vertical(id="main"):
                    yield DataTable(cursor_type="row")
                    with Horizontal(id="buttons"):
                        yield Button("Connect", variant="primary")
                        yield Button("Start", variant="success")
                        yield Button("Pause", variant="warning")
                        yield Button("Delete", variant="error")
                        yield Button("Cancel")
                    with TabbedContent():
                        with TabPane("Code"):
                            area = TextArea(CODE, show_line_numbers=True, read_only=True)
                            area.register_theme(NAMIB_NIGHT_TEXT_AREA)
                            area.theme = "namib-night"
                            with contextlib.suppress(Exception):  # textual[syntax] may be missing
                                area.language = "python"
                            yield area
                        with TabPane("Log"):
                            yield RichLog()
            yield Footer()

        def on_mount(self) -> None:
            use_namib_night(self)
            table = self.query_one(DataTable)
            table.add_columns("Host", "Address", "Status", "Load")
            for host, addr, color, status, load in (
                ("edge-01", "10.0.4.11", "green", "online", "0.42"),
                ("edge-02", "10.0.4.12", "green", "online", "0.38"),
                ("db-primary", "10.0.8.2", "yellow", "degraded", "3.91"),
                ("staging", "10.0.9.5", "red", "offline", "-"),
            ):
                table.add_row(host, addr, Text(status, style=color), load)
            table.focus()
            self.query_one(ProgressBar).advance(64)
            log = self.query_one(RichLog)
            for line in (
                "[bright_black]09:41:07[/] [green]INFO [/] listening on [cyan]0.0.0.0:8080[/]",
                "[bright_black]09:41:09[/] [yellow]WARN [/] slow query [magenta]842ms[/]",
                "[bright_black]09:41:12[/] [bold bright_red]ERROR[/] upstream refused connection",
            ):
                log.write(Text.from_markup(line))
            log.write(Text.assemble(*[("   ", f"on color({i})") for i in range(16)]))

        def action_refresh(self) -> None:
            self.notify("Hosts refreshed", title="Namib Night")

        def action_search(self) -> None:
            self.query_one(Input).focus()

    CODE = '''\
class Host:
    """A server we can reach."""

    def connect(self, retries: int = 3) -> bool:
        # retry with backoff
        for attempt in range(retries):
            if self.ping(timeout=2.5):
                return True
        raise ConnectionError(f"{self.name} is down")
'''
    return Demo()


if __name__ == "__main__":
    _demo().run()
