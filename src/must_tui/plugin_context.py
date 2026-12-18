"""What a plugin command gets to work with: `CommandContext`, a small, stable view of the app.

A command (see `MustTuiPlugin.commands` in `must_tui.plugins`) is called with a `CommandContext`. A plain function
runs on a worker thread, so a slow command doesn't freeze the UI; the context's methods hand their work to the UI
thread themselves, so a command can call them from either. An `async` command runs on the event loop.

`select_parameter()`, `select_group()` and `set_time_range()` change the main screen: they raise `RuntimeError` while
a dialog is open, e.g. the one of `show_markdown()`, so call that last.

Only what is documented here is part of the plugin API; don't reach into the app itself.

The same commands run in the TUI (`MUSTApp`) and the GUI (`gui.window.MainWindow`): both offer what this class
uses of them, `profile`, `catalog` (a `ParameterCatalog`), `plot_model`, `time_range`, `selected_parameter`,
`notify()`, `show_plugin_markdown()`, `select_parameter()`, `select_group()`, `set_time_range_from_plugin()` and
`call_from_thread()` (run a function on the UI thread from another thread, return its result).
"""

from __future__ import annotations

import threading
from typing import Any, Callable

from must_tui.datetimes import TimeRange


class CommandContext:
    """The app, as a plugin command sees it."""

    def __init__(self, app: Any, plugin_name: str) -> None:
        self._app = app
        self._ui_thread = threading.get_ident()  # created by the app, on its own thread
        self.plugin_name = plugin_name
        """The name of the plugin the command belongs to."""

    def _on_ui(self, function: Callable[..., Any], *args: Any) -> Any:
        """Run `function(*args)` on the UI thread (directly when already there) and return its result."""

        if threading.get_ident() == self._ui_thread:
            return function(*args)
        return self._app.call_from_thread(function, *args)

    # --- what the app shows ---------------------------------------------------------------------------------------

    @property
    def profile(self):
        """The mission profile (`must_tui.profile.MissionProfile`): name, data provider, MIB sources, plugin."""
        return self._app.profile

    @property
    def catalog(self) -> dict[str, dict]:
        """The parameters MUST knows: MIB name → MUST metadata. Don't change it."""
        return self._app.catalog.parameters

    @property
    def mib(self) -> dict[str, dict]:
        """The loaded PCF: MIB name → PCF fields (see `must_tui.mib.read_pcf`). Don't change it."""
        return self._app.catalog.mib

    @property
    def groups(self) -> dict[str, frozenset[str]]:
        """The parameter groups (name → MIB names): the user's own first, then the plugin's, in their order; empty
        without groups."""
        return dict(self._app.catalog.groups)

    @property
    def group(self) -> str | None:
        """The selected parameter group, or `None` for all parameters."""
        return self._app.catalog.group

    @property
    def selected_parameter(self) -> str | None:
        """The MIB name of the parameter last picked in the list (or by `select_parameter()`), or `None`."""
        return self._app.selected_parameter

    @property
    def plotted_parameters(self) -> list[str]:
        """The MIB names of the plotted parameters, in plot order, each once."""
        return self._app.plot_model.names()

    @property
    def time_range(self) -> TimeRange:
        """The time range of the plot (`start`/`end`: naive `datetime`s in UTC)."""
        return self._app.time_range

    # --- what a command can do ------------------------------------------------------------------------------------

    def notify(self, message: str, severity: str = "information", title: str | None = None) -> None:
        """Show a notification; `severity` is `information`, `warning` or `error`."""
        self._on_ui(lambda: self._app.notify(message, title=title or self.plugin_name, severity=severity))

    def show_markdown(self, title: str, markdown: str) -> None:
        """Show Markdown text in a dialog (closed with Escape or its Close button)."""
        self._on_ui(self._app.show_plugin_markdown, title, markdown)

    def select_parameter(self, mib_name: str) -> None:
        """Pick a parameter, as when it's picked in the list: show its MIB info and metadata, and plot it."""
        self._on_ui(self._app.select_parameter, mib_name)

    def select_group(self, name: str | None) -> None:
        """Select a parameter group (`None`: all parameters). Raises `ValueError` for a group that doesn't exist."""
        self._on_ui(self._app.select_group, name)

    def set_time_range(self, start, end) -> None:
        """Set the plot's time range (naive `datetime`s in UTC) and fetch the plotted parameters for it.

        Raises `ValueError` when `start` isn't before `end`.
        """
        self._on_ui(self._app.set_time_range_from_plugin, TimeRange(start, end))
