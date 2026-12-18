import asyncio
import bisect
import contextlib
import dataclasses
import datetime
import functools
import importlib.resources
import inspect
import re
from itertools import cycle
from pathlib import Path
from typing import Any, Iterable, cast

from egse.env import bool_env
from rich.cells import cell_len
from textual import log, on, work
from textual.app import App, ComposeResult, SystemCommand
from textual.binding import Binding
from textual.css.query import NoMatches
from textual.containers import Horizontal, Vertical
from textual.message import Message
from textual.notifications import SeverityLevel
from textual.reactive import var
from textual.screen import Screen
from textual.events import MouseScrollDown, MouseScrollUp, MouseDown, MouseUp, MouseMove
from textual.widgets import Button, Checkbox, DataTable, Footer, Header, Input, OptionList, Select, Static
from textual.widgets.option_list import Option, OptionDoesNotExist
from textual.worker import WorkerCancelled, WorkerFailed
from textual_plotext import PlotextPlot as PlotWidget
# plotext is not a direct dependency: it is the plotting engine textual-plotext (a dependency) wraps. Used
# directly for colorize(): textual_plotext.Plot.colorize() forwards to it with the wrong keyword and always
# raises TypeError.
import plotext

from must_tui.dialogs import (
    TextDialog,
    ErrorDialog,
    HelpDialog,
    MibInfoDialog,
    PluginDialog,
    PluginMarkdownDialog,
    SaveDataDialog,
    TimeRangeDialog,
    WarningDialog,
    YAxisRangeDialog,
)
from must_tui.matplotlib_bridge import MatplotlibPlotter, can_open_matplotlib_window
from must_tui.mib_source import MibLoadResult, format_mib_status, load_mib_async, mib_info_markdown
from must_tui.parameter_cache import format_cache_age, get_parameter_cache_updated_at  # noqa: F401 -- also from here
from must_tui.plugin_context import CommandContext
from must_tui.series import (
    DerivedParameter,
    FetchResult,
    derived_parameter_metadata,
    derived_parameters_from_plugin,
)
from must_tui.plugins import (
    LoadedPlugin,
    PluginCommand,
    activate_plugin,
    check_command_keys,
    commands_from_plugin,
    installed_plugins,
    parameter_groups_from_plugin,
)
from must_tui.catalog import ParameterCatalog
from must_tui.plot_model import MAX_PLOT_MATCHES, PLOT_MATCHES_CONFIRM  # noqa: F401 (module globals, patched by tests)
from must_tui.plot_model import PlotModel, merge_reload, plot_summary, reload_outcome
from must_tui.csv_export import default_file_name, export_data, fetch_full_ranges, save_summary, write_csv
from must_tui.fetching import MAX_PARALLEL_FETCHES, Fetcher  # noqa: F401 -- also imported from here
from must_tui.profile import MissionProfile, load_profile
from must_tui.startup_plot import StartupPlot
from must_tui.datetimes import TimeRange, format_datetime, naive_utc, utc_timestamp
from must_tui.time_range_input import TimeRangeInput
from must_tui.parameter_metadata import PARAMETER_METADATA_FIELDS, parameter_data_range  # noqa: F401 -- also from here
from must_tui.parameter_metadata import metadata_for_provider
from must_tui.plotting import MAX_PLOT_POINTS, downsample_min_max  # noqa: F401 -- also imported from here
from must_tui.search import (  # noqa: F401 -- also imported from here by tests and older code
    FUZZY_MIN_SCORE,
    MAX_FUZZY_MATCHES,
    SEARCH_CHUNK_SIZE,
    SearchFields,
    match_options,
)
from must_tui.user_groups import UserGroups, user_groups_path
from must_tui.time_ranges import (
    add_recent_time_range,
    data_range_presets,
    default_time_range,
    get_time_range_history_path,
    load_recent_time_ranges,
    pan_time_range,
    save_recent_time_ranges,
    time_range_presets,
    zoom_time_range,
)

# from textual_plot import HiResMode, PlotWidget
# from egse.system import title_to_kebab
from must_tui.must import (
    MustContext,
    get_parameter_metadata,
    load_parameter_catalog_async,
    login,
    reset_parameter_cache,
)

PARAMETER_INFO_FIELDS = """
    description description_2 pid unit decim ptc pfc width valid related categ natur
    curtx inter uscon parval subsys valpar sptype corr obtid darc endian
""".split()
"""The names of the fields in the pcf.dat file of the MIB. Used to display parameter info."""

PLOTTED_SAMPLES_FIELD = "plotted-samples"
"""Row key for the (locally computed, not server-provided) sample count shown in `ParameterMetadata`."""


VERBOSE_DEBUG = bool_env("VERBOSE_DEBUG", False)

MAX_VISIBLE_OPTIONS = 500
"""Maximum number of parameters shown in the option list. Refilling the list with all ~70k parameters takes seconds."""

SHOW_ALL_MATCHES_ID = "__show_all_matches__"
"""Option id of the selectable hint shown when matches are truncated; selecting it loads the full match list."""

PARAMETER_CACHE_MAX_AGE = datetime.timedelta(days=1)
"""The parameter catalog is re-downloaded at startup only when the cache is older than this. Press 'r' to force it."""


HELP_KEYBINDINGS_PLACEHOLDER = "<!-- KEYBINDINGS -->"
"""Marker in the bundled help.md replaced with a table generated from MUSTApp.BINDINGS.

Keeping the table generated (rather than hand-written in help.md) means it can't drift from the actual
bindings: there is exactly one place (MUSTApp.BINDINGS) that defines what a key does.
"""

HELP_PLOT_KEYBINDINGS_PLACEHOLDER = "<!-- PLOT_KEYBINDINGS -->"
"""Marker in the bundled help.md replaced with a table generated from TimeRangePlotter.BINDINGS (focused plot)."""

HELP_PLUGIN_COMMANDS_PLACEHOLDER = "<!-- PLUGIN_COMMANDS -->"
"""Marker in the bundled help.md replaced with the active plugin's commands (`plugin_commands_markdown()`)."""

_KEY_NAMES = {"plus": "+", "minus": "-", "equals_sign": "=", "left": "←", "right": "→", "up": "↑", "down": "↓"}
"""Display names for Textual key ids that aren't readable as-is."""


def format_binding_key(key: str) -> str:
    """Render a Binding key id like 'ctrl+q', 'f1' or 'plus,equals_sign' as 'Ctrl+Q' / 'F1' / '+ / =' for display."""

    def format_part(part: str) -> str:
        if part in _KEY_NAMES:
            return _KEY_NAMES[part]
        if part[:1].lower() == "f" and part[1:].isdigit():
            return part.upper()
        return part.capitalize()

    def format_one(single: str) -> str:
        return "+".join(format_part(part) for part in single.strip().split("+"))

    return " / ".join(format_one(single) for single in key.split(","))


def keybindings_markdown_table(bindings: list[Binding]) -> str:
    """Render `bindings` as a Markdown table (key, action), skipping any without a description."""

    rows = [(format_binding_key(binding.key), binding.description) for binding in bindings if binding.description]
    header = "| Key | Action |\n| --- | --- |\n"
    return header + "\n".join(f"| `{key}` | {description} |" for key, description in rows)


def plugin_commands_markdown(plugin_name: str | None, commands: list[PluginCommand]) -> str:
    """The help section for the active plugin's commands (the same list the app binds), or "" without any."""

    if not plugin_name or not commands:
        return ""
    rows = "\n".join(
        f"| {f'`{format_binding_key(command.key)}`' if command.key else '–'} | {command.title} | {command.help} |"
        for command in commands
    )
    return (
        f"### Plugin {plugin_name}\n\n"
        "These commands are also in the command palette (Ctrl+P).\n\n"
        f"| Key | Command | Description |\n| --- | --- | --- |\n{rows}\n"
    )


def load_help_markdown(plugin_name: str | None = None, plugin_commands: list[PluginCommand] | None = None) -> str:
    """Read the bundled help.md, with its keybindings placeholders filled in from MUSTApp.BINDINGS,
    TimeRangePlotter.BINDINGS and the active plugin's commands."""

    help_path = importlib.resources.files("must_tui").joinpath("data/help.md")
    content = help_path.read_text()
    table = keybindings_markdown_table(MUSTApp.BINDINGS)
    plot_table = keybindings_markdown_table(TimeRangePlotter.BINDINGS)
    plugin_section = plugin_commands_markdown(plugin_name, plugin_commands or [])
    return (
        content.replace(HELP_KEYBINDINGS_PLACEHOLDER, table)
        .replace(HELP_PLOT_KEYBINDINGS_PLACEHOLDER, plot_table)
        .replace(HELP_PLUGIN_COMMANDS_PLACEHOLDER, plugin_section)
    )


SEARCH_DEBOUNCE = 0.15
"""Seconds to wait after the last keystroke before searching, so typing a word searches once instead of per key."""

class ParameterSelected(Message):
    """Message sent when a parameter is selected from the option list."""

    def __init__(self, parameter_name: str) -> None:
        super().__init__()
        self.parameter_name = parameter_name


class ParameterMetadata(Static):
    """Widget to display metadata about a selected parameter.

    The metadata information is obtained from the MUST server and consists of:

    - Description: parameter mnemonic
    - Data Type: one of UNSIGNED_SMALL_INT, ...
    - First Sample: 'YYYY-MM-DD HH:MM:SS'
    - Last Sample: 'YYYY-MM-DD HH:MM:SS
    - Subsystem: one of TM, ...
    - Id:
    - Unit:
    - Parameter Type:
    - Name: mib name
    - Provider: name of the data provider

    Also shows `plotted-samples`, the number of data points fetched for the parameter's current plot. This is
    computed locally (not provided by MUST) and is reset to "–" whenever a new parameter is selected.
    """

    def __init__(self) -> None:
        super().__init__()
        self.par_name = ""
        self.metadata: dict = {}
        self.table: DataTable = DataTable()

    async def update_metadata(self, par_name: str, metadata: dict) -> None:
        self.par_name = par_name
        self.metadata = metadata
        log.debug(f"ParameterMetadata={metadata}")
        for idx, (key, value) in enumerate(self.metadata.items()):
            self.table.update_cell(key, "value", str(value), update_width=True)
        self.set_sample_count(None)

        self.table.refresh()

    def set_sample_count(self, count: int | None) -> None:
        """Show how many samples were fetched for the parameter's current plot, or "–" while that's unknown."""

        self.table.update_cell(PLOTTED_SAMPLES_FIELD, "value", "–" if count is None else f"{count:,}")

    def compose(self) -> ComposeResult:
        yield self.table

    def on_mount(self) -> None:
        self.table = self.query_one(DataTable)
        self.table.add_columns(("Field", "field"), ("Value", "value"))
        self.table.zebra_stripes = True
        self.table.cursor_type = "row"
        # self.table.fixed_rows = 1
        for field in PARAMETER_METADATA_FIELDS:
            value = self.metadata.get(field, "N/A")
            if VERBOSE_DEBUG:
                log.debug(f"Adding row: {field}={value}")
            self.table.add_row(field, str(value), key=field)
        self.table.add_row(PLOTTED_SAMPLES_FIELD, "–", key=PLOTTED_SAMPLES_FIELD)


class ParameterInfo(Static):
    """Widget to display information about a selected parameter.

    The information is obtained from the PCF file of the MIB and consists of:

    - description: parameter mnemonic
    - description_2: extended description
    - pid: On-board ID of the telemetry parameter
    - unit: Engineering unit mnemonic
    - ptc: Parameter Type Code
    - pfc: Parameter Format Code
    - width: Bit width of the parameter
    - valid: Validity flag
    - related: Related parameters
    - categ: Category of the parameter
    - natur: Nature of the parameter
    - curtx: Current telemetry index
    - inter: Interpretation
    - uscon: User context
    - decim: Decimation factor
    - parval: Parameter value
    - subsys: Subsystem
    - valpar: Validity parameter
    - sptype: Special type
    - corr: Correlation
    - obtid: On-board telemetry identifier
    - darc: Data archive
    - endian: Endianness
    """

    def __init__(self) -> None:
        super().__init__()
        self.par_name = ""
        self.par_info = {}
        self.table: DataTable = DataTable()

    async def update_info(self, par_name: str, par_info: dict) -> None:
        self.par_name = par_name
        self.par_info = par_info
        log.debug(f"ParameterInfo={par_info}")
        self.table.update_cell("par_name", "value", par_name, update_width=True)
        for idx, field in enumerate(PARAMETER_INFO_FIELDS):
            value = self.par_info.get(field, "N/A")
            if VERBOSE_DEBUG:
                log.debug(f"Updating row {idx}: {field}={value}")
            self.table.update_cell(field, "value", str(value), update_width=True)

        self.table.refresh()

    def compose(self) -> ComposeResult:
        yield self.table

    def on_mount(self) -> None:
        self.table = self.query_one(DataTable)
        self.table.add_columns(("Field", "field"), ("Value", "value"))
        self.table.zebra_stripes = True
        self.table.cursor_type = "row"
        # self.table.fixed_rows = 1
        self.table.add_row("par_name", self.par_name, key="par_name")
        for field in PARAMETER_INFO_FIELDS:
            value = self.par_info.get(field, "N/A")
            if VERBOSE_DEBUG:
                log.debug(f"Adding row: {field}={value}")
            self.table.add_row(field, str(value), key=field)


WHEEL_ZOOM_FACTOR = 1.25
"""Zoom factor per mouse wheel event; smaller than the keys' 2x, since a terminal often sends several per notch."""

NAVIGATION_DEBOUNCE = 0.3
"""Seconds after the last pan/zoom before the new time range is committed: remembered, redrawn and fetched."""

RELOAD_NOTICE_DELAY = 1.0
"""Seconds a reload may take before "Reloading…" is shown; a quicker one only shows its result, one notification."""



PLOT_TIME_TICKS = 5
"""Number of labelled ticks on the TUI plot's time axis, both ends included (plotext's own default count)."""


