from typing import Optional, Sequence, Union
from textual import on
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal
from textual.containers import Vertical
from textual.containers import VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Button
from textual.widgets import Checkbox
from textual.widgets import Input
from textual.widgets import Label
from textual.widgets import Markdown
from textual.widgets import OptionList
from textual.widgets import TextArea
from textual.widgets.option_list import Option, OptionDoesNotExist
from rich.text import Text

from must_tui.csv_export import FULL_RANGE_WARNING
from must_tui.plugins import PluginInfo
from must_tui.datetimes import TimeRange, format_datetime


class ErrorDialog(ModalScreen[bool]):
    BINDINGS = [Binding("escape", "dismiss(False)", "", show=False)]

    def __init__(
        self,
        title: Optional[str] = None,
        error_message: Optional[str] = None,
        ok_label: Optional[str] = "OK",
        cancel_label: Optional[str] = "Cancel",
        quit_on_ok: bool = False,
    ) -> None:
        super().__init__()
        self._title = title or "Error"
        self._error_message = error_message or "An unexpected error has occurred."
        self._ok_label = ok_label
        self._cancel_label = cancel_label
        self._quit_on_ok = quit_on_ok

    def compose(self) -> ComposeResult:
        with Vertical():
            yield Label(self._title)
            yield Label(self._error_message, id="lbl-error-message")
            with Horizontal():
                yield Button(self._ok_label, variant="primary", id="btn-dialog-ok")
                yield Button(self._cancel_label, id="btn-dialog-cancel")

    @on(Button.Pressed)
    def on_button_pressed(self, event: Button.Pressed) -> None:
        """React to button press."""

        if event.button.id == "btn-dialog-ok":
            if self._quit_on_ok:
                self.app.exit()
            self.dismiss(True)
            # self.app.query_one("#console-log", ConsoleOutput).write_log_info("You pressed YES...")
        else:
            self.dismiss(False)
            # self.app.query_one("#console-log", ConsoleOutput).write_log_info("You pressed NO...")


class WarningDialog(ModalScreen[bool]):
    BINDINGS = [Binding("escape", "dismiss(False)", "", show=False)]

    def __init__(
        self,
        title: Optional[str] = None,
        warning_message: Optional[str] = None,
        ok_label: Optional[str] = "OK",
    ) -> None:
        super().__init__()
        self._title = title or "Warning"
        self._warning_message = warning_message or "An unexpected warning has occurred."
        self._ok_label = ok_label

    def compose(self) -> ComposeResult:
        with Vertical():
            yield Label(self._title)
            yield Label(self._warning_message, id="lbl-warning-message")
            with Horizontal():
                yield Button(self._ok_label, variant="primary", id="btn-dialog-ok")

    @on(Button.Pressed)
    def on_button_pressed(self, event: Button.Pressed) -> None:
        """React to button press."""

        if event.button.id == "btn-dialog-ok":
            self.dismiss(False)
            # self.app.query_one("#console-log", ConsoleOutput).write_log_info("You pressed OK...")


class HelpDialog(ModalScreen[None]):
    """Scrollable Markdown help/keyboard-shortcuts popup. Dismissed by the Close button or Escape."""

    BINDINGS = [Binding("escape", "dismiss", "", show=False)]

    def __init__(self, markdown: str) -> None:
        super().__init__()
        self._markdown = markdown

    def compose(self) -> ComposeResult:
        with Vertical():
            with VerticalScroll():
                yield Markdown(self._markdown)
            yield Button("Close", variant="primary", id="btn-dialog-close")

    @on(Button.Pressed, "#btn-dialog-close")
    def on_close_pressed(self) -> None:
        self.dismiss(None)


class MibInfoDialog(HelpDialog):
    """The MIB info popup (F9): the Markdown from `mib_source.mib_info_markdown()`, in a wider box than the help."""


class PluginMarkdownDialog(HelpDialog):
    """Markdown text from a plugin command (`CommandContext.show_markdown()`), in the same wide box as the MIB info."""


YAxisRangeResult = Union[tuple, str, None]
"""The dialog's result: an explicit `(ymin, ymax)`, the string `"auto"`, or `None` for cancelled."""


