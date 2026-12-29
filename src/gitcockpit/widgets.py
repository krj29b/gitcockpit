"""Shared layout widgets."""

from __future__ import annotations

from typing import TYPE_CHECKING

from textual.containers import Container
from textual.geometry import Region, Size
from textual.layouts.horizontal import HorizontalLayout
from textual.widgets import Button

if TYPE_CHECKING:
    from textual.layout import ArrangeResult, Layout, WidgetPlacement
    from textual.widget import Widget


class FlowLayout(HorizontalLayout):
    """Horizontal layout that starts a new row when the next child does not fit."""

    name = "flow"

    def arrange(
        self, parent: Widget, children: list[Widget], size: Size, greedy: bool = True
    ) -> ArrangeResult:
        placements: list[WidgetPlacement] = []
        x = y = row_height = 0
        for placement in super().arrange(parent, children, size, greedy):
            _, _, width, height = placement.region
            if x and x + width > size.width:
                x, y, row_height = 0, y + row_height, 0
            placements.append(placement._replace(region=Region(x, y, width, height)))
            x += width + placement.margin.right
            row_height = max(row_height, height)
        return placements


class Toolbar(Container):
    """Row of one-line buttons that wraps instead of clipping."""

    DEFAULT_CSS = """
    Toolbar {
        height: auto;
        padding: 0 1;
        background: $surface-darken-1;
    }
    Toolbar Button {
        min-width: 0;
        margin-right: 1;
    }
    Toolbar Static {
        width: auto;
    }
    """

    _flow = FlowLayout()

    @property
    def layout(self) -> Layout:
        # Styles only accept Textual's built-in layouts, by name.
        return self._flow

    def on_mount(self) -> None:
        for button in self.query(Button):
            button.compact = True