def time_axis_ticks(
    start: datetime.datetime, end: datetime.datetime, count: int = PLOT_TIME_TICKS
) -> tuple[list[float], list[str]]:
    """Evenly spaced tick positions (UTC POSIX timestamps) from `start` to `end`, and their labels.

    The TUI plot draws its time axis with numbers (`utc_timestamp()`) and these explicit labels instead of
    plotext's own date axis: plotext reads date strings as UTC but writes the tick labels in local time, so its
    labels were off by the local UTC offset (e.g. +2 h in summer in Belgium).
    """

    if count < 2 or not start < end:
        return [utc_timestamp(start)], [format_datetime(start)]

    step = (end - start) / (count - 1)
    times = [start + index * step for index in range(count)]
    return [utc_timestamp(time) for time in times], [format_datetime(time.replace(microsecond=0)) for time in times]

PLOT_COLORS = (
    "blue+", "green+", "red+", "cyan+", "magenta+", "orange+", "gray+", "blue", "green", "red", "cyan", "magenta",
    "orange", "gray",
)
"""Colors cycled across plotted series in the TUI plot; the first five match plotext's own default order.
Deliberately excludes black/white, which can blend into the background. Names must be ones `plotext.colorize()`
accepts (see `plotext._dict.color_codes`); it has no `yellow` or `gold`, unlike plotext's own default sequence.
"""


def series_color(index: int) -> str:
    """The TUI plot color for the series at `index` (its position among all plotted series, duplicates included)."""

    return PLOT_COLORS[index % len(PLOT_COLORS)]


def colored_plot_title(labels: list[str]) -> str:
    """Like `plot_title()`, but each parameter name is colored (ANSI) to match its plotted series.

    For a repeated label, the color of its first occurrence is used, matching the color `replot()` gives that
    series (by `series_color()` on the same index). TUI only: the Matplotlib backend has a real legend and
    keeps the plain `plot_title()`.
    """

    first_index: dict[str, int] = {}
    for index, label in enumerate(labels):
        first_index.setdefault(label, index)

    if not first_index:
        return "Parameter Data Plot"

    colored = [plotext.colorize(label, color=series_color(index)) for label, index in first_index.items()]
    if len(colored) == 1:
        return f"Parameter: {colored[0]}"
    return "Parameters: " + ", ".join(colored)


class TimeRangePlotter(PlotWidget, can_focus=True):
    """Widget to plot parameter data over a specified time range.

    When focused, the keys below (and the mouse wheel, anywhere over the plot) pan and zoom the time range: they post
    a `Navigate` message, which the app turns into a new time range.
    """

    BINDINGS = [
        Binding("left", "navigate('pan', -0.5)", "Pan left"),
        Binding("right", "navigate('pan', 0.5)", "Pan right"),
        Binding("plus,equals_sign", "navigate('zoom', 0.5)", "Zoom in"),
        Binding("minus", "navigate('zoom', 2)", "Zoom out"),
        Binding("0", "navigate('reset', 0)", "Parameter data range"),
        # Smaller steps with Ctrl, by 1/4 of the duration; zooming out is the inverse of zooming in, so in/out cancel.
        # Zoom uses the arrows: Ghostty takes Ctrl with +/-/0 for its font size. No Shift+arrows: tmux uses those
        # (so they never reach the app there), and Shift with +/- can't be told apart from plain + and _ on most
        # layouts. Not in the footer, to keep it short.
        Binding("ctrl+left", "navigate('pan', -1, 4)", "Pan left by 1/4", show=False),
        Binding("ctrl+right", "navigate('pan', 1, 4)", "Pan right by 1/4", show=False),
        Binding("ctrl+up", "navigate('zoom', 3, 4)", "Zoom in by 1/4", show=False),
        Binding("ctrl+down", "navigate('zoom', 4, 3)", "Zoom out by 1/4", show=False),
    ]

    class Navigate(Message):
        """Asks for the time range to be panned (`amount`: fraction of the duration), zoomed (`amount`: factor for
        the duration) or reset to the selected parameter's data range (`action` "reset")."""

        def __init__(self, action: str, amount: float) -> None:
            super().__init__()
            self.action = action
            self.amount = amount

    marker: var[str] = var("dot")
    """The type of marker to use for the plot."""

    points_only: var[bool] = var(False)
    """Draw the samples only (scatter), without lines connecting consecutive samples."""

    def __init__(self, must_ctx: MustContext, plot_model: PlotModel | None = None) -> None:
        """`plot_model` holds what is plotted (the app's, shared with the other views); a new one without."""

        super().__init__()
        self.must_ctx = must_ctx
        self.plot_model = plot_model if plot_model is not None else PlotModel()
        self.title: str = "Parameter Data Plot"
        self.display_series: list[tuple[list[float], list[float]]] = []
        """Per series of the model, the part within `xlimits` (all of it without limits), downsampled, with UTC POSIX
        timestamps (see `time_axis_ticks()`), as drawn by plotext. Rebuilt from the model by `refresh_detail()`."""

    # The model's state, as parallel lists (read-only views): the API this widget had before the model existed.

    @property
    def labels(self) -> list[str]:
        return [series.name for series in self.plot_model.series]

    @property
    def time(self) -> list[list[datetime.datetime]]:
        return [series.timestamps for series in self.plot_model.series]

    @property
    def data(self) -> list[list[float]]:
        return [series.values for series in self.plot_model.series]

    @property
    def fetched_ranges(self) -> list[tuple[TimeRange | None, bool]]:
        """Per series: the time range its data was fetched for (None: unknown), and whether that fetch was truncated."""
        return [(series.fetched_range, series.truncated) for series in self.plot_model.series]

    @property
    def xlimits(self) -> tuple[datetime.datetime, datetime.datetime] | None:
        return self.plot_model.xlimits

    @xlimits.setter
    def xlimits(self, value: tuple[datetime.datetime, datetime.datetime] | None) -> None:
        self.plot_model.xlimits = value

    @property
    def ylimits(self) -> tuple[float, float] | None:
        return self.plot_model.ylimits

    @ylimits.setter
    def ylimits(self, value: tuple[float, float] | None) -> None:
        self.plot_model.ylimits = value

    def set_context(self, must_ctx: MustContext) -> None:
        self.must_ctx = must_ctx
        self.refresh()

    def set_title(self, title: str) -> None:
        self.title = title
        self.refresh()

    def clear_plot(self) -> None:
        self.plot_model.clear()
        self.display_series = []
        self.title = colored_plot_title(self.labels)
        self.plt.clear_data()
        self.replot()

    def set_xlimits(self, start: datetime.datetime, end: datetime.datetime) -> None:
        self.xlimits = (start, end)
        plotter = cast(Any, self.plt)
        plotter.xlim(utc_timestamp(start), utc_timestamp(end))
        plotter.xticks(*time_axis_ticks(start, end))
        self.refresh()

    def set_ylimits(self, ymin: float, ymax: float) -> None:
        self.ylimits = (ymin, ymax)
        plotter = cast(Any, self.plt)
        plotter.ylim(ymin, ymax)
        self.refresh()

    def reset_ylimits(self) -> None:
        """Go back to auto-scaling the Y-axis to fit whatever is currently plotted."""

        self.ylimits = None
        plotter = cast(Any, self.plt)
        plotter.ylim()  # no args: plotext's own reset to auto, confirmed empirically (see dev notes)
        self.refresh()

    async def update(
        self,
        par_name: str,
        timestamps: list[datetime.datetime],
        values: list[float],
        time_range: TimeRange | None,
        truncated: bool = False,
        redraw: bool = True,
    ) -> None:
        """Add a series. `time_range` is the range it was fetched for, `truncated` whether that fetch was cut short.

        With `redraw=False` the plot isn't redrawn: call `replot()` after adding several series.
        """

        # The model sorts it by time, for the bisect in _display_part().
        series = self.plot_model.add(par_name, timestamps, values, time_range, truncated)
        self.title = colored_plot_title(self.labels)
        self.display_series.append(self._display_part(series.timestamps, series.values))

        log.info(f"Updating plot for {par_name} with {len(values)} data points, {max(values)=}.")

        if redraw:
            self.replot()

    def replot(self) -> None:
        """Replot the data with the current marker."""
        # self.plt.clear_data()
        plotter = cast(Any, self.plt)
        plotter.clear_figure()  # not sure yet what the difference is with clf() or cld()
        # The time axis is numeric (UTC POSIX timestamps) with our own labels, not a plotext date axis: see
        # time_axis_ticks(). clear_figure() also clears the limits and ticks; keep showing the selected time range.
        if self.xlimits is not None:
            start, end = self.xlimits
            plotter.xlim(utc_timestamp(start), utc_timestamp(end))
            plotter.xticks(*time_axis_ticks(start, end))
        elif self.time and any(self.time):
            times = [time for series in self.time for time in series]
            plotter.xticks(*time_axis_ticks(min(times), max(times)))
        if self.ylimits is not None:
            # A user-locked Y range (see MUSTApp.manual_ylimits) must survive clear_figure() the same way
            # xlimits does, or it would silently revert to auto-scaling on the next plotted parameter/marker
            # change/time range reload. When None (the common case), the Y-axis is left to plotext's own
            # auto-scaling -- don't recompute a per-parameter range here, it would clip other plotted series.
            plotter.ylim(*self.ylimits)
        plotter.title(self.title)
        # self.plt.xlabel("Date-Time")  # takes too much real estate
        # self.plt.ylabel("Value")  # will be put in the same space as the x-label
        # Not passing label= here: plotext's legend crashes (IndexError) when a labelled series has no point
        # within the current xlim, e.g. briefly while reloading after a time range change. The title is
        # colored to match each series instead (colored_plot_title()); color= here must stay in sync with it.
        draw = plotter.scatter if self.points_only else plotter.plot
        for index, (time, data) in enumerate(self.display_series):
            if time:  # nothing of this series within the limits; the colors stay tied to the series' index
                draw(time, data, marker=self.marker, color=series_color(index))
        self.refresh()

    def _display_part(
        self, timestamps: list[datetime.datetime], values: list[float]
    ) -> tuple[list[float], list[float]]:
        """The part of a (time-sorted) series within `xlimits`, downsampled, as drawn by plotext.

        Plus the nearest sample on either side outside the limits, if any: plotext's line plot connects consecutive
        samples, so without them the line from the last sample before the limits to the first one inside (or out
        through the end) would be missing -- conspicuous across a gap in the data, after zooming in.
        """

        before: list[int] = []
        after: list[int] = []
        if self.xlimits is not None:
            lo = bisect.bisect_left(timestamps, self.xlimits[0])
            hi = bisect.bisect_right(timestamps, self.xlimits[1])
            before = [lo - 1] if lo > 0 else []
            after = [hi] if hi < len(timestamps) else []
            inside_time, inside_values = downsample_min_max(timestamps[lo:hi], values[lo:hi])
        else:
            inside_time, inside_values = downsample_min_max(timestamps, values)

        display_time = [timestamps[i] for i in before] + list(inside_time) + [timestamps[i] for i in after]
        display_values = [values[i] for i in before] + list(inside_values) + [values[i] for i in after]
        return [utc_timestamp(time) for time in display_time], display_values

    def refresh_detail(self) -> None:
        """Redraw every series for the current `xlimits` from its full-resolution data (in the model).

        After zooming in without fetching again, this shows the detail the earlier, wider downsampling left out. Also
        what to call after the model's series were changed directly (see `MUSTApp._show_plot_model()`).
        """

        self.title = colored_plot_title(self.labels)
        self.display_series = [self._display_part(time, data) for time, data in zip(self.time, self.data)]
        self.replot()

    def covers(self, time_range: TimeRange) -> bool:
        """Whether every plotted series already has all its data for `time_range` (see `PlotModel.covers()`)."""

        return self.plot_model.covers(time_range)

    def action_navigate(self, action: str, amount: float, divisor: int = 1) -> None:
        """Post `Navigate(action, amount / divisor)`; the divisor because binding arguments must be literals."""

        self.post_message(self.Navigate(action, amount / divisor))

    def _watch_marker(self) -> None:
        """React to the marker being changed. Not async: it only redraws, and an async watcher on a plotter that
        isn't mounted (as in tests) was never awaited ("coroutine ... was never awaited" warnings)."""
        self.replot()

    def _watch_points_only(self) -> None:
        self.replot()

    @on(MouseScrollDown)
    def zoom_out(self, event: MouseScrollDown) -> None:
        event.stop()
        self.post_message(self.Navigate("zoom", WHEEL_ZOOM_FACTOR))

    @on(MouseScrollUp)
    def zoom_in(self, event: MouseScrollUp) -> None:
        event.stop()
        self.post_message(self.Navigate("zoom", 1 / WHEEL_ZOOM_FACTOR))

    @on(MouseDown)
    def start_drag(self, event: MouseDown) -> None:
        event.stop()
        log.debug(f"MouseDown: {event=}")

    @on(MouseUp)
    def end_drag(self, event: MouseUp) -> None:
        event.stop()
        log.debug(f"MouseUp: {event=}")

    @on(MouseMove)
    def drag_with_mouse(self, event: MouseMove) -> None:
        event.stop()
        log.debug(f"MouseMove: {event=}")
        if not event.button == 1:
            return
        log.debug(f"Dragging with mouse: {event=}")


class LoadingScreen(Screen[None]):
    def compose(self) -> ComposeResult:
        with Vertical(id="loading-dialog"):
            yield Static("MUST TUI", id="loading-title")
            yield Static("", id="loading-status")
            yield Static("Please wait…", id="loading-subtitle")

    def set_status(self, message: str) -> None:
        try:
            self.query_one("#loading-status", Static).update(message)
        except Exception:
            pass


class ParameterGroupSelect(Select[str]):
    """The parameter group selector. Fills itself once mounted: the groups may have arrived before it existed."""

    def on_mount(self) -> None:
        # Not earlier: `Select.set_options()` needs the Select's own dropdown (`SelectOverlay`), which only exists
        # once the Select is mounted. Calling it before raised NoMatches in the groups worker.
        cast(Any, self.app)._update_group_select(self)


GROUP_SELECT_PROMPT = "All parameters"

USER_GROUP_MARK = "★ "
"""Before the user's own groups in the group selector (they come first)."""
"""The group selector's choice for no group."""

GROUP_SELECT_MAX_WIDTH = 50
"""The widest the parameter group selector gets (columns); longer group names wrap in its dropdown."""