class YAxisRangeDialog(ModalScreen[YAxisRangeResult]):
    """Prompts for an explicit Y-axis range, or to go back to auto-scaling. Escape cancels (result `None`)."""

    BINDINGS = [Binding("escape", "dismiss(None)", "", show=False)]

    def __init__(self, default_range: Optional[tuple] = None) -> None:
        super().__init__()
        self._default_min = "" if default_range is None else str(default_range[0])
        self._default_max = "" if default_range is None else str(default_range[1])

    def compose(self) -> ComposeResult:
        with Vertical():
            yield Label("Y-Axis Range")
            with Horizontal():
                yield Label("Min:")
                yield Input(self._default_min, id="inp-y-min")
            with Horizontal():
                yield Label("Max:")
                yield Input(self._default_max, id="inp-y-max")
            yield Label("", id="lbl-y-range-error")
            with Horizontal():
                yield Button("Apply", variant="primary", id="btn-dialog-apply")
                yield Button("Auto", id="btn-dialog-auto")
                yield Button("Cancel", id="btn-dialog-cancel")

    @on(Button.Pressed, "#btn-dialog-apply")
    def on_apply_pressed(self) -> None:
        min_input = self.query_one("#inp-y-min", Input)
        max_input = self.query_one("#inp-y-max", Input)
        error_label = self.query_one("#lbl-y-range-error", Label)

        try:
            ymin = float(min_input.value)
            ymax = float(max_input.value)
        except ValueError:
            error_label.update("Enter a numeric value for both Min and Max.")
            return

        if not ymin < ymax:
            error_label.update("Min must be less than Max.")
            return

        self.dismiss((ymin, ymax))

    @on(Button.Pressed, "#btn-dialog-auto")
    def on_auto_pressed(self) -> None:
        self.dismiss("auto")

    @on(Button.Pressed, "#btn-dialog-cancel")
    def on_cancel_pressed(self) -> None:
        self.dismiss(None)


def format_time_range(time_range: TimeRange) -> str:
    return f"{format_datetime(time_range.start)} → {format_datetime(time_range.end)}"


class TimeRangeDialog(ModalScreen[Optional[TimeRange]]):
    """Pick a time range from presets, the selected parameter's data range, or recently used ranges.

    Selecting an entry (Enter or click) dismisses with its `TimeRange`; Escape or Cancel dismisses with `None`.
    """

    BINDINGS = [Binding("escape", "dismiss(None)", "", show=False)]

    LABEL_WIDTH = 22
    """Width of the name column in front of each range, so the ranges line up."""

    def __init__(
        self,
        current: TimeRange,
        presets: list[tuple[str, TimeRange]],
        data_range: Union[TimeRange, str],
        recent: list[TimeRange],
        data_presets: Sequence[tuple[str, TimeRange]] = (),
    ) -> None:
        """
        Args:
            current: the time range in effect now, shown for reference.
            presets: named ranges, e.g. from `time_ranges.time_range_presets()`.
            data_range: the selected parameter's data range, or why it's not available (shown, not selectable).
            recent: recently applied ranges, most recent first; `current` is left out of this list.
            data_presets: named ranges ending at the parameter's last sample, e.g. from
                `time_ranges.data_range_presets()`; shown after the data range, only when it is available.
        """

        super().__init__()
        self._current = current
        self._ranges: dict[str, TimeRange] = {}
        self._options: list[Optional[Option]] = []

        for index, (label, time_range) in enumerate(presets):
            self._add_option(f"preset-{index}", label, time_range)

        self._options.append(None)
        if isinstance(data_range, TimeRange):
            self._add_option("data-range", "Parameter data range", data_range)
            for index, (label, time_range) in enumerate(data_presets):
                self._add_option(f"data-preset-{index}", label, time_range)
        else:
            self._options.append(Option(f"{'Parameter data range':<{self.LABEL_WIDTH}}{data_range}", disabled=True))

        recent = [time_range for time_range in recent if time_range != current]
        if recent:
            self._options.append(None)
            for index, time_range in enumerate(recent):
                self._add_option(f"recent-{index}", "Recent" if index == 0 else "", time_range)

    def _add_option(self, option_id: str, label: str, time_range: TimeRange) -> None:
        self._ranges[option_id] = time_range
        self._options.append(Option(f"{label:<{self.LABEL_WIDTH}}{format_time_range(time_range)}", id=option_id))

    def compose(self) -> ComposeResult:
        with Vertical():
            yield Label("Time Range")
            yield Label(f"Current: {format_time_range(self._current)}", id="lbl-time-range-current")
            yield OptionList(*self._options, markup=False, id="opt-time-ranges")
            with Horizontal():
                yield Button("Cancel", id="btn-dialog-cancel")

    @on(OptionList.OptionSelected, "#opt-time-ranges")
    def on_option_selected(self, event: OptionList.OptionSelected) -> None:
        event.stop()
        time_range = self._ranges.get(event.option.id or "")
        if time_range is not None:
            self.dismiss(time_range)

    @on(Button.Pressed, "#btn-dialog-cancel")
    def on_cancel_pressed(self) -> None:
        self.dismiss(None)


NO_PLUGIN_ID = "no-plugin"
"""The option id of "No plugin" in `PluginDialog`."""


class PluginDialog(ModalScreen[Optional[str]]):
    """The installed plugins (F10); picking one makes it the active plugin for this session.

    Dismisses with the chosen plugin's name, `""` for "No plugin", or `None` when cancelled (Escape or Cancel).
    """

    BINDINGS = [Binding("escape", "dismiss(None)", "", show=False)]

    def __init__(
        self,
        plugins: Sequence[PluginInfo],
        active: Optional[str],
        mission: str,
        configured: Optional[str] = None,
        error: Optional[str] = None,
    ) -> None:
        """`active` is the entry-point name of the plugin in use, `configured` the one from the config (or env)."""

        super().__init__()
        self._plugins = list(plugins)
        self._active = active
        self._mission = mission
        self._configured = configured
        self._error = error

    @staticmethod
    def _option(option_id: str, name: str, details: str, is_active: bool) -> Option:
        """One plugin: its name (bold when active, with "(active)"), and where it comes from, dimmed, below it."""

        prompt = Text(name, style="bold" if is_active else "")
        if is_active:
            prompt.append("  (active)")
        if details:
            prompt.append(f"\n  {details}", style="dim")
        return Option(prompt, id=option_id)

    def _options(self) -> list[Option]:
        options = [self._option(NO_PLUGIN_ID, "No plugin", "", self._active is None)]
        for info in self._plugins:
            details = info.entry_point + (f" · {info.distribution}" if info.distribution else "")
            options.append(self._option(f"plugin-{info.name}", info.name, details, info.name == self._active))
        return options

    def on_mount(self) -> None:
        option_list = self.query_one("#opt-plugins", OptionList)
        active_id = f"plugin-{self._active}" if self._active else NO_PLUGIN_ID
        try:
            option_list.highlighted = option_list.get_option_index(active_id)
        except OptionDoesNotExist:
            pass
        option_list.focus()

    def compose(self) -> ComposeResult:
        options = self._options()
        configured = f"'{self._configured}'" if self._configured else "none"
        with Vertical():
            yield Label("Plugins")
            yield Label(f"Mission {self._mission}, configured plugin: {configured}", id="lbl-plugins-configured")
            if self._error:
                yield Label(self._error, id="lbl-plugins-error", markup=False)
            yield OptionList(*options, markup=False, id="opt-plugins")
            yield Label(
                "A plugin chosen here is used until must-tui stops. To keep it, set \"plugin\" in the mission of "
                "the config file (or MUST_TUI_PLUGIN).",
                id="lbl-plugins-hint",
                markup=False,
            )
            with Horizontal():
                yield Button("Cancel", id="btn-dialog-cancel")

    @on(OptionList.OptionSelected, "#opt-plugins")
    def on_option_selected(self, event: OptionList.OptionSelected) -> None:
        event.stop()  # the app handles OptionSelected of its parameter list
        option_id = event.option.id or ""
        if option_id == NO_PLUGIN_ID:
            self.dismiss("")
        elif option_id.startswith("plugin-"):
            self.dismiss(option_id.removeprefix("plugin-"))

    @on(Button.Pressed, "#btn-dialog-cancel")
    def on_cancel_pressed(self) -> None:
        self.dismiss(None)