GROUP_SELECT_CHROME = 8
"""Columns of the group selector around an option's text: border, padding and the dropdown's scrollbar (measured:
with fewer, a label as wide as the rest wraps to two lines)."""


def group_select_width(labels: Iterable[str], prompt: str = "") -> int:
    """The width of the group selector that shows the widest of `labels` (and `prompt`) on one line, at most
    `GROUP_SELECT_MAX_WIDTH`."""

    widest = max((cell_len(text) for text in (prompt, *labels)), default=0)
    return min(GROUP_SELECT_MAX_WIDTH, widest + GROUP_SELECT_CHROME)


MARK_PREFIX = "✓ "
"""Shown before a marked parameter in the parameter list (see `MUSTApp.marked`)."""


class ParameterList(OptionList):
    """The parameter list: an `OptionList` where Space marks the highlighted parameter, to plot several at once.

    Bare keys are fine here (not in the app's BINDINGS): the list is no text field, so nothing is typed. They work
    while the list has focus, and the footer shows them then. No Ctrl+Shift combinations: most terminals send those
    as the plain Ctrl key.
    """

    BINDINGS = [
        Binding("space", "toggle_mark", "Mark"),
        Binding("a", "mark_shown(True)", "Mark all shown"),
        Binding("c", "mark_shown(False)", "Unmark shown"),
        Binding("C", "clear_marks", "Unmark all"),
        Binding("delete", "remove_from_group", "Remove from group"),
    ]

    def check_action(self, action: str, parameters: tuple[object, ...]) -> bool | None:
        if action == "remove_from_group":  # only with one of the user's groups selected
            return self.app.catalog.is_user_group(self.app.catalog.group) or None
        return True

    def action_remove_from_group(self) -> None:
        self.app.remove_highlighted_from_group()

    def action_toggle_mark(self) -> None:
        self.app.toggle_mark_highlighted()

    def action_mark_shown(self, mark: bool) -> None:
        self.app.mark_shown(mark)

    def action_clear_marks(self) -> None:
        self.app.action_clear_marks()


class MarkedList(OptionList):
    """The marked parameters, all of them (also outside the search and the group), in marking order; below the
    parameter list, hidden while nothing is marked. Enter picks one as in the parameter list; Space unmarks."""

    BINDINGS = [
        Binding("space", "unmark", "Unmark"),
        Binding("g", "add_to_group", "Add to group"),
        Binding("C", "clear_marks", "Unmark all"),
    ]

    def action_add_to_group(self) -> None:
        self.app.add_marked_to_group()

    def action_unmark(self) -> None:
        self.app.unmark_highlighted_marked()

    def action_clear_marks(self) -> None:
        self.app.action_clear_marks()


class MainScreen(Screen[None]):
    def on_mount(self) -> None:
        # `switch_screen()` mounts this screen's children (built from `compose()`) in a deferred task, not
        # synchronously -- a caller invoking `_update_status_bar()` right after `switch_screen("main")` would
        # find `self.screen` is already this MainScreen, but `#status-bar` not yet in the DOM. `on_mount` only
        # fires once this screen and its composed children actually exist, so it's the reliable place for this.
        cast(Any, self.app)._update_status_bar()
        cast(Any, self.app)._update_marked_title()

    def compose(self) -> ComposeResult:
        app = cast(Any, self.app)
        yield Header()
        with Horizontal(id="input-container"):
            yield Input(placeholder="Search for a match...", id="input-search")
            yield Checkbox(label="Regex", value=True, id="regex-checkbox")
            group_select = ParameterGroupSelect(
                [], prompt=GROUP_SELECT_PROMPT, id="parameter-group", tooltip="Show only the parameters of a group."
            )
            group_select.display = False  # until a plugin provides groups
            yield group_select
        with Horizontal(id="main-container"):
            with Vertical(id="list-column"):
                yield ParameterList(
                    *app._list_options(app.visible_options(app.options)), markup=False, id="parameter-list"
                )
                yield MarkedList(*app._marked_options(), markup=False, id="marked-list")
            with Vertical():
                with Horizontal(id="info-container"):
                    yield ParameterInfo()
                    yield ParameterMetadata()
                with Horizontal(id="plot-controls"):
                    yield Button("Clear Plot", id="bt-plot-clear")
                    yield Button("Plot: TUI", id="bt-plot-backend")
                    yield Button(
                        "Range…",
                        id="bt-time-range",
                        tooltip="Pick a time range: last hour/day/week…, the selected parameter's data range on MUST, "
                        "or a recently used range.",
                    )
                    yield Button(
                        "Y Range",
                        id="bt-y-range",
                        tooltip="Set an explicit Y-axis range, or go back to auto-scaling.",
                    )
                    yield TimeRangeInput(app.time_range.start, app.time_range.end, id="time-range")
                # Shown while plot data loads: the loading spinner covers the whole plot, its border included.
                yield Static(id="fetch-progress", markup=False)
                yield app.plot_widget
        yield Static(id="status-bar")
        yield Footer()