class SaveDataDialog(ModalScreen[Optional[tuple]]):
    """Save the plotted data as CSV: the samples fetched for the plot (default), or, ticked, each parameter's full
    data range fetched from MUST again (with a warning). Result: `(path, full_range)`, or `None` (cancelled)."""

    BINDINGS = [Binding("escape", "dismiss(None)", "", show=False)]

    def __init__(self, default_path: str, samples: int, parameters: int, can_fetch: bool) -> None:
        super().__init__()
        self._default_path = default_path
        self._what = (
            f"Saves the {samples:,} samples of the {parameters} plotted parameter(s) fetched for the plot (also the "
            "ones outside the time range shown): one row per sample, time (UTC), parameter, value."
        )
        self._can_fetch = can_fetch

    def compose(self) -> ComposeResult:
        with Vertical():
            yield Label("Save plot data as CSV", id="lbl-save-title")
            yield Input(self._default_path, id="inp-save-path")
            yield Label(self._what, id="lbl-save-what")
            yield Checkbox(
                "Fetch the full data range from MUST instead"
                + ("" if self._can_fetch else " (not connected to MUST)"),
                id="chk-save-full-range",
                disabled=not self._can_fetch,
            )
            yield Label(FULL_RANGE_WARNING, id="lbl-save-warning")
            yield Label("", id="lbl-save-error")
            with Horizontal():
                yield Button("Save", variant="primary", id="btn-dialog-save")
                yield Button("Cancel", id="btn-dialog-cancel")

    def on_mount(self) -> None:
        self.query_one("#lbl-save-warning", Label).display = False

    @on(Checkbox.Changed, "#chk-save-full-range")
    def on_full_range_changed(self, event: Checkbox.Changed) -> None:
        self.query_one("#lbl-save-warning", Label).display = event.value

    @on(Input.Submitted, "#inp-save-path")
    @on(Button.Pressed, "#btn-dialog-save")
    def on_save(self) -> None:
        path = self.query_one("#inp-save-path", Input).value.strip()
        if not path:
            self.query_one("#lbl-save-error", Label).update("Enter a file name.")
            return
        self.dismiss((path, self.query_one("#chk-save-full-range", Checkbox).value))

    @on(Button.Pressed, "#btn-dialog-cancel")
    def on_cancel(self) -> None:
        self.dismiss(None)


class TextDialog(ModalScreen[Optional[str]]):
    """Ask for a text: a name (one line; `choices` lists existing ones to pick from, Enter on one takes it), or
    with `multiline` a list (e.g. parameter names). Result: the text, or `None` (cancelled)."""

    BINDINGS = [Binding("escape", "dismiss(None)", "", show=False)]

    def __init__(self, title: str, label: str, text: str = "", choices: Sequence[str] = (), multiline: bool = False,
                 ok_label: str = "OK") -> None:
        super().__init__()
        self._title, self._label, self._text = title, label, text
        self._choices, self._multiline, self._ok_label = list(choices), multiline, ok_label

    def compose(self) -> ComposeResult:
        with Vertical():
            yield Label(self._title, id="lbl-text-title")
            yield Label(self._label, id="lbl-text-label")
            if self._multiline:
                yield TextArea(self._text, id="txt-text", soft_wrap=True)
            else:
                yield Input(self._text, id="inp-text")
                if self._choices:
                    yield OptionList(*self._choices, id="opt-text-choices")
            yield Label("", id="lbl-text-error")
            with Horizontal():
                yield Button(self._ok_label, variant="primary", id="btn-dialog-ok")
                yield Button("Cancel", id="btn-dialog-cancel")

    def on_mount(self) -> None:
        self.query_one("#txt-text" if self._multiline else "#inp-text").focus()

    @on(OptionList.OptionSelected, "#opt-text-choices")
    def on_choice(self, event: OptionList.OptionSelected) -> None:
        event.stop()  # the app handles OptionSelected of its parameter lists
        self.dismiss(str(event.option.prompt))

    @on(Input.Submitted, "#inp-text")
    @on(Button.Pressed, "#btn-dialog-ok")
    def on_ok(self) -> None:
        if self._multiline:
            text = self.query_one("#txt-text", TextArea).text
        else:
            text = self.query_one("#inp-text", Input).value
        if not text.strip():
            self.query_one("#lbl-text-error", Label).update("Enter some text, or Cancel.")
            return
        self.dismiss(text)

    @on(Button.Pressed, "#btn-dialog-cancel")
    def on_cancel(self) -> None:
        self.dismiss(None)