class MUSTApp(App[None]):
    CSS_PATH = "must_app.tcss"

    BINDINGS = [
        # Every binding is a Ctrl-combo or a function key -- none are bare letters, so none are ever consumed
        # by a focused Input as typed text (see the single-letter-vs-focus note this replaced in CLAUDE.md).
        # Shown in the footer: the handful someone is likely to reach for constantly.
        Binding("f1", "show_help", "Help"),
        Binding("ctrl+q", "app.quit", "Quit"),
        Binding("ctrl+l", "clear_plot", "Clear Plot"),
        Binding("ctrl+z", "toggle_plot_maximized", "Maximize plot"),
        Binding("ctrl+t", "plot_matches", "Plot all matches"),
        Binding("ctrl+y", "plot_marked", "Plot marked"),
        Binding("ctrl+s", "save_data", "Save plotted data as CSV", show=False),
        # Not shown in the footer, to keep it short -- all still work as keys everywhere, and are listed in
        # the Help dialog (F1).
        Binding("ctrl+j", "toggle_jump", "Toggle Jump Mode", show=False),
        Binding("f2", "toggle_plot_backend", "Toggle plot backend", show=False),
        Binding("f3", "marker", "Cycle markers", show=False),
        Binding("f4", "app.toggle_dark", "Toggle light/dark mode", show=False),
        Binding("f5", "refresh_parameter_cache", "Refresh parameter cache and MIB", show=False),
        Binding("ctrl+r", "reset_parameter_cache", "Reset parameter cache, refresh MIB", show=False),
        Binding("f6", "choose_time_range", "Choose time range (presets, data range, recent)", show=False),
        Binding("f7", "toggle_points_only", "Toggle lines / points only", show=False),
        Binding("f8", "toggle_notifications", "Mute / unmute notifications (warnings and errors still show)", show=False),
        Binding("f9", "show_mib_info", "MIB info: sources, versions, which source overrides which", show=False),
        Binding("f10", "show_plugins", "Plugins: the installed ones; switch plugin for this session", show=False),
        Binding("escape", "stop_fetch", "While plot data loads: stop, and plot what has arrived", show=False),
    ]

    MARKERS = {
        "braille": "Braille",
        "sd": "Standard Definition",
        "hd": "High Definition",
        "dot": "Dot",  # default, put last cause cycle() starts from first item in the dict
    }

    marker: var[str] = var("dot")
    """The marker used for each of the plots."""

    points_only: var[bool] = var(False)
    """Plot the samples only (scatter), without connecting lines, in both plot backends (F7)."""

    notifications_muted: var[bool] = var(False)
    """Hide informational notifications, e.g. during a live demo (F8). Warnings and errors still show."""

    plot_maximized: var[bool] = var(False)
    """Whether the plot area (plot + its controls) is maximized, hiding the rest of the main screen."""

    # --- the catalog's state under the names the app (and its tests, and older code) used before it moved ----------

    @property
    def pars_catalog(self) -> dict[str, dict]:
        """MUST's parameters (`catalog.parameters`)."""
        return self.catalog.parameters

    @pars_catalog.setter
    def pars_catalog(self, value: dict[str, dict]) -> None:
        self.catalog.parameters = value

    @property
    def pars_info(self) -> dict:
        """The MIB's PCF (`catalog.mib`)."""
        return self.catalog.mib

    @pars_info.setter
    def pars_info(self, value: dict) -> None:
        self.catalog.mib = value

    @property
    def derived(self) -> dict[str, DerivedParameter]:
        """The plugin's derived parameters (`catalog.derived`)."""
        return self.catalog.derived

    @derived.setter
    def derived(self, value: dict[str, DerivedParameter]) -> None:
        self.catalog.derived = value

    @property
    def pars_mapping(self) -> dict[str, str]:
        """Label → MIB name (`catalog.label_to_name`)."""
        return self.catalog.label_to_name

    @pars_mapping.setter
    def pars_mapping(self, value: dict[str, str]) -> None:
        self.catalog.label_to_name = value

    @property
    def pars_descriptions(self) -> dict[str, str]:
        """MIB name → label description (`catalog.descriptions`)."""
        return self.catalog.descriptions

    @pars_descriptions.setter
    def pars_descriptions(self, value: dict[str, str]) -> None:
        self.catalog.descriptions = value

    @property
    def all_options(self) -> list[str]:
        """Every parameter's label (`catalog.all_labels`)."""
        return self.catalog.all_labels

    @all_options.setter
    def all_options(self, value: list[str]) -> None:
        self.catalog.all_labels = value

    @property
    def all_search_fields(self) -> list[SearchFields]:
        """`catalog.all_search_fields`."""
        return self.catalog.all_search_fields

    @all_search_fields.setter
    def all_search_fields(self, value: list[SearchFields]) -> None:
        self.catalog.all_search_fields = value

    @property
    def parameter_groups(self) -> dict[str, frozenset[str]]:
        """The plugin's groups (`catalog.groups`)."""
        return self.catalog.groups

    @parameter_groups.setter
    def parameter_groups(self, value: dict[str, frozenset[str]]) -> None:
        self.catalog.groups = value

    @property
    def group(self) -> str | None:
        """The selected group (`catalog.group`)."""
        return self.catalog.group

    @group.setter
    def group(self, value: str | None) -> None:
        self.catalog.group = value

    @property
    def options(self) -> list[str]:
        """The labels in the parameter list: the selected group's (`catalog.labels`)."""
        return self.catalog.labels

    @options.setter
    def options(self, value: list[str]) -> None:
        self.catalog.labels = value

    @property
    def search_fields(self) -> list[SearchFields]:
        """`catalog.search_fields`."""
        return self.catalog.search_fields

    @search_fields.setter
    def search_fields(self, value: list[SearchFields]) -> None:
        self.catalog.search_fields = value

    @property
    def marked(self) -> dict[str, None]:
        """The marked parameters, in marking order (`catalog.marked`)."""
        return self.catalog.marked

    @marked.setter
    def marked(self, value: dict[str, None]) -> None:
        self.catalog.marked = value

    @property
    def must_ctx(self) -> MustContext:
        """The MUST link session (`fetcher.ctx`): set when logging in."""
        return self.fetcher.ctx

    @must_ctx.setter
    def must_ctx(self, value: MustContext) -> None:
        self.fetcher.ctx = value

    def __init__(
        self,
        config_file: Path | None = None,
        mission: str | None = None,
        profile: MissionProfile | None = None,
        startup_plot: StartupPlot | None = None,
    ) -> None:
        """Create the app for one mission.

        Args:
            config_file: The config file (default `~/.config/must-tui/config.json`).
            mission: The mission to use from the config file (see `must_tui.profile` for the default).
            profile: An already resolved mission profile; `config_file` and `mission` are then not used.
            startup_plot: What to plot once the parameter list is loaded (`must-tui --plot …`).

        Raises:
            ConfigError: when the config file is invalid or the mission can't be selected.
        """
        super().__init__()
        self.config_file = config_file
        self.profile: MissionProfile = profile or load_profile(config_file, mission)
        """The mission this app works with: its data provider and credentials."""
        self.DATA_PROVIDER = self.profile.data_provider
        """The MUST link data provider of `profile`."""
        self._time_range_history_path = get_time_range_history_path(
            mission=None if self.profile.legacy else self.profile.name
        )
        self.user_groups = UserGroups(user_groups_path(None if self.profile.legacy else self.profile.name))
        """The user's own parameter groups (see `user_groups`): read here (a small file), shown with the catalog."""
        self.user_groups.load()
        self.offline_mode = False
        self.save_directory: Path | None = None
        """The folder of the last CSV file saved in this session (`None`: the current folder). Never stored: each
        start begins in the current folder again."""
        self.pars: dict[str, dict] = {}
        self.catalog = ParameterCatalog()
        """The parameters offered: MUST's catalog, described by the MIB, plus derived ones; groups and marks."""
        self.fetcher = Fetcher(
            self.DATA_PROVIDER,
            self.catalog,
            on_progress=self._render_fetch_progress,
            on_busy=self.refresh_bindings,  # Escape is only bound while a fetch runs (`check_action()`)
        )
        """Fetches parameter data from MUST; holds the MUST link session (`must_ctx`)."""
        self.mib: MibLoadResult = MibLoadResult()
        """The loaded MIB and where it came from; `pars_info` is its PCF."""
        self.plugin: LoadedPlugin | None = None
        """The mission's plugin (see `must_tui.plugins`), once loaded at startup; `None` without one."""
        self._plugin_error: str | None = None
        """Why the configured plugin couldn't be loaded, shown once the main screen is up."""
        self._configured_plugin: str | None = self.profile.plugin
        """The plugin from the config (or `MUST_TUI_PLUGIN`); `profile.plugin` follows a switch in the F10 dialog."""
        self.plugin_commands: dict[str, PluginCommand] = {}
        """The active plugin's commands by id (see `_apply_plugin_commands()`)."""
        self._plugin_command_keys: list[str] = []
        """The keys bound to plugin commands, removed again when the plugin changes."""
        self._plugin_warnings: list[str] = []
        """Problems with the plugin's commands at startup, shown once the main screen is up."""
        self.selected_parameter: str | None = None
        """The MIB name of the parameter last picked (in the list, or by a plugin command)."""
        self.jump = False
        self._jump_window_start: int | None = None
        self._current_matches: list[str] = self.catalog.labels
        self._search_generation: int = 0
        self.fuzz = False
        self.markers = cycle(self.MARKERS.keys())
        self.plot_model = PlotModel()
        """What is plotted: the series, the range shown, a locked Y range. The TUI plot draws it; the Matplotlib
        window gets a copy of it (`sync_from_plotter()`)."""
        self.plot_widget: TimeRangePlotter = TimeRangePlotter(self.must_ctx, self.plot_model)
        self.matplotlib_plotter = MatplotlibPlotter(describe=self.catalog.mib_description)
        self.plot_backend = "textual"
        self._latest_recent_from_navigation = False
        """Whether the first of `recent_time_ranges` was added by pan/zoom (see `_remember_time_range()`)."""
        self.recent_time_ranges: list[TimeRange] = load_recent_time_ranges(self._time_range_history_path)
        """Recently applied time ranges, most recent first, persisted in the cache directory (see `time_ranges`)."""
        self.time_range = self.recent_time_ranges[0] if self.recent_time_ranges else default_time_range()
        """Starts as the last range used in a previous session, or the last day up to now the first time."""
        self.startup_plot = startup_plot
        """From the command line: what to plot at startup (see `_run_startup_plot()`)."""
        if startup_plot is not None and startup_plot.time_range is not None:
            self.time_range = startup_plot.time_range  # before compose(): the fields show it from the start
        self.manual_ylimits: tuple[float, float] | None = None
        """User-locked Y-axis range (via the Y Range dialog); None means both plot backends auto-scale."""

    async def on_mount(self) -> None:
        self.install_screen(LoadingScreen(), name="loading")
        self.push_screen("loading")
        # A worker, not a bare asyncio task: on a failed login, startup waits for the Abort/Ignore dialog with
        # push_screen_wait(), which raises NoActiveWorker outside a worker (the dialog then never appeared).
        self.run_worker(self._initialize_and_show_main_screen(), name="startup", group="startup")
        self.set_interval(0.5, self._check_matplotlib_window)

    def _set_loading_status(self, message: str) -> None:
        if isinstance(self.screen, LoadingScreen):
            self.screen.set_status(message)

    async def _initialize_and_show_main_screen(self) -> None:
        auth_failed = False
        self._set_loading_status("Authenticating with MUST server…")
        self.must_ctx = await login(profile=self.profile)
        if self.must_ctx.authenticated:
            log.info("MUST context authenticated successfully.")
        else:
            log.error("MUST context authentication failed.")
            auth_failed = True
            self.offline_mode = True
            self.must_ctx = MustContext()
            self._set_loading_status("Continuing without WebMUST connection…")

        # Before the MIB: a plugin can add MIB source types.
        if self.profile.plugin:
            self._set_loading_status(f"Loading plugin {self.profile.plugin}…")
            # Importing the plugin's package can take a while: don't block the event loop.
            self.plugin, self._plugin_error = await asyncio.to_thread(activate_plugin, self.profile)
            self._plugin_warnings = self._apply_plugin_commands()

        self._set_loading_status("Loading MIB parameter info…")
        # A stale cached copy is used as is, and refreshed in the background once the main screen shows.
        self._apply_mib(await load_mib_async(self.profile, allow_stale=True))
        log.info(f"MIB for mission {self.profile.name}: {len(self.catalog.mib)} PCF entries ({self.mib.origin}).")

        self._set_loading_status("Loading parameter catalog…")
        if self.offline_mode:
            catalog = {}
        else:
            catalog = await load_parameter_catalog_async(data_provider=self.DATA_PROVIDER, ctx=self.must_ctx)
        self._apply_parameter_catalog(catalog)

        self.plot_widget.set_context(self.must_ctx)
        self.matplotlib_plotter.set_context(self.must_ctx)

        self.install_screen(MainScreen(), name="main")
        # Awaited: until the screen's widgets are mounted, querying them (the button below, `--plot`'s search box)
        # finds nothing.
        await self.switch_screen("main")
        self._update_plot_backend_button()

        if auth_failed:
            should_abort = await self.push_screen_wait(
                ErrorDialog(
                    title="[b]An error occurred:[/]",
                    error_message="Failed to authenticate with the MUST server.",
                    ok_label="Abort",
                    cancel_label="Ignore",
                    quit_on_ok=True,
                )
            )
            if should_abort:
                return

        if self._plugin_error:
            self.notify(self._plugin_error, title="Plugin", severity="warning")
        if self.user_groups.warning:
            self.notify(self.user_groups.warning, title="Groups", severity="warning")
        for warning in self._plugin_warnings:
            self.notify(warning, title="Plugin", severity="warning")
        if self.mib.warning:
            self.notify(self.mib.warning, title="MIB", severity="warning")
        if self.mib.stale:
            self.refresh_mib()

        if self.must_ctx.authenticated and self._parameter_cache_is_stale():
            asyncio.create_task(self.refresh_parameter_catalog(force_refresh=True))

        if self.startup_plot is not None:
            await self._run_startup_plot(self.startup_plot)

    async def _run_startup_plot(self, plot: StartupPlot) -> None:
        """Do what the command line asked: the time range, the backend, and plot what matches the patterns.

        The patterns are also put in the search box, so the list shows what was plotted. Plotting goes through
        `plot_parameters()` (as Ctrl+T): its limits and confirmation apply.
        """

        if plot.time_range is not None:
            self._remember_time_range(plot.time_range)
        if plot.backend == "matplotlib":
            self._enable_matplotlib_backend()
        if not plot.patterns:
            return

        # A plugin's derived parameters are added by a worker after the catalog: let them be matched too.
        for worker in list(self.workers):
            if worker.group == "derived-parameters":
                with contextlib.suppress(WorkerCancelled, WorkerFailed):
                    await worker.wait()

        names, unmatched = await asyncio.to_thread(self.catalog.match_names, plot.patterns)
        controls = self._get_main_controls()
        if controls is not None:
            controls[0].value = "|".join(plot.patterns)  # the search box: the list shows the matches
        if unmatched:
            reason = " (offline: there is no parameter list)" if self.offline_mode else ""
            self.notify(
                f"No parameter matches {', '.join(repr(pattern) for pattern in unmatched)}{reason}.",
                title="--plot",
                severity="warning",
            )
        if names:
            self.plot_parameters(names)

    def _apply_mib(self, result: MibLoadResult) -> None:
        """Use `result` as the MIB: for the parameter info panel, and the descriptions in the parameter list."""

        self.mib = result
        self.catalog.mib = result.pcf
        if self.catalog.parameters:
            self._apply_parameter_catalog(self.catalog.parameters)  # the labels use PCF descriptions; updates status bar
        else:
            self._update_status_bar()

    @work(exclusive=True, group="mib")
    async def refresh_mib(self, force_refresh: bool = False) -> None:
        """Load the MIB again (from its source, or a fresh cached copy unless `force_refresh`), in the background."""

        if not self.profile.mib_sources:
            return  # nothing to refresh: no MIB source configured
        result = await load_mib_async(self.profile, force_refresh=force_refresh)
        if result.warning:
            self.notify(result.warning, title="MIB", severity="warning")
        if result.pcf or not self.catalog.mib:  # never replace a loaded MIB by none
            self._apply_mib(result)
        if force_refresh and not result.warning:
            self.notify(f"MIB reloaded: {len(result.pcf):,} PCF entries ({result.origin}).", title="MIB")

    def _parameter_cache_is_stale(self) -> bool:
        updated_at = get_parameter_cache_updated_at(data_provider=self.DATA_PROVIDER)
        if updated_at is None:
            return True
        return datetime.datetime.now(datetime.timezone.utc) - updated_at > PARAMETER_CACHE_MAX_AGE

    def _update_status_bar(self) -> None:
        """Refresh the status bar: connection state and catalog size/cache age for `DATA_PROVIDER`."""

        if not self._main_screen_active():
            return
        try:
            status_bar = self.screen.query_one("#status-bar", Static)
        except NoMatches:
            return

        state = "online" if self.must_ctx.authenticated else "offline"
        age = format_cache_age(get_parameter_cache_updated_at(data_provider=self.DATA_PROVIDER))
        status_bar.update(
            f"{self._mission_label()}{self._plugin_label()} · {state} · {self._parameter_count_label()}"
            f" (cache: {age}) · {format_mib_status(self.mib)}"
        )

    def _parameter_count_label(self) -> str:
        """`"70,000 parameters"`, or `"753 of 70,000 parameters in <group>"` with a group selected."""

        if self.catalog.group is None:
            return f"{len(self.catalog.labels):,} parameters"
        return f"{len(self.catalog.labels):,} of {len(self.catalog.all_labels):,} parameters in {self.catalog.group}"

    def _plugin_label(self) -> str:
        """`" · plugin: <name>"` for a loaded plugin, `"... (not loaded)"` for one that failed, else empty."""

        if self.plugin is not None:
            return f" · plugin: {self.plugin.name}"
        if self._plugin_error:
            return f" · plugin: {self.profile.plugin} (not loaded)"
        return ""

    def _mission_label(self) -> str:
        """The data provider, preceded by the mission name when that differs from it (e.g. `ariel: ARIEL_DP`)."""

        if self.profile.name.casefold() == self.DATA_PROVIDER.casefold():
            return self.DATA_PROVIDER
        return f"{self.profile.name}: {self.DATA_PROVIDER}"

    def _main_screen_active(self) -> bool:
        return isinstance(self.screen, MainScreen)

    def _get_main_controls(self) -> tuple[Input, OptionList] | None:
        """Return main-screen controls once they are mounted and queryable."""
        if not self._main_screen_active():
            return None

        try:
            search_input = self.screen.query_one("#input-search", Input)
            option_list = self.screen.query_one("#parameter-list", OptionList)
        except NoMatches:
            return None

        return search_input, option_list

    def _apply_parameter_catalog(self, catalog: dict[str, dict[str, str]]) -> None:
        """Use `catalog` (MUST's parameters): rebuild the list, and ask the plugin for its groups and derived ones."""

        self.catalog.parameters = catalog
        self._build_options()
        if self.plugin is not None and self.plugin.has_hook("parameter_groups"):
            self.update_parameter_groups()
        if self.plugin is not None and self.plugin.has_hook("derived_parameters"):
            self.update_derived_parameters()

    def _build_options(self) -> None:
        """Build the parameter list's labels (MUST's parameters and the derived ones) and refill the list."""

        plugin = self.plugin if self.plugin is not None and self.plugin.has_hook("parameter_description") else None
        describe = (lambda *args: plugin.call("parameter_description", *args)) if plugin is not None else None
        self.catalog.set_user_groups(self.user_groups.groups)
        self.catalog.rebuild(describe)
        self._update_marked_title()
        self._update_group_select()  # the user's groups' sizes (the plugin's come from a worker)
        self._refresh_parameter_list()

    def _apply_group_filter(self) -> None:
        """Offer the selected group's part of all parameters, and refill the list."""

        self.catalog.apply_group_filter()
        self._refresh_parameter_list()

    def _refresh_parameter_list(self) -> None:
        """Show `options` (the catalog's labels) in the list again, searched by the search text; status bar."""

        self._jump_window_start = None
        self._current_matches = self.catalog.labels
        controls = self._get_main_controls()
        if controls is not None:
            search_input, option_list = controls
            if search_input.value == "":
                option_list.set_options(self._list_options(self.visible_options(self.catalog.labels)))
            else:
                self.update_search()
        self._update_status_bar()

    @work(exclusive=True, group="parameter-groups")
    async def update_parameter_groups(self) -> None:
        """Ask the plugin for its parameter groups (on a thread: it may be slow), then update the group selector."""

        if self.plugin is None:
            return
        plugin, catalog, mib = self.plugin, self.catalog.parameters, self.catalog.mib
        groups = await asyncio.to_thread(parameter_groups_from_plugin, plugin, catalog, mib)
        if plugin is not self.plugin or catalog is not self.catalog.parameters or mib is not self.catalog.mib:
            return  # the plugin, catalog or MIB changed meanwhile: a newer run of this worker (if any) follows
        self._set_parameter_groups(groups)

    @work(exclusive=True, group="derived-parameters")
    async def update_derived_parameters(self) -> None:
        """Ask the plugin for its derived parameters (on a thread), then add them to the parameter list."""

        plugin, catalog, mib = self.plugin, self.catalog.parameters, self.catalog.mib
        if plugin is None:
            return
        derived, problems = await asyncio.to_thread(derived_parameters_from_plugin, plugin, catalog, mib)
        if plugin is not self.plugin or catalog is not self.catalog.parameters or mib is not self.catalog.mib:
            return  # changed meanwhile: a newer run of this worker (if any) follows
        self.catalog.derived = derived
        self._build_options()
        self._update_group_select()  # a group's count includes its derived parameters
        if problems:
            more = f" (and {len(problems) - 1} more, see the log)" if len(problems) > 1 else ""
            self.notify(f"{problems[0][:1].upper()}{problems[0][1:]}{more}.", title=f"Plugin {plugin.name}",
                        severity="warning")

    def _set_parameter_groups(self, groups: dict[str, frozenset[str]]) -> None:
        """Use `groups` (name → MIB names): update the selector, and keep the selected group if it still exists."""

        gone = self.catalog.set_groups(groups)
        if gone is not None:
            self.notify(f"Parameter group '{gone}' no longer exists: showing all parameters.", title="Groups")
        self._update_group_select()
        self._apply_group_filter()

    def _update_group_select(self, select: Select | None = None) -> None:
        """Fill the group selector from `parameter_groups`; hide it without groups.

        `select` is only passed by `ParameterGroupSelect.on_mount()`: there, `set_options()` already works, but
        `is_mounted` is still False. Otherwise, a selector that isn't mounted yet is skipped (it fills itself).
        """

        if select is None:
            if not self._main_screen_active():
                return
            try:
                select = self.screen.query_one("#parameter-group", Select)
            except NoMatches:
                return
            if not select.is_mounted:
                return
        select.display = bool(self.catalog.groups)
        options = [
            (f"{USER_GROUP_MARK if self.catalog.is_user_group(name) else ''}{name} ({size:,})", name)
            for name, size in self.catalog.group_sizes()
        ]
        select.set_options(options)
        if options:
            select.styles.width = group_select_width((label for label, _ in options), GROUP_SELECT_PROMPT)
        if self.catalog.group is not None:
            select.value = self.catalog.group

    @on(Select.Changed, "#parameter-group")
    def select_parameter_group(self, event: Select.Changed) -> None:
        group = event.value if isinstance(event.value, str) else None
        if group == self.catalog.group:
            return
        self.catalog.group = group
        self._apply_group_filter()
        self.refresh_bindings()  # Delete in the list depends on the group

    @staticmethod
    def visible_options(matches: list[str]) -> list[str | Option]:
        """Return at most MAX_VISIBLE_OPTIONS matches, plus a selectable hint when more were left out."""

        if len(matches) <= MAX_VISIBLE_OPTIONS:
            return list(matches)

        hidden = len(matches) - MAX_VISIBLE_OPTIONS
        hint = Option(
            f"… {hidden} more matches — press Enter to show all, or refine the search",
            id=SHOW_ALL_MATCHES_ID,
        )
        return [*matches[:MAX_VISIBLE_OPTIONS], hint]

    def _list_options(self, items: list[str | Option]) -> list[str | Option]:
        """The parameter list's entries for `items` (labels, or the "show all" hint): a marked parameter becomes an
        `Option` with the mark before its label and the label as id; the others stay plain labels (cheap)."""

        if not self.catalog.marked:
            return items
        marked, mapping = self.catalog.marked, self.catalog.label_to_name
        return [
            Option(MARK_PREFIX + item, id=item) if isinstance(item, str) and mapping.get(item) in marked else item
            for item in items
        ]

    @staticmethod
    def _option_label(option: Option) -> str:
        """The parameter label of a list entry: its id when it has one, else its prompt without the mark."""

        if option.id and option.id != SHOW_ALL_MATCHES_ID:
            return option.id
        prompt = str(option.prompt)
        return prompt.removeprefix(MARK_PREFIX)

    def toggle_mark_highlighted(self) -> None:
        """Mark or unmark the highlighted parameter (Space in the list), then highlight the next one."""

        controls = self._get_main_controls()
        if controls is None:
            return
        _, option_list = controls
        index = option_list.highlighted
        if index is None:
            return
        option = option_list.get_option_at_index(index)
        label = self._option_label(option)
        name = self.catalog.label_to_name.get(label)
        if option.id == SHOW_ALL_MATCHES_ID or name is None:
            return
        prompt = MARK_PREFIX + label if self.catalog.toggle_mark(name) else label
        option_list.replace_option_prompt_at_index(index, prompt)  # not set_options(): ~3 s for 70k entries
        if index + 1 < option_list.option_count:
            option_list.highlighted = index + 1
        self._update_marked_title(option_list)

    def _marked_options(self) -> list[Option]:
        """The Marked list's entries: the marked parameters' labels, in marking order (id = label)."""

        labels = (self.catalog.label_of(name) for name in self.catalog.marked)
        return [Option(label, id=label) for label in labels if label]

    def _update_marked_title(self, _option_list: OptionList | None = None) -> None:
        """Refill the Marked list below the parameter list (after any change of the marks), shown while some are."""

        if not self._main_screen_active():
            return
        try:
            marked_list = self.screen.query_one("#marked-list", MarkedList)
        except NoMatches:
            return
        options = self._marked_options()
        if [option.id for option in options] != [
            marked_list.get_option_at_index(index).id for index in range(marked_list.option_count)
        ]:
            highlighted = marked_list.highlighted
            marked_list.set_options(options)
            if options and highlighted is not None:
                marked_list.highlighted = min(highlighted, len(options) - 1)
        marked_list.border_title = f"Marked ({len(options):,})"
        if not options and marked_list.has_focus:
            self._focus_parameter_list()  # it disappears
        marked_list.display = bool(options)

    def unmark_highlighted_marked(self) -> None:
        """Space in the Marked list: unmark its highlighted parameter (also its ✓ in the parameter list)."""

        if not self._main_screen_active():
            return
        try:
            marked_list = self.screen.query_one("#marked-list", MarkedList)
        except NoMatches:
            return
        index = marked_list.highlighted
        if index is None:
            return
        label = marked_list.get_option_at_index(index).id or ""
        name = self.catalog.name_of(label)
        if name is None or not self.catalog.set_mark(name, False):
            return
        controls = self._get_main_controls()
        if controls is not None:
            option_list = controls[1]
            try:  # a marked entry has its label as id
                option_list.replace_option_prompt_at_index(option_list.get_option_index(label), label)
            except OptionDoesNotExist:
                pass  # not in the list shown now
        self._update_marked_title()

    def _focus_parameter_list(self) -> None:
        controls = self._get_main_controls()
        if controls is not None:
            controls[1].focus()

    def mark_shown(self, mark: bool) -> None:
        """Mark (`a`) or unmark (`c`) every parameter in the list shown now; marks of other parameters stay."""

        controls = self._get_main_controls()
        if controls is None:
            return
        _, option_list = controls
        changed = 0
        for index in range(option_list.option_count):
            option = option_list.get_option_at_index(index)
            label = self._option_label(option)
            name = self.catalog.label_to_name.get(label)
            if option.id == SHOW_ALL_MATCHES_ID or name is None or not self.catalog.set_mark(name, mark):
                continue
            option_list.replace_option_prompt_at_index(index, MARK_PREFIX + label if mark else label)
            changed += 1
        self._update_marked_title(option_list)
        verb = "Marked" if mark else "Unmarked"
        self.notify(f"{verb} {changed} parameter(s) in the list; {len(self.catalog.marked)} marked in all.", title="Marks")

    def action_plot_marked(self) -> None:
        """Plot the marked parameters (in the order they were marked). The marks stay."""

        if not self._main_screen_active():
            return
        if not self.catalog.marked:
            self.notify("No parameters are marked: Space in the parameter list marks one.", title="Plot")
            return
        self.plot_parameters(list(self.catalog.marked))

    # --- the user's groups (user_groups) ----------------------------------------------------------------------

    @work(exclusive=True, group="groups", exit_on_error=False)
    async def mark_by_names_dialog(self) -> None:
        text = await self.push_screen_wait(TextDialog(
            "Mark by name",
            "MIB names (CNAA0970) or mnemonics (NC01_PRT1), one per line or separated by spaces or commas:",
            multiline=True, ok_label="Mark",
        ))
        if text is not None:
            self.mark_by_names(text)

    def mark_by_names(self, text: str) -> int:
        """Mark the parameters named in `text` (see `ParameterCatalog.resolve_names()`); returns how many were
        marked. Notifies what wasn't found and which mnemonics gave several parameters."""

        resolved = self.catalog.resolve_names(text)
        added = sum(self.catalog.set_mark(name, True) for name in resolved.names)
        self._refresh_mark_prompts()
        message = (f"Marked {added:,} parameter(s) ({len(resolved.names):,} found, "
                   f"{len(self.catalog.marked):,} marked in all).")
        if resolved.unknown:
            message += " Not found: " + ", ".join(resolved.unknown) + "."
        if resolved.ambiguous:
            message += " Several parameters for: " + "; ".join(
                f"{word} ({', '.join(names)})" for word, names in resolved.ambiguous.items()) + "."
        problem = resolved.unknown or not resolved.names
        self.notify(message, title="Marks", severity="warning" if problem else "information")
        return added

    def _refresh_mark_prompts(self) -> None:
        """Show the ✓ of every parameter in the list as the marks are now, and the Marked list."""

        controls = self._get_main_controls()
        if controls is not None:
            option_list = controls[1]
            marked = self.catalog.marked
            for index in range(option_list.option_count):
                option = option_list.get_option_at_index(index)
                label = self._option_label(option)
                name = self.catalog.name_of(label)
                if option.id == SHOW_ALL_MATCHES_ID or name is None:
                    continue
                prompt = MARK_PREFIX + label if name in marked else label
                if str(option.prompt) != prompt:
                    option_list.replace_option_prompt_at_index(index, prompt)
        self._update_marked_title()

    @work(exclusive=True, group="groups", exit_on_error=False)
    async def add_marked_to_group(self) -> None:
        """Add the marked parameters to one of the user's groups, or a new one (asked)."""

        if not self._main_screen_active():
            return
        marked = list(self.catalog.marked)
        if not marked:
            self.notify("No parameters are marked: Space in the parameter list marks one.", title="Groups")
            return
        current = self.catalog.group if self.catalog.is_user_group(self.catalog.group) else ""
        name = await self.push_screen_wait(TextDialog(
            "Add to group",
            f"Add the {len(marked):,} marked parameter(s) to the group: type a new name, or pick one of yours.",
            text=current, choices=list(self.user_groups.groups), ok_label="Add",
        ))
        if name is None:
            return
        try:
            group, added = self.user_groups.add(name, marked, reserved=self.catalog.plugin_groups)
        except ValueError as exc:
            self.notify(str(exc), title="Groups", severity="warning")
            return
        self._user_groups_changed()
        size = len(self.user_groups.groups[group])
        self.notify(f"Added {added:,} parameter(s) to your group '{group}' ({size:,} in it). The marks stay.",
                    title="Groups")

    def remove_highlighted_from_group(self) -> None:
        """Delete in the parameter list: remove the highlighted parameter from the user's group selected."""

        group = self.catalog.group
        controls = self._get_main_controls()
        if controls is None or not self.catalog.is_user_group(group):
            return
        option_list = controls[1]
        if option_list.highlighted is None:
            return
        name = self.catalog.name_of(self._option_label(option_list.get_option_at_index(option_list.highlighted)))
        if name is None:
            return
        try:
            self.user_groups.remove(group, [name])
        except ValueError as exc:
            self.notify(str(exc), title="Groups", severity="warning")
            return
        highlighted = option_list.highlighted
        self._user_groups_changed()
        if option_list.option_count:
            option_list.highlighted = min(highlighted, option_list.option_count - 1)
        self.notify(f"Removed {name} from your group '{group}'.", title="Groups")

    @work(exclusive=True, group="groups", exit_on_error=False)
    async def rename_group(self) -> None:
        group = self.catalog.group
        if not self.catalog.is_user_group(group):
            return
        new_name = await self.push_screen_wait(
            TextDialog("Rename group", f"New name for your group '{group}':", text=group, ok_label="Rename")
        )
        if new_name is None or new_name.strip() == group:
            return
        try:
            new_name = self.user_groups.rename(group, new_name, reserved=self.catalog.plugin_groups)
        except ValueError as exc:
            self.notify(str(exc), title="Groups", severity="warning")
            return
        self.catalog.group = new_name
        self._user_groups_changed()
        self.notify(f"Renamed your group '{group}' to '{new_name}'.", title="Groups")

    @work(exclusive=True, group="groups", exit_on_error=False)
    async def delete_group(self) -> None:
        group = self.catalog.group
        if not self.catalog.is_user_group(group):
            return
        size = len(self.user_groups.groups.get(group, []))
        if not await self.push_screen_wait(ErrorDialog(
            title="[b]Delete group?[/]",
            error_message=f"Delete your group '{group}' ({size:,} parameters)? The parameters stay, only the group "
                          "goes.",
            ok_label="Delete", cancel_label="Cancel",
        )):
            return
        try:
            self.user_groups.delete(group)
        except ValueError as exc:
            self.notify(str(exc), title="Groups", severity="warning")
            return
        self._user_groups_changed()
        self.notify(f"Deleted your group '{group}'.", title="Groups")

    def _user_groups_changed(self) -> None:
        """Show the user's groups as `user_groups` has them now (a deleted selected group: back to all)."""

        self.catalog.set_user_groups(self.user_groups.groups)
        self._update_group_select()
        self._apply_group_filter()
        self.refresh_bindings()  # Delete in the list depends on the group

    def action_save_data(self) -> None:
        """Save the plotted data as CSV (asks where, and whether to fetch each parameter's full data range)."""

        if not self._main_screen_active():
            return
        if not self.plot_model.names():
            self.notify("Nothing is plotted: there is no data to save.", title="Save")
            return
        self.save_data()

    @work(exclusive=True, group="save", exit_on_error=False)
    async def save_data(self) -> None:
        try:
            await self._save_data()
        except Exception as exc:
            log.error(f"Saving the plotted data failed: {exc!r}")
            self.notify(f"Saving the plotted data failed: {exc}", title="Save", severity="error")

    async def _save_data(self) -> None:
        names = self.plot_model.names()
        default_path = str((self.save_directory or Path.cwd()) / default_file_name(names, self.time_range))
        samples = export_data(self.plot_model.series).count
        answer = await self.push_screen_wait(
            SaveDataDialog(default_path, samples, len(names), can_fetch=self.must_ctx.authenticated)
        )
        if answer is None:
            return
        path, full_range = answer
        target = Path(path).expanduser()
        if target.is_dir():
            self.notify(f"{target} is a directory: enter a file name.", title="Save", severity="warning")
            return
        if target.exists():
            overwrite = await self.push_screen_wait(
                ErrorDialog(title="[b]Overwrite?[/]", error_message=f"{target} exists. Overwrite it?",
                            ok_label="Overwrite", cancel_label="Cancel")
            )
            if not overwrite:
                return
        left_out: dict[str, str] = {}
        incomplete: list[str] = []
        if full_range:
            with self._stoppable_fetch(f"Fetching the full data range of {len(names)} parameter(s)…") as (
                stop, set_progress
            ):
                fetched = await fetch_full_ranges(self.fetcher, names, stop, set_progress)
            data, left_out, incomplete = fetched.data, fetched.left_out, fetched.incomplete
        else:
            data = export_data(self.plot_model.series)
        if not data.count:
            details = "; ".join(f"{name}: {why}" for name, why in left_out.items())
            self.notify("No samples to save" + (f" ({details})." if details else "."), title="Save",
                        severity="warning")
            return
        try:
            rows = await asyncio.to_thread(write_csv, target, data)
        except OSError as exc:
            self.notify(f"Saving {target} failed: {exc}", title="Save", severity="warning")
            return
        self.save_directory = target.resolve().parent  # proposed next time, in this session
        summary = save_summary(target, rows, len(data.samples), left_out, incomplete)
        self.notify(summary.message, title="Save", severity=summary.severity)

    def action_clear_marks(self) -> None:
        """Unmark every marked parameter, also those not in the list shown now."""

        if not self.catalog.marked:
            self.notify("No parameters are marked.", title="Marks")
            return
        count = self.catalog.clear_marks()
        self.notify(f"Cleared {count} mark(s).", title="Marks")
        controls = self._get_main_controls()
        if controls is None:
            return
        _, option_list = controls
        for index in range(option_list.option_count):
            option = option_list.get_option_at_index(index)
            if option.id != SHOW_ALL_MATCHES_ID and str(option.prompt).startswith(MARK_PREFIX):
                option_list.replace_option_prompt_at_index(index, self._option_label(option))
        self._update_marked_title(option_list)

    def _show_all_current_matches(self) -> None:
        """Replace the truncated option list with the full current match list (catalog or search results).

        `set_options()` on the full ~70k catalog takes ~2.7s and blocks the UI thread (see CLAUDE.md's
        performance notes) -- it's only ever called here, as an explicit, informed user action, never
        automatically. `loading` and the notification are set before that freeze, via `call_after_refresh`,
        so both actually paint first -- same `Widget.loading` spinner pattern used for plot fetches.
        """

        controls = self._get_main_controls()
        if controls is None:
            return
        _, option_list = controls
        matches = self._current_matches

        option_list.loading = True
        self.notify(f"Loading all {len(matches):,} matches…")
        self.call_after_refresh(self._finish_showing_all_matches, option_list, self._list_options(matches))

    @staticmethod
    def _finish_showing_all_matches(option_list: OptionList, matches: list[str | Option]) -> None:
        option_list.set_options(matches)
        option_list.loading = False

    def _option_search_fields(self, option_label: str) -> SearchFields:
        """Return label, MIB name, the label's bracketed description, and PCF description_2 for searching."""

        return self.catalog.search_fields_for(option_label)

    async def refresh_parameter_catalog(self, force_refresh: bool = False) -> None:
        if not self.must_ctx.authenticated:
            return

        catalog = await load_parameter_catalog_async(
            data_provider=self.DATA_PROVIDER,
            ctx=self.must_ctx,
            force_refresh=force_refresh,
        )
        if catalog:
            self._apply_parameter_catalog(catalog)
            log.info(f"Loaded {len(catalog)} cached MUST parameters for provider {self.DATA_PROVIDER}.")

    def _matplotlib_backend_available(self) -> bool:
        return can_open_matplotlib_window()

    def _update_plot_backend_button(self) -> None:
        # `self.screen` raises if no screen was ever pushed yet; `self.is_mounted` is a method (always truthy),
        # not the property this guard needs, so check the screen stack directly instead.
        if not self.screen_stack or not self._main_screen_active():
            return

        try:
            button = self.screen.query_one("#bt-plot-backend", Button)
        except NoMatches:
            return
        button.label = "Plot: Matplotlib" if self.plot_backend == "matplotlib" else "Plot: TUI"

    def _enable_matplotlib_backend(self) -> None:
        if not self._matplotlib_backend_available():
            self.call_later(
                self.show_warning_dialog,
                "Matplotlib plotting requires a graphical session with a window manager.",
            )
            return

        self.plot_backend = "matplotlib"
        self.matplotlib_plotter.start()
        self.matplotlib_plotter.sync_from_plotter(self.plot_widget)
        self._update_plot_backend_button()

    def _disable_matplotlib_backend(self) -> None:
        self.plot_backend = "textual"
        self.matplotlib_plotter.close()
        self._update_plot_backend_button()

    def _check_matplotlib_window(self) -> None:
        """Revert to the TUI plot when the Matplotlib window was closed by the user, outside the app."""

        if self.plot_backend == "matplotlib" and not self.matplotlib_plotter.is_running():
            self._disable_matplotlib_backend()
            self.notify("The Matplotlib window was closed; showing the TUI plot.", title="Plot backend")

    @work()
    async def show_error_dialog(self, error_message: str) -> None:
        if await self.app.push_screen_wait(
            ErrorDialog(
                title="[b]An error occurred:[/]", error_message=error_message, ok_label="Abort", cancel_label="Ignore"
            )
        ):
            self.app.exit()

    @work()
    async def show_warning_dialog(self, warning_message: str) -> None:
        await self.app.push_screen_wait(
            WarningDialog(title="[b]A warning occurred:[/]", warning_message=warning_message, ok_label="OK")
        )

    @on(TimeRangeInput.Changed, "#time-range")
    def on_time_range_changed(self, event: TimeRangeInput.Changed) -> None:
        """Apply a new time range: move the x-axis and fetch the plotted parameters again for the new range.

        TimeRangeInput only posts valid ranges (start before end), once per change the user confirmed.
        """

        log.info(f"Time range changed to {event.time_range}")
        self._apply_time_range(event.time_range)

    def _apply_time_range(self, time_range: TimeRange) -> None:
        """Move the x-axis to `time_range` and fetch the plotted parameters again for it."""

        self.time_range = time_range
        self._remember_time_range(time_range)
        start, end = time_range.start, time_range.end
        self.plot_widget.set_xlimits(start, end)
        if self.plot_backend == "matplotlib":
            self.matplotlib_plotter.set_xlimits(start, end)
        self.reload_plotted_parameters()

    def _remember_time_range(self, time_range: TimeRange, from_navigation: bool = False) -> None:
        """Put `time_range` first in the recent ranges and save them, so it's offered again and used next startup.

        Pan/zoom (`from_navigation`) replaces the previous range when that came from pan/zoom too, so exploring
        the plot leaves one recent range (the last view), not one per step.
        """

        recent = self.recent_time_ranges
        if from_navigation and self._latest_recent_from_navigation and recent:
            recent = recent[1:]
        self.recent_time_ranges = add_recent_time_range(recent, time_range)
        self._latest_recent_from_navigation = from_navigation
        save_recent_time_ranges(self.recent_time_ranges, self._time_range_history_path)

    @on(TimeRangePlotter.Navigate)
    def navigate_time_range(self, event: TimeRangePlotter.Navigate) -> None:
        """Pan/zoom: show the new range at once (fields + TUI x-axis); `commit_navigation()` does the rest."""

        event.stop()
        if event.action == "reset":
            try:
                new_range: TimeRange | None = parameter_data_range(self.screen.query_one(ParameterMetadata).metadata)
            except NoMatches:
                return
            except ValueError as exc:
                self.notify(str(exc), title="Time range not changed", severity="warning")
                return
        elif event.action == "pan":
            new_range = pan_time_range(self.time_range, event.amount)
        else:
            new_range = zoom_time_range(self.time_range, event.amount)

        if new_range is None or new_range == self.time_range:
            self.bell()
            return

        self.time_range = new_range
        try:
            self.screen.query_one(TimeRangeInput).set_time_range(new_range)
        except NoMatches:
            pass
        self.plot_widget.set_xlimits(new_range.start, new_range.end)
        self.commit_navigation()

    @work(exclusive=True, group="navigate")
    async def commit_navigation(self) -> None:
        """Once pan/zoom pauses: remember the range, update Matplotlib, and fetch only when the data isn't there yet.

        Exclusive with a debounce, so a burst of key presses or wheel events commits (and fetches) once.
        """

        await asyncio.sleep(NAVIGATION_DEBOUNCE)
        time_range = self.time_range
        self._remember_time_range(time_range, from_navigation=True)
        if self.plot_backend == "matplotlib":
            self.matplotlib_plotter.set_xlimits(time_range.start, time_range.end)

        if self.plot_model.covers(time_range):
            # Everything plotted was fetched completely for a range containing this one. A reload still running
            # for an earlier range would only replace the data and is no longer needed.
            self.workers.cancel_group(self, "reload")
            self.plot_widget.loading = False
            self.plot_widget.refresh_detail()
        else:
            self.reload_plotted_parameters(cover_plot=False)

    @on(Button.Pressed, "#bt-time-range")
    def show_time_range_dialog(self, event: Button.Pressed) -> None:
        event.stop()
        self.choose_time_range()

    def action_choose_time_range(self) -> None:
        self.choose_time_range()

    @work(exclusive=True, group="time-range-dialog")
    async def choose_time_range(self) -> None:
        """Offer presets (up to now, and up to the selected parameter's last sample), the parameter's data range and
        recent ranges; apply the one picked."""

        try:
            metadata = self.screen.query_one(ParameterMetadata).metadata
            time_range_input = self.screen.query_one(TimeRangeInput)
        except NoMatches:
            return  # not on the main screen (e.g. still loading, or another dialog is open)

        data_range: TimeRange | str
        try:
            data_range = parameter_data_range(metadata)
            data_presets = data_range_presets(data_range)
        except ValueError as exc:
            data_range, data_presets = str(exc), []

        result = await self.push_screen_wait(
            TimeRangeDialog(
                self.time_range, time_range_presets(), data_range, self.recent_time_ranges, data_presets
            )
        )
        if result is None:
            return

        time_range_input.set_time_range(result)
        if result != self.time_range:
            self._apply_time_range(result)

    def _apply_ylimits(self, plotter: Any) -> None:
        """Apply the user-locked Y range to `plotter`, if one is set; otherwise leave it to auto-scale."""

        if self.manual_ylimits is not None:
            plotter.set_ylimits(*self.manual_ylimits)

    @on(Button.Pressed, "#bt-y-range")
    def show_y_range_dialog(self, event: Button.Pressed) -> None:
        event.stop()
        self.open_y_range_dialog()

    @work()
    async def open_y_range_dialog(self) -> None:
        """Prompt for an explicit Y-axis range, or to go back to auto-scaling."""

        if not self._main_screen_active():
            return

        default_range = self.manual_ylimits
        if default_range is None:
            default_range = self.plot_model.value_range()

        result = await self.push_screen_wait(YAxisRangeDialog(default_range))
        if result is None:
            return

        if result == "auto":
            self.manual_ylimits = None
            self.plot_widget.reset_ylimits()
            if self.plot_backend == "matplotlib":
                self.matplotlib_plotter.reset_ylimits()
        else:
            self.manual_ylimits = result
            self.plot_widget.set_ylimits(*result)
            if self.plot_backend == "matplotlib":
                self.matplotlib_plotter.set_ylimits(*result)

    @work(exclusive=True, group="reload", exit_on_error=False)
    async def reload_plotted_parameters(self, cover_plot: bool = True) -> None:
        """Fetch the plotted parameters again for the current time range and replace their series.

        Being exclusive, a further range change cancels a reload that is still running. `cover_plot` shows the
        loading spinner over the plot meanwhile. Pan/zoom passes False: Textual treats a loading widget as disabled
        (no key bindings, no mouse events), which would stop further panning/zooming until the fetch is done.
        """

        if cover_plot:
            self.plot_widget.loading = True
        try:
            await self._reload_plotted_parameters()
        except Exception as exc:
            log.error(f"Reloading the plotted parameters failed: {exc!r}")
            self.notify(f"Reloading the plotted parameters failed: {exc}", severity="error")
        finally:
            if cover_plot:  # not someone else's spinner, e.g. plot_parameter()'s
                self.plot_widget.loading = False

    async def _reload_plotted_parameters(self) -> None:
        names = self.plot_model.names()
        if not names:
            return

        time_range = self.time_range
        period = f"{format_datetime(time_range.start)} – {format_datetime(time_range.end)}"
        # Only announce a slow reload: otherwise every pan/zoom step gave two notifications, "Reloading…" right
        # before "Reloaded…".
        notice = asyncio.get_running_loop().call_later(
            RELOAD_NOTICE_DELAY,
            lambda: self.notify(f"Reloading {len(names)} plotted parameter(s) for {period}…", title="Time range changed"),
        )

        with self._stoppable_fetch(f"Reloading {names[0]}…") as (stop, set_progress):
            try:
                results = await self._fetch_many(names, time_range, stop, set_progress, "Reloading")
            finally:
                notice.cancel()
            stopped = stop.is_set()
        outcome = reload_outcome(names, results, time_range, period, stopped)

        # Selecting a parameter or clearing the plot may have happened while fetching: see merge_reload().
        series = merge_reload(self.plot_model.series, names, outcome.reloaded, outcome.without_data)
        if series:
            # The range shown now, not necessarily the one fetched for: it may have been panned/zoomed meanwhile.
            self.plot_widget.set_xlimits(self.time_range.start, self.time_range.end)
            self._apply_ylimits(self.plot_widget)
            self.plot_model.series = series
            self.plot_widget.refresh_detail()
        else:
            self.plot_widget.clear_plot()
        if self.plot_backend == "matplotlib":
            self.matplotlib_plotter.sync_from_plotter(self.plot_widget)

        self.notify(outcome.summary.message, title="Time range changed", severity=outcome.summary.severity)


    # --- fetching (`self.fetcher`): progress above the plot, Escape stops it ------------------------------------

    async def _fetch_many(self, names, time_range, stop, set_progress, verb) -> dict[str, FetchResult]:
        """See `Fetcher.fetch_many()`."""
        return await self.fetcher.fetch_many(names, time_range, stop, set_progress, verb)

    async def _fetch_parameter_data(self, par_name, time_range, stop=None, on_progress=None) -> FetchResult:
        """See `Fetcher.fetch_parameter_data()`."""
        return await self.fetcher.fetch_parameter_data(par_name, time_range, stop, on_progress)

    def _stoppable_fetch(self, progress: str):
        """See `Fetcher.stoppable()`: Escape stops it, and `#fetch-progress` shows its progress."""
        return self.fetcher.stoppable(progress)

    def fetch_progress_text(self) -> str:
        """What the running fetches are doing (see `Fetcher.progress_text()`); "" when idle."""
        return self.fetcher.progress_text()

    @property
    def _fetch_stops(self) -> dict[asyncio.Event, str]:
        """The running stoppable fetches (`fetcher.stops`)."""
        return self.fetcher.stops


    def _render_fetch_progress(self) -> None:
        try:
            label = self.get_screen("main").query_one("#fetch-progress", Static)  # also under a dialog
        except (KeyError, NoMatches):
            return
        text = self.fetch_progress_text()
        label.update(text)
        label.display = bool(text)

    def check_action(self, action: str, parameters: tuple[object, ...]) -> bool | None:
        if action == "stop_fetch":
            return self.fetcher.busy  # otherwise Escape isn't ours: it goes on to the focused widget
        return True

    def action_stop_fetch(self) -> None:
        """Stop the running fetches; what they fetched until then is plotted, marked incomplete."""

        self.fetcher.stop_all()

    @on(Button.Pressed, "#bt-plot-clear")
    def clear_plot(self, event) -> None:
        self.call_after_refresh(self.plot_widget.clear_plot)
        self.call_after_refresh(self.matplotlib_plotter.clear_plot)
        event.stop()

    @on(Button.Pressed, "#bt-plot-backend")
    def toggle_plot_backend(self, event) -> None:
        if not self._main_screen_active():
            return

        if self.plot_backend == "matplotlib":
            self._disable_matplotlib_backend()
        else:
            self._enable_matplotlib_backend()

        event.stop()

    def action_plot_matches(self) -> None:
        """Plot every parameter in the (filtered) parameter list at once: the search result, or the whole group."""

        controls = self._get_main_controls()
        if controls is None or not self._main_screen_active():
            return
        _, option_list = controls
        if self.jump:
            self.notify(
                "Plot all matches needs the filter: jump mode doesn't filter the list (Ctrl+J switches).",
                title="Plot",
                severity="warning",
            )
            return
        if option_list.loading:  # the search hasn't finished: _current_matches is still the previous result
            self.notify("The search is still running: try again once the list is updated.", title="Plot")
            return
        mapping = self.catalog.label_to_name
        names = list(dict.fromkeys(mapping[label] for label in self._current_matches if label in mapping))
        if not names:
            self.notify("No parameters in the list to plot.", title="Plot", severity="warning")
            return
        self.plot_parameters(names)

    @work(exclusive=True, group="plot-many", exit_on_error=False)
    async def plot_parameters(self, names: list[str]) -> None:
        """Fetch and plot several parameters at once (see `_plot_parameters()`), in the background.

        Its own worker group: picking a single parameter meanwhile doesn't cancel it. Plotting all matches again
        does.
        """

        try:
            await self._plot_parameters(names)
        except Exception as exc:
            log.error(f"Plotting {len(names)} parameters failed: {exc!r}")
            self.notify(f"Plotting the parameters failed: {exc}", title="Plot", severity="error")

    async def _plot_parameters(self, names: list[str]) -> None:
        """Fetch `names` (those not plotted yet) at the same time, then add them to the plot in `names` order.

        Asks first for more than `PLOT_MATCHES_CONFIRM`, refuses more than `MAX_PLOT_MATCHES`. One notification
        sums up what was plotted, what had no data, and what is incomplete.
        """

        plotted = set(self.plot_model.names())
        new = [name for name in names if name not in plotted]
        already = len(names) - len(new)
        if not new:
            self.notify(f"All {len(names)} parameter(s) are plotted already.", title="Plot")
            return
        if len(new) > MAX_PLOT_MATCHES:
            self.notify(
                f"{len(new):,} parameters is too many to plot at once (at most {MAX_PLOT_MATCHES}): refine the search "
                "or choose a smaller group.",
                title="Plot",
                severity="warning",
            )
            return
        if not self.time_range.is_valid():
            self.notify(
                f"The start time ({self.time_range.start}) must be before the end time ({self.time_range.end}).",
                title="Plot",
                severity="warning",
            )
            return
        if len(new) > PLOT_MATCHES_CONFIRM:
            confirmed = await self.push_screen_wait(
                ErrorDialog(
                    title="[b]Plot many parameters?[/]",
                    error_message=f"Fetch and plot {len(new)} parameters for the current time range?",
                    ok_label="Plot",
                    cancel_label="Cancel",
                )
            )
            if not confirmed:
                return

        # The range fetched for; self.time_range may be panned/zoomed while fetching (see commit_navigation()).
        fetched_range = self.time_range
        self.plot_widget.loading = True
        try:
            with self._stoppable_fetch(f"Loading {len(new)} parameters…") as (stop, set_progress):
                results = await self._fetch_many(new, fetched_range, stop, set_progress, "Loading")
                stopped = stop.is_set()
        finally:
            self.plot_widget.loading = False

        with_data, summary = plot_summary(new, results, already, stopped)

        if with_data:
            self.plot_widget.set_xlimits(self.time_range.start, self.time_range.end)
            self._apply_ylimits(self.plot_widget)
            for name in with_data:
                result = results[name]
                await self.plot_widget.update(
                    name, result.timestamps, result.values, fetched_range, truncated=result.incomplete, redraw=False
                )
            self.plot_widget.replot()
            if self.plot_backend == "matplotlib":
                self.matplotlib_plotter.sync_from_plotter(self.plot_widget)

        self.notify(summary.message, title="Plot", severity=summary.severity)

    @on(ParameterSelected)
    def on_par_selected(self, message: ParameterSelected) -> None:
        self.plot_parameter(message.parameter_name)

    @work(exclusive=True, group="plot", exit_on_error=False)
    async def plot_parameter(self, par_name: str) -> None:
        """Fetch and plot data for a parameter in the background, so the UI stays responsive.

        Being exclusive, a new selection cancels a fetch that is still running.
        """

        self.plot_widget.loading = True
        try:
            await self._plot_parameter(par_name)
        except Exception as exc:
            log.error(f"Plotting parameter {par_name} failed: {exc!r}")
            self.show_warning_dialog(f"Plotting parameter {par_name} failed: {exc}")
        finally:
            self.plot_widget.loading = False

    async def _plot_parameter(self, par_name: str) -> None:
        if not self.time_range.is_valid():
            self.show_warning_dialog(
                f"The start time ({self.time_range.start}) must be before the end time ({self.time_range.end}). "
                "Adjust the time range and select the parameter again."
            )
            return

        # The range fetched for; self.time_range may be panned/zoomed while fetching (see commit_navigation()).
        fetched_range = self.time_range

        # Pages are accumulated rather than plotted as they arrive, since plot_widget.update() adds a new trace per
        # call; it isn't (yet) able to append more points to the trace it just added.
        with self._stoppable_fetch(f"Loading {par_name}…") as (stop, set_progress):
            result = await self._fetch_parameter_data(
                par_name, fetched_range, stop, lambda detail: set_progress(f"Loading {par_name}: {detail}")
            )
        timestamps, values = result.timestamps, result.values
        received_response = result.responded

        self._show_sample_count(par_name, len(timestamps) if received_response else None)

        if result.error:
            self.notify(result.error, title="Plot", severity="error")
            return

        if result.stopped and not timestamps:
            self.notify(f"Stopped loading {par_name} before any data arrived.", title="Plot")
            return

        if not received_response:
            self.show_warning_dialog(
                f"No response from the MUST server for parameter {par_name}. The request failed or timed out; "
                "see the log for details."
            )
            return

        log.info(
            f"Fetched data for parameter {par_name} from {fetched_range.start} to {fetched_range.end}, "
            f"data length: {len(timestamps)}"
        )

        if not timestamps or not values:
            log.warning(f"No data available for parameter {par_name} in the specified time range.")
            self.show_warning_dialog(f"No data available for parameter {par_name} in the specified time range.")
            return

        if result.stopped:
            self.notify(
                f"Stopped loading {par_name}: plotted the {len(timestamps):,} samples fetched until then; the data "
                "is incomplete.",
                title="Plot",
                severity="warning",
            )
        elif result.truncated:
            self.notify(
                f"Only the first {len(timestamps):,} samples of {par_name} were loaded; more were available "
                "in this time range.",
                title="Parameter data truncated",
                severity="warning",
            )

        self.plot_widget.set_xlimits(self.time_range.start, self.time_range.end)
        self._apply_ylimits(self.plot_widget)
        await self.plot_widget.update(par_name, timestamps, values, fetched_range, truncated=result.incomplete)

        if self.plot_backend == "matplotlib":
            with self.matplotlib_plotter.batch():
                self.matplotlib_plotter.set_xlimits(self.time_range.start, self.time_range.end)
                self._apply_ylimits(self.matplotlib_plotter)
                await self.matplotlib_plotter.update(par_name, timestamps, values, self.time_range)

    def _show_sample_count(self, par_name: str, count: int | None) -> None:
        """Show how many samples were fetched for `par_name`, if its metadata panel is still the one displayed."""

        if not self.screen_stack:
            return
        try:
            parameter_metadata = self.screen.query_one(ParameterMetadata)
        except NoMatches:
            return
        if parameter_metadata.par_name == par_name:
            parameter_metadata.set_sample_count(count)

    def action_show_help(self) -> None:
        plugin_name = self.plugin.name if self.plugin is not None else None
        self.push_screen(HelpDialog(load_help_markdown(plugin_name, list(self.plugin_commands.values()))))

    def action_show_mib_info(self) -> None:
        self.push_screen(MibInfoDialog(mib_info_markdown(self.profile, self.mib)))

    def action_show_plugins(self) -> None:
        self.choose_plugin()

    @work(exclusive=True, group="plugin-dialog")
    async def choose_plugin(self) -> None:
        """Show the installed plugins (F10) and switch to the one picked, for this session."""

        if not self._main_screen_active():
            return
        plugins = await asyncio.to_thread(installed_plugins)
        active = self.profile.plugin if self.plugin is not None else None
        result = await self.push_screen_wait(
            PluginDialog(plugins, active, self.profile.name, self._configured_plugin, self._plugin_error)
        )
        if result is None or (result or None) == active:
            return
        await self.switch_plugin(result or None)

    async def switch_plugin(self, name: str | None) -> bool:
        """Make plugin `name` (an entry-point name; `None` = no plugin) the active one until must-tui stops.

        On success, the parameter descriptions and groups are rebuilt and the group selector goes back to all
        parameters. When the plugin can't be loaded, the current one stays and the error is shown.
        """

        profile = dataclasses.replace(self.profile, plugin=name)
        plugin, error = await asyncio.to_thread(activate_plugin, profile) if name else (None, None)
        if error:
            self.notify(error, title="Plugin", severity="error")
            return False
        self.profile = profile
        self.plugin, self._plugin_error = plugin, None
        self.catalog.group = None
        self.catalog.groups = {}
        old_derived, self.catalog.derived = set(self.catalog.derived), {}
        if old_derived:
            # Not MUST's: a reload would ask MUST for them. A fetch running for one is stopped with the rest.
            self.workers.cancel_group(self, "plot")
            self.workers.cancel_group(self, "plot-many")
            self.workers.cancel_group(self, "reload")
            removed = await self._remove_plotted(old_derived)
            if removed:
                self.notify(f"Removed from the plot (derived by the previous plugin): {', '.join(removed)}.",
                            title="Plugin")
        self._update_group_select()
        self._apply_parameter_catalog(self.catalog.parameters)  # descriptions, groups, derived, status bar
        warnings = self._apply_plugin_commands()
        active = f"Plugin {plugin.name} is" if plugin is not None else "No plugin is"
        self.notify(f"{active} active until must-tui stops.", title="Plugin")
        for warning in warnings:
            self.notify(warning, title="Plugin", severity="warning")
        return True

    async def _remove_plotted(self, names: set[str]) -> list[str]:
        """Remove the plotted series of `names` (keeping the others as they are); returns the names removed."""

        plot = self.plot_widget
        removed = self.plot_model.remove(names)
        if not removed:
            return []
        if self.plot_model.series:
            plot.set_xlimits(self.time_range.start, self.time_range.end)
            self._apply_ylimits(plot)
            plot.refresh_detail()
        else:
            plot.clear_plot()
        if self.plot_backend == "matplotlib":
            self.matplotlib_plotter.sync_from_plotter(plot)
        return removed

    # --- plugin commands --------------------------------------------------------------------------------------------

    @staticmethod
    def reserved_keys() -> set[str]:
        """The keys a plugin command can't have: those of must-tui, of the widgets it uses, and of Textual."""

        keys = {App.COMMAND_PALETTE_BINDING}
        for owner in (
            App, MUSTApp, TimeRangePlotter, TimeRangeInput, Input, OptionList, ParameterList, Select, Checkbox, Button
        ):
            for binding in Binding.make_bindings(owner.BINDINGS):
                keys.update(key.strip() for key in binding.key.split(","))
        return keys

    def _apply_plugin_commands(self) -> list[str]:
        """Bind the active plugin's commands to their keys, replacing those of a previous plugin.

        Returns:
            A message per key that was refused (the command is then only in the command palette).
        """

        for key in self._plugin_command_keys:
            self._bindings.key_to_bindings.pop(key, None)
        self._plugin_command_keys = []
        commands: list[PluginCommand] = []
        warnings: list[str] = []
        if self.plugin is not None:
            commands, warnings = check_command_keys(
                commands_from_plugin(self.plugin), self.reserved_keys(), self.plugin.name
            )
        for warning in warnings:
            log.warning(warning)
        self.plugin_commands = {command.id: command for command in commands}
        for command in commands:
            if command.key:
                # Bound on the app's own (per instance) map: `App.bind()` can't take a binding away again.
                binding = Binding(command.key, f"plugin_command({command.id!r})", command.title, show=False)
                self._bindings.key_to_bindings[command.key] = [binding]
                self._plugin_command_keys.append(command.key)
        self.refresh_bindings()
        return warnings

    def get_system_commands(self, screen: Screen) -> Iterable[SystemCommand]:
        yield from super().get_system_commands(screen)
        if not isinstance(screen, MainScreen):
            return
        yield SystemCommand(
            "Plot all matches",
            "Plot every parameter in the parameter list: the search result, or the whole group (Ctrl+T)",
            self.action_plot_matches,
        )
        yield SystemCommand(
            "Plot marked parameters",
            "Plot the parameters marked with Space in the parameter list (Ctrl+Y)",
            self.action_plot_marked,
        )
        yield SystemCommand(
            "Save plotted data as CSV",
            "The samples fetched for the plot, or each parameter's full data range from MUST (Ctrl+S)",
            self.action_save_data,
        )
        yield SystemCommand(
            "Clear marks", "Unmark all marked parameters, also those not shown (C in the parameter list)",
            self.action_clear_marks,
        )
        yield SystemCommand(
            "Mark parameters by name", "Paste MIB names or mnemonics (NC01_PRT1): they are marked",
            self.mark_by_names_dialog,
        )
        yield SystemCommand(
            "Add marked parameters to a group",
            "To one of your groups, or a new one (g in the Marked list)",
            self.add_marked_to_group,
        )
        group = self.catalog.group
        if self.catalog.is_user_group(group):
            yield SystemCommand(f"Rename group '{group}'", "Your group selected in the group selector",
                                self.rename_group)
            yield SystemCommand(f"Delete group '{group}'", "Your group selected (the parameters stay)",
                                self.delete_group)
        if self.plugin is None:
            return
        for command in self.plugin_commands.values():
            help_text = command.help or f"Plugin {self.plugin.name}"
            if command.key:
                help_text += f" ({format_binding_key(command.key)})"
            yield SystemCommand(command.title, help_text, functools.partial(self.run_plugin_command, command.id))

    def action_plugin_command(self, command_id: str) -> None:
        if self._main_screen_active():
            self.run_plugin_command(command_id)

    @work(group="plugin-command", exit_on_error=False)
    async def run_plugin_command(self, command_id: str) -> None:
        """Run a plugin command: a plain function on a worker thread, an `async` one here. Errors are shown."""

        plugin, command = self.plugin, self.plugin_commands.get(command_id)
        if plugin is None or command is None:
            return
        context = CommandContext(self, plugin.name)
        try:
            if inspect.iscoroutinefunction(command.run):
                await command.run(context)
            else:
                result = await asyncio.to_thread(command.run, context)
                if inspect.isawaitable(result):
                    await result
        except Exception as exc:  # a plugin bug must not break must-tui
            log.error(f"Plugin {plugin.name}: command {command.id} failed: {exc!r}")
            self.notify(f"'{command.title}' failed: {exc}", title=f"Plugin {plugin.name}", severity="error")

    def show_plugin_markdown(self, title: str, markdown: str) -> None:
        self.push_screen(PluginMarkdownDialog(f"# {title}\n\n{markdown}"))

    def _require_main_screen(self) -> None:
        """Raise `RuntimeError` unless the main screen shows: with a dialog on top, a change would only half apply."""

        if not self.screen_stack or not self._main_screen_active():
            raise RuntimeError("the main screen isn't showing (is a dialog open?)")

    def select_parameter(self, mib_name: str) -> None:
        """Pick `mib_name` as when it's picked in the list: MIB info, metadata, and its plot."""

        self._require_main_screen()
        self.selected_parameter = mib_name
        try:
            parameter_info = self.screen.query_one(ParameterInfo)
        except NoMatches:
            return
        self.call_later(parameter_info.update_info, mib_name, self._parameter_info(mib_name))
        self.load_parameter_metadata(mib_name)

    def select_group(self, name: str | None) -> None:
        """Select parameter group `name` (`None`: all parameters) in the selector and the list."""

        self._require_main_screen()
        if name is not None and name not in self.catalog.groups:
            raise ValueError(f"There is no parameter group '{name}'.")
        if name == self.catalog.group:
            return
        self.catalog.group = name
        self._update_group_select()  # sets the selector's value (or clears it)
        self._apply_group_filter()

    def set_time_range_from_plugin(self, time_range: TimeRange) -> None:
        """Apply `time_range` (from a plugin command) as if typed in the time range fields."""

        self._require_main_screen()
        time_range = TimeRange(naive_utc(time_range.start), naive_utc(time_range.end))
        if not time_range.is_valid():
            raise ValueError(f"The start ({time_range.start}) must be before the end ({time_range.end}).")
        try:
            self.screen.query_one(TimeRangeInput).set_time_range(time_range)
        except NoMatches:
            pass
        if time_range != self.time_range:
            self._apply_time_range(time_range)

    def action_toggle_jump(self) -> None:
        controls = self._get_main_controls()
        if controls is None:
            return

        self.jump = not self.jump
        mode = "Jump" if self.jump else "Filter"
        controls[0].placeholder = f"Search Mode: {mode}"
        self.update_search()

    def action_refresh_parameter_cache(self) -> None:
        asyncio.create_task(self.refresh_parameter_catalog(force_refresh=True))
        self.refresh_mib(force_refresh=True)

    def action_reset_parameter_cache(self) -> None:
        reset_parameter_cache(self.DATA_PROVIDER)
        asyncio.create_task(self.refresh_parameter_catalog(force_refresh=True))
        self.refresh_mib(force_refresh=True)

    @on(Checkbox.Changed, "#regex-checkbox")
    def toggle_regex(self, event: Checkbox.Changed) -> None:
        if not self._main_screen_active():
            return

        log.debug(f"Regex checkbox changed: {event.value=}")
        self.fuzz = not event.value
        self.update_search()

    @on(Input.Changed, "#input-search")
    def filter(self, event: Input.Changed) -> None:
        # Only the search box: the time range fields are Input widgets too.
        if not self._main_screen_active():
            return

        self.update_search()

    @on(OptionList.OptionSelected)
    def expand_to_all_matches(self, event: OptionList.OptionSelected) -> None:
        if event.option.id != SHOW_ALL_MATCHES_ID:
            return
        event.stop()
        self._show_all_current_matches()

    @on(OptionList.OptionSelected)
    async def show_parameter_info(self, event: OptionList.OptionSelected) -> None:
        if event.option.id == SHOW_ALL_MATCHES_ID or not self._main_screen_active():
            return

        log.debug(f"{event.option=}")
        par_name = self._option_label(event.option)
        mib_name = self.catalog.label_to_name.get(par_name)
        log.debug(f"{par_name=}, {mib_name=}")
        try:
            parameter_info = self.screen.query_one(ParameterInfo)
        except NoMatches:
            return

        if mib_name and (mib_name in self.catalog.mib or mib_name in self.catalog.derived):
            await parameter_info.update_info(mib_name, self._parameter_info(mib_name))
        else:
            fallback_name = mib_name if isinstance(mib_name, str) and mib_name else str(par_name)
            await parameter_info.update_info(fallback_name, {})

    @on(OptionList.OptionSelected)
    async def show_parameter_metadata(self, event: OptionList.OptionSelected) -> None:
        if event.option.id == SHOW_ALL_MATCHES_ID or not self._main_screen_active():
            return

        log.debug(f"{event.option=}")
        par_name = self._option_label(event.option)
        mib_name = self.catalog.label_to_name.get(par_name)
        log.debug(f"{par_name=}, {mib_name=}")
        if mib_name:
            self.selected_parameter = mib_name
            self.load_parameter_metadata(mib_name)

    @work(exclusive=True, group="metadata", exit_on_error=False)
    async def load_parameter_metadata(self, mib_name: str) -> None:
        """Fetch parameter metadata in the background, then request the plot.

        Being exclusive, a new selection cancels a fetch that is still running. A derived parameter's metadata is
        local: no MUST request.
        """

        try:
            if mib_name in self.catalog.derived:
                metadata = [derived_parameter_metadata(self.catalog.derived[mib_name])]
            else:
                metadata = await get_parameter_metadata(self.must_ctx, mib_name)
            try:
                parameter_metadata = self.screen.query_one(ParameterMetadata)
            except NoMatches:
                return
            # One record per data provider that knows the name: show the mission's own.
            await parameter_metadata.update_metadata(mib_name, metadata_for_provider(metadata, self.DATA_PROVIDER))
        except Exception as exc:
            log.error(f"Loading metadata for parameter {mib_name} failed: {exc!r}")
        self.post_message(ParameterSelected(mib_name))

    def _parameter_info(self, name: str) -> dict:
        """The fields for the parameter info panel: the PCF's, or a derived parameter's own."""

        return self.catalog.parameter_info(name)

    def _search_mode(self) -> str:
        return "jump" if self.jump else "fuzzy" if self.fuzz else "regex"

    def update_search(self) -> None:
        """Update the option list for the text in the search box.

        An empty search shows the start of the list right away; otherwise the search runs in the `search_options`
        worker after a short pause in typing.
        """

        controls = self._get_main_controls()
        if controls is None:
            return

        search_input, option_list = controls
        self.workers.cancel_group(self, "search")
        if search_input.value == "":
            option_list.loading = False
            if not self.jump:
                self._current_matches = self.catalog.labels
                option_list.set_options(self._list_options(self.visible_options(self.catalog.labels)))
            return

        option_list.loading = True
        self._search_generation += 1
        self.search_options(search_input.value, self._search_mode(), self._search_generation)

    @work(exclusive=True, group="search", exit_on_error=False)
    async def search_options(self, search: str, mode: str, generation: int) -> None:
        """Search the ~70k options on a thread, so typing stays responsive.

        Being exclusive, every keystroke cancels the previous search while it is still waiting out the debounce.
        A search that is already running on the thread can't be stopped, so its result is dropped when the search
        text, the mode or the catalog changed in the meantime. `option_list.loading` (set by the caller before
        this worker starts) covers the debounce + match time with a spinner, so typing doesn't look like it did
        nothing -- the combined delay (debounce plus the regex/fuzzy match itself) is small but not instant.

        `generation` guards against a race on that shared `loading` flag: if this worker is cancelled, its
        `finally` can still run after a newer keystroke has already started a new worker and set `loading`
        back to True, since cancellation only takes effect at the next `await`, not synchronously. Clearing
        `loading` only when `generation` is still the latest one avoids an old, superseded worker turning the
        spinner off for a search that is still in progress.
        """

        try:
            await asyncio.sleep(SEARCH_DEBOUNCE)
            await self._search_options(search, mode)
        finally:
            if generation == self._search_generation:
                controls = self._get_main_controls()
                if controls is not None:
                    controls[1].loading = False

    async def _search_options(self, search: str, mode: str) -> None:
        options = self.catalog.labels
        try:
            indices = await asyncio.to_thread(match_options, search, self.catalog.search_fields, mode)
        except re.error as exc:
            log.error(f"Invalid regex pattern: {exc}")
            return

        controls = self._get_main_controls()
        if controls is None:
            return
        search_input, option_list = controls
        if search_input.value != search or self._search_mode() != mode or self.catalog.labels is not options:
            return

        if mode == "jump":
            if indices:
                self._jump_to_index(option_list, indices[0])
        else:
            matches = [options[idx] for idx in indices]
            self._current_matches = matches
            option_list.set_options(self._list_options(self.visible_options(matches)))

    def _jump_to_index(self, option_list: OptionList, idx: int) -> None:
        """Highlight option `idx`, showing a window of the sorted list around it instead of the whole list."""

        # Only refill the list when the option is not already in the window that is shown.
        start = self._jump_window_start
        if not (
            start is not None
            and 0 <= idx - start < option_list.option_count
            and self._option_label(option_list.get_option_at_index(idx - start)) == self.catalog.labels[idx]
        ):
            start = max(0, min(idx - MAX_VISIBLE_OPTIONS // 2, len(self.catalog.labels) - MAX_VISIBLE_OPTIONS))
            option_list.set_options(self._list_options(self.catalog.labels[start : start + MAX_VISIBLE_OPTIONS]))
            self._jump_window_start = start
        option_list.highlighted = idx - start

    def _update_sub_title(self) -> None:
        self.sub_title = (
            self.MARKERS[self.marker]
            + (" · points only" if self.points_only else "")
            + (" · notifications muted" if self.notifications_muted else "")
        )

    def notify(
        self,
        message: str,
        *,
        title: str = "",
        severity: SeverityLevel = "information",
        timeout: float | None = None,
        markup: bool = True,
    ) -> None:
        """Like `App.notify()`, but drops informational notifications while they are muted (F8).

        Widgets' `notify()` forwards to this, so it covers every notification in the app.
        """

        if self.notifications_muted and severity == "information":
            return
        super().notify(message, title=title, severity=severity, timeout=timeout, markup=markup)

    def watch_notifications_muted(self, muted: bool) -> None:
        self._update_sub_title()
        if muted:
            # Also remove the ones still on screen (warnings and errors included: a clean slate for the demo).
            self.clear_notifications()

    def action_toggle_notifications(self) -> None:
        """Mute or unmute informational notifications; the header shows when they are muted."""
        self.notifications_muted = not self.notifications_muted

    def watch_points_only(self) -> None:
        self._update_sub_title()
        self.plot_widget.points_only = self.points_only
        self.matplotlib_plotter.points_only = self.points_only
        if self.plot_backend == "matplotlib" and self._main_screen_active():
            self.matplotlib_plotter.replot()

    def action_toggle_points_only(self) -> None:
        """Switch between lines connecting the samples and the samples only."""
        self.points_only = not self.points_only

    def watch_marker(self) -> None:
        """React to the marker type being changed."""
        self._update_sub_title()
        # The marker reactive watcher can run before the main screen is active.
        # Update the persistent widget instance directly instead of querying the DOM.
        self.plot_widget.marker = self.marker
        self.matplotlib_plotter.marker = self.marker
        if self.plot_backend == "matplotlib" and self._main_screen_active():
            self.matplotlib_plotter.replot()

    def action_marker(self) -> None:
        """Cycle to the next marker type."""
        self.marker = next(self.markers)

    def action_toggle_plot_maximized(self) -> None:
        """Toggle whether the plot area (plot + its controls) fills the main screen."""

        if not self._main_screen_active():
            return
        self.plot_maximized = not self.plot_maximized

    def watch_plot_maximized(self, maximized: bool) -> None:
        if not self._main_screen_active():
            return
        self.screen.set_class(maximized, "-plot-maximized")

    def action_clear_plot(self) -> None:
        if not self._main_screen_active():
            return

        self.plot_widget.clear_plot()
        if self.plot_backend == "matplotlib":
            self.matplotlib_plotter.clear_plot()

    def action_toggle_plot_backend(self) -> None:
        if not self._main_screen_active():
            return

        if self.plot_backend == "matplotlib":
            self._disable_matplotlib_backend()
        else:
            self._enable_matplotlib_backend()

    def on_shutdown(self) -> None:
        self.matplotlib_plotter.close()


if __name__ == "__main__":
    app = MUSTApp()

    app.log.info("2Starting MUST TUI application...")
    app.run()
    app.log.info("2MUST TUI application has stopped.")
