"""The Qt main window: parameter list with search and groups, parameter info, time range and the plot.

Everything that isn't a widget comes from the UI-free core: `ParameterCatalog` (what's listed), `Fetcher` (getting
data from MUST), `PlotModel` (what's plotted) and the decisions next to it (`plot_summary()`, `reload_outcome()`,
`merge_reload()`). Runs on a qasync event loop: one asyncio loop on the Qt thread, as the TUI has one on Textual's.
"""

from __future__ import annotations

import asyncio
import html
import re
from collections.abc import Coroutine
from typing import Any

from egse.log import logging
from PySide6.QtCore import QAbstractListModel, QItemSelectionModel, QModelIndex, Qt, QTimer
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QListView,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPushButton,
    QSplitter,
    QTextBrowser,
    QToolButton,
    QVBoxLayout,
    QWidget,
)

from must_tui.catalog import ParameterCatalog
from must_tui.datetimes import TimeRange, format_datetime, parse_datetime
from must_tui.fetching import Fetcher
from must_tui.mib_source import MibLoadResult, format_mib_status, load_mib_async
from must_tui.must import MustContext, get_parameter_metadata, load_parameter_catalog_async, login
from must_tui.parameter_metadata import PARAMETER_METADATA_FIELDS, metadata_for_provider, parameter_data_range
from must_tui.plot_model import (
    MAX_PLOT_MATCHES,
    PLOT_MATCHES_CONFIRM,
    PlotModel,
    Summary,
    merge_reload,
    plot_summary,
    reload_outcome,
)
from must_tui.plugins import LoadedPlugin, activate_plugin, parameter_groups_from_plugin
from must_tui.profile import MissionProfile
from must_tui.search import match_options
from must_tui.series import derived_parameter_metadata, derived_parameters_from_plugin
from must_tui.time_ranges import (
    add_recent_time_range,
    data_range_presets,
    default_time_range,
    get_time_range_history_path,
    load_recent_time_ranges,
    save_recent_time_ranges,
    time_range_presets,
)

from .plot_canvas import PlotCanvas

log = logging.getLogger("must_tui.gui")

SEARCH_DEBOUNCE_MS = 150
"""Milliseconds after the last key in the search field before searching."""

METADATA_DELAY_MS = 400
"""Milliseconds the selection must stay on a parameter before its metadata is requested from MUST: moving through
the list with the arrow keys makes no request per row."""

STATUS_MESSAGE_MS = 15_000
"""How long a summary stays in the status bar (a warning stays until the next message)."""


class ParameterListModel(QAbstractListModel):
    """The labels shown in the parameter list. A `QListView` with uniform item sizes shows the whole catalog
    (~70k) at once, unlike the TUI's list, which has to stop at 500."""

    def __init__(self, parent=None) -> None:
        super().__init__(parent)
        self.labels: list[str] = []

    def set_labels(self, labels: list[str]) -> None:
        self.beginResetModel()
        self.labels = labels
        self.endResetModel()

    def rowCount(self, parent: QModelIndex = QModelIndex()) -> int:  # noqa: B008 (Qt's own signature)
        return 0 if parent.isValid() else len(self.labels)

    def data(self, index: QModelIndex, role: int = Qt.ItemDataRole.DisplayRole) -> Any:
        if index.isValid() and role == Qt.ItemDataRole.DisplayRole:
            return self.labels[index.row()]
        return None


class MainWindow(QMainWindow):
    def __init__(self, profile: MissionProfile) -> None:
        super().__init__()
        self.profile = profile
        self.offline = False
        self.plugin: LoadedPlugin | None = None
        self.mib = MibLoadResult()
        self.catalog = ParameterCatalog()
        self.fetcher = Fetcher(
            profile.data_provider, self.catalog, on_progress=self._show_progress, on_busy=self._busy_changed,
            stop_hint="",
        )
        self.plot_model = PlotModel()
        self._history_path = get_time_range_history_path(mission=None if profile.legacy else profile.name)
        self.recent_time_ranges = load_recent_time_ranges(self._history_path)
        self.time_range = self.recent_time_ranges[0] if self.recent_time_ranges else default_time_range()
        self.plot_model.xlimits = (self.time_range.start, self.time_range.end)
        self._tasks: dict[str, asyncio.Task] = {}
        self._background: set[asyncio.Task] = set()
        self._loading: set[str] = set()
        """Names being fetched by a plot task: picking one again meanwhile doesn't fetch it twice."""
        self._search_generation = 0
        self._latest_recent_from_navigation = False
        self.info_name: str | None = None
        """The parameter in the info panel (the list's current one)."""
        self.metadata: dict | None = None
        """MUST's metadata of `info_name`: `None` while not (yet) loaded."""
        self._metadata_note = ""
        """Shown instead of the metadata while there is none: "loading…", "offline", a failure."""
        self._startup_warnings: list[str] | None = None
        """While `start()` runs: the warnings shown so far, to show again at the end."""

        self.setWindowTitle(f"MUST – {profile.name}")
        self.resize(1400, 850)
        self._build_ui()
        self._show_time_range()
        self._update_status()

    # --- layout -----------------------------------------------------------------------------------------------

    def _build_ui(self) -> None:
        # Left: group, search, the list, the parameter info.
        self.group_select = QComboBox()
        self.group_select.setVisible(False)
        self.group_select.currentIndexChanged.connect(self._group_changed)
        self.search_edit = QLineEdit()
        self.search_edit.setPlaceholderText("Search parameters (regex)…")
        self.search_edit.setClearButtonEnabled(True)
        self.regex_box = QCheckBox("Regex")
        self.regex_box.setChecked(True)
        self.regex_box.setToolTip("Unticked: fuzzy matching, best matches first")
        self.match_label = QLabel("")
        self.list_model = ParameterListModel(self)
        self.list_view = QListView()
        self.list_view.setModel(self.list_model)
        self.list_view.setUniformItemSizes(True)
        self.list_view.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.list_view.activated.connect(lambda _index: self.plot_selected())
        self.list_view.selectionModel().currentChanged.connect(self._current_changed)
        self.plot_selected_button = QPushButton("Plot selected")
        self.plot_selected_button.setToolTip("Enter or double-click in the list; Ctrl/Shift-click selects several")
        self.plot_selected_button.clicked.connect(self.plot_selected)
        self.info_view = QTextBrowser()

        self._metadata_timer = QTimer(self)
        self._metadata_timer.setSingleShot(True)
        self._metadata_timer.setInterval(METADATA_DELAY_MS)
        self._metadata_timer.timeout.connect(
            lambda: self._run("metadata", self._load_metadata(self.info_name), exclusive=True)
        )
        self._search_timer = QTimer(self)
        self._search_timer.setSingleShot(True)
        self._search_timer.setInterval(SEARCH_DEBOUNCE_MS)
        self._search_timer.timeout.connect(lambda: self._run("search", self._search(), exclusive=True))
        self.search_edit.textChanged.connect(lambda _text: self._search_timer.start())
        self.regex_box.toggled.connect(lambda _checked: self._search_timer.start())

        search_row = QHBoxLayout()
        search_row.addWidget(self.search_edit, 1)
        search_row.addWidget(self.regex_box)
        list_panel = QWidget()
        list_layout = QVBoxLayout(list_panel)
        list_layout.setContentsMargins(0, 0, 0, 0)
        list_layout.addWidget(self.group_select)
        list_layout.addLayout(search_row)
        list_layout.addWidget(self.list_view, 1)
        list_row = QHBoxLayout()
        list_row.addWidget(self.match_label, 1)
        list_row.addWidget(self.plot_selected_button)
        list_layout.addLayout(list_row)
        left = QSplitter(Qt.Orientation.Vertical)
        left.addWidget(list_panel)
        left.addWidget(self.info_view)
        left.setSizes([600, 250])

        # Right: time range, progress, the plot.
        self.start_edit = QLineEdit()
        self.end_edit = QLineEdit()
        for edit, tip in ((self.start_edit, "start"), (self.end_edit, "end")):
            edit.setToolTip(
                f"The {tip} (UTC): 2025-10-01 12:00, now-6h, yesterday, end-2d, … Enter applies the time range."
            )
            edit.setMinimumWidth(170)
            edit.returnPressed.connect(self.apply_time_range_fields)
        apply_button = QPushButton("Apply")
        apply_button.clicked.connect(self.apply_time_range_fields)
        self.range_button = QToolButton()
        self.range_button.setText("Ranges")
        self.range_button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.range_menu = QMenu(self)
        self.range_menu.aboutToShow.connect(self._fill_range_menu)
        self.range_button.setMenu(self.range_menu)
        self.points_box = QCheckBox("Points only")
        self.points_box.toggled.connect(self._points_only_changed)
        clear_button = QPushButton("Clear plot")
        clear_button.clicked.connect(self.clear_plot)

        time_row = QHBoxLayout()
        time_row.addWidget(QLabel("Start"))
        time_row.addWidget(self.start_edit)
        time_row.addWidget(QLabel("End"))
        time_row.addWidget(self.end_edit)
        time_row.addWidget(apply_button)
        time_row.addWidget(self.range_button)
        time_row.addStretch(1)
        time_row.addWidget(self.points_box)
        time_row.addWidget(clear_button)

        self.progress_label = QLabel("")
        self.stop_button = QPushButton("Stop")
        self.stop_button.setToolTip("Stop fetching (Esc); what arrived so far is plotted")
        self.stop_button.clicked.connect(lambda: self.fetcher.stop_all())
        self.stop_button.setVisible(False)
        progress_row = QHBoxLayout()
        progress_row.addWidget(self.progress_label, 1)
        progress_row.addWidget(self.stop_button)

        self.plot_canvas = PlotCanvas(self.plot_model, describe=self.catalog.mib_description)
        self.plot_canvas.view_changed.connect(self._view_changed)

        right = QWidget()
        right_layout = QVBoxLayout(right)
        right_layout.setContentsMargins(0, 0, 0, 0)
        right_layout.addLayout(time_row)
        right_layout.addLayout(progress_row)
        right_layout.addWidget(self.plot_canvas, 1)

        splitter = QSplitter(Qt.Orientation.Horizontal)
        splitter.addWidget(left)
        splitter.addWidget(right)
        splitter.setSizes([420, 980])
        self.setCentralWidget(splitter)

        self.status_label = QLabel("")
        self.statusBar().addPermanentWidget(self.status_label)

        QShortcut(QKeySequence(Qt.Key.Key_Escape), self, activated=lambda: self.fetcher.stop_all())
        QShortcut(QKeySequence("Ctrl+F"), self, activated=self.search_edit.setFocus)
        QShortcut(QKeySequence("Ctrl+Q"), self, activated=self.close)

    # --- startup ----------------------------------------------------------------------------------------------

    async def start(self) -> None:
        """Log in, load the plugin, MIB and parameter catalog, then fill the list (the TUI's loading screen)."""

        self._startup_warnings = []
        self._message("Logging in to MUST…")
        ctx = await login(profile=self.profile)
        if not ctx.authenticated:
            self.offline = True
            ctx = MustContext()
            self._message("Not logged in to MUST: working offline, without a parameter list (see the log).",
                          "warning")
        self.fetcher.ctx = ctx
        self._update_status()

        if self.profile.plugin:
            self._message(f"Loading plugin {self.profile.plugin}…")
            self.plugin, error = await asyncio.to_thread(activate_plugin, self.profile)
            if error:
                self._message(error, "warning")

        self._message("Loading the MIB…")
        self.mib = await load_mib_async(self.profile, allow_stale=True)
        self.catalog.mib = self.mib.pcf
        if self.mib.warning:
            self._message(self.mib.warning, "warning")

        self._message("Loading the parameter catalog…")
        parameters = {} if self.offline else await load_parameter_catalog_async(
            data_provider=self.profile.data_provider, ctx=ctx
        )
        self.catalog.parameters = parameters
        if self.plugin is not None:
            await self._apply_plugin_parameters()
        self.catalog.rebuild(self._describe())
        self._update_group_select()
        self._update_status()
        await self._search()
        # The progress messages above replaced each warning at once: show them again, together.
        warnings, self._startup_warnings = self._startup_warnings, None
        if warnings:
            self._message(" · ".join(warnings), "warning", logged=True)
        else:
            self._message(f"Ready: {len(self.catalog.all_labels):,} parameters.")

    async def _apply_plugin_parameters(self) -> None:
        plugin, parameters, mib = self.plugin, self.catalog.parameters, self.catalog.mib
        if plugin is None:
            return
        if plugin.has_hook("derived_parameters"):
            derived, problems = await asyncio.to_thread(derived_parameters_from_plugin, plugin, parameters, mib)
            self.catalog.derived = derived
            for problem in problems:
                log.warning(f"Plugin {plugin.name}: {problem}")
            if problems:
                self._message(f"Plugin {plugin.name}: {problems[0]} (more in the log)", "warning")
        if plugin.has_hook("parameter_groups"):
            groups = await asyncio.to_thread(parameter_groups_from_plugin, plugin, parameters, mib)
            self.catalog.set_groups(groups)

    def _describe(self):
        """The plugin's `parameter_description` hook for `ParameterCatalog.rebuild()`, or `None`."""

        plugin = self.plugin
        if plugin is None or not plugin.has_hook("parameter_description"):
            return None
        return lambda *args: plugin.call("parameter_description", *args)

    # --- the list -------------------------------------------------------------------------------------------

    async def _search(self) -> None:
        self._search_generation += 1
        generation = self._search_generation
        text = self.search_edit.text().strip()
        labels, fields = self.catalog.labels, self.catalog.search_fields
        if not text:
            indices = list(range(len(labels)))
        else:
            mode = "regex" if self.regex_box.isChecked() else "fuzzy"
            try:
                indices = await asyncio.to_thread(match_options, text, fields, mode)
            except re.error as exc:
                if generation == self._search_generation:
                    self.match_label.setText(f"Invalid regex: {exc}")
                return
        if generation != self._search_generation or fields is not self.catalog.search_fields:
            return  # a newer search, or the list changed meanwhile
        self.list_model.set_labels([labels[index] for index in indices])
        total = len(labels)
        self.match_label.setText(f"{len(indices):,} of {total:,}" if text else f"{total:,} parameters")

    def _update_group_select(self) -> None:
        sizes = self.catalog.group_sizes()
        select = self.group_select
        select.blockSignals(True)
        select.clear()
        select.addItem(f"All parameters ({len(self.catalog.all_labels):,})", None)
        for name, size in sizes:
            select.addItem(f"{name} ({size:,})", name)
        select.setCurrentIndex(max(0, select.findData(self.catalog.group)) if self.catalog.group else 0)
        select.blockSignals(False)
        select.setVisible(bool(sizes))

    def _group_changed(self, _index: int) -> None:
        self.catalog.group = self.group_select.currentData()
        self.catalog.apply_group_filter()
        self._run("search", self._search(), exclusive=True)

    def selected_names(self) -> list[str]:
        """The MIB names of the selected list entries, in list order."""

        rows = sorted(index.row() for index in self.list_view.selectionModel().selectedRows())
        names = (self.catalog.name_of(self.list_model.labels[row]) for row in rows)
        return [name for name in names if name]

    def _current_changed(self, current: QModelIndex, _previous: QModelIndex) -> None:
        if current.isValid():
            name = self.catalog.name_of(self.list_model.labels[current.row()])
            if name:
                self.show_parameter_info(name)

    def show_parameter_info(self, name: str) -> None:
        """Show `name`'s MIB fields at once, and its MUST metadata once the selection stays on it (see
        `METADATA_DELAY_MS`); a derived parameter's metadata is local, offline there is none."""

        self.info_name = name
        self.metadata = None
        self._metadata_timer.stop()
        if (task := self._tasks.get("metadata")) is not None and not task.done():
            task.cancel()
        if name in self.catalog.derived:
            self.metadata = derived_parameter_metadata(self.catalog.derived[name])
        elif self.offline or not self.fetcher.ctx.authenticated:
            self._metadata_note = "Offline: no metadata from MUST."
        else:
            self._metadata_note = "Loading…"
            self._metadata_timer.start()
        self._render_info()

    async def _load_metadata(self, name: str | None) -> None:
        if name is None:
            return
        try:
            records = await get_parameter_metadata(self.fetcher.ctx, name)
        except Exception as exc:
            log.error(f"Loading the metadata of {name} failed: {exc!r}")
            records, note = [], "Loading the metadata failed (see the log)."
        else:
            note = "MUST has no metadata for this parameter."
        if name != self.info_name:
            return  # another parameter was selected meanwhile
        self.metadata = metadata_for_provider(records, self.profile.data_provider) or None
        self._metadata_note = note
        self._render_info()

    def _render_info(self) -> None:
        """The info panel: the MIB's fields, MUST's metadata, and how many samples of it are plotted."""

        name = self.info_name
        if name is None:
            self.info_view.clear()
            return

        def table(fields) -> str:
            rows = "".join(
                f"<tr><td><b>{html.escape(str(key))}</b></td><td>{html.escape(str(value))}</td></tr>"
                for key, value in fields
            )
            return f"<table cellspacing='3'>{rows}</table>"

        info = self.catalog.parameter_info(name)
        mib = table(info.items()) if info else "<p>Not in the MIB.</p>"
        if self.metadata is not None:
            fields = [(field, self.metadata.get(field, "N/A")) for field in PARAMETER_METADATA_FIELDS]
            must = table(fields)
        else:
            must = f"<p>{html.escape(self._metadata_note)}</p>"
        samples = sum(len(series.values) for series in self.plot_model.series if series.name == name)
        plotted = f"<p><b>plotted samples</b> {samples:,}</p>" if samples else ""
        self.info_view.setHtml(
            f"<h3>{html.escape(name)}</h3><h4>MIB</h4>{mib}<h4>MUST</h4>{must}{plotted}"
        )

    def data_range(self) -> TimeRange | None:
        """The selected parameter's first to last sample, from MUST's metadata; `None` when unknown."""

        if self.metadata is None:
            return None
        try:
            return parameter_data_range(self.metadata)
        except ValueError:
            return None

    def select_names(self, names: list[str]) -> None:
        """Select the list entries of `names` (those shown)."""

        wanted = set(names)
        selection = self.list_view.selectionModel()
        selection.clearSelection()
        for row, label in enumerate(self.list_model.labels):
            if self.catalog.name_of(label) in wanted:
                selection.select(self.list_model.index(row), QItemSelectionModel.SelectionFlag.Select)

    # --- time range -----------------------------------------------------------------------------------------

    def _show_time_range(self) -> None:
        self.start_edit.setText(format_datetime(self.time_range.start))
        self.end_edit.setText(format_datetime(self.time_range.end))

    def apply_time_range_fields(self) -> None:
        """Use the range typed in the fields (relative expressions too: `now-6h`, `end-2d`, …)."""

        try:
            start = parse_datetime(self.start_edit.text(), time_range=self.time_range)
            end = parse_datetime(self.end_edit.text(), time_range=self.time_range)
        except ValueError as exc:
            self._message(str(exc), "warning")
            return
        time_range = TimeRange(start.replace(microsecond=0), end.replace(microsecond=0))
        if not time_range.is_valid():
            self._message("The start must be before the end.", "warning")
            return
        self.set_time_range(time_range)

    def set_time_range(self, time_range: TimeRange, from_navigation: bool = False) -> None:
        """Show `time_range`, remember it, and fetch again what the plotted data doesn't cover.

        `from_navigation`: the plot shows it already (panned/zoomed with the toolbar), so it isn't redrawn.
        """

        self.time_range = time_range
        self._show_time_range()
        # As the TUI: panning/zooming replaces the newest recent range when that came from panning/zooming too, so
        # exploring the plot leaves one recent range (the last view), not one per step. The file is shared with it.
        recent = self.recent_time_ranges
        if from_navigation and self._latest_recent_from_navigation and recent:
            recent = recent[1:]
        self.recent_time_ranges = add_recent_time_range(recent, time_range)
        self._latest_recent_from_navigation = from_navigation
        save_recent_time_ranges(self.recent_time_ranges, self._history_path)
        self.plot_model.xlimits = (time_range.start, time_range.end)
        if not from_navigation:
            self.plot_canvas.draw_model()
        if not self.plot_model.covers(time_range):
            self._run("reload", self._reload(), exclusive=True)

    def _view_changed(self, time_range: TimeRange) -> None:
        if time_range != self.time_range:
            self.set_time_range(time_range, from_navigation=True)

    def _fill_range_menu(self) -> None:
        menu = self.range_menu
        menu.clear()
        for label, time_range in time_range_presets():
            menu.addAction(label, lambda time_range=time_range: self.set_time_range(time_range))
        data_range = self.data_range()
        if data_range is not None:
            menu.addSection(f"Data of {self.info_name}")
            text = f"All data: {format_datetime(data_range.start)} – {format_datetime(data_range.end)}"
            menu.addAction(text, lambda: self.set_time_range(data_range))
            for label, time_range in data_range_presets(data_range):
                menu.addAction(label, lambda time_range=time_range: self.set_time_range(time_range))
        recent = [time_range for time_range in self.recent_time_ranges if time_range != self.time_range]
        if recent:
            menu.addSection("Recent")
            for time_range in recent:
                text = f"{format_datetime(time_range.start)} – {format_datetime(time_range.end)}"
                menu.addAction(text, lambda time_range=time_range: self.set_time_range(time_range))

    # --- plotting -------------------------------------------------------------------------------------------

    def plot_selected(self) -> None:
        names = self.selected_names()
        if names:
            self._run("plot", self.plot_parameters(names))

    async def plot_parameters(self, names: list[str]) -> Summary | None:
        """Fetch the parameters of `names` not plotted yet, at the same time, and add them to the plot."""

        if not names:
            return None
        plotted = set(self.plot_model.names()) | self._loading
        new = [name for name in names if name not in plotted]
        already = len(names) - len(new)
        if not new:
            self._message(f"Plotted already: {', '.join(names)}.")
            return None
        if len(new) > MAX_PLOT_MATCHES:
            self._message(f"{len(new):,} parameters is too many to plot at once (at most {MAX_PLOT_MATCHES}).",
                          "warning")
            return None
        if len(new) > PLOT_MATCHES_CONFIRM:
            question = f"Fetch and plot {len(new)} parameters for the current time range?"
            if not await self.ask("Plot many parameters?", question):
                return None

        fetched_range = self.time_range  # the range may change while fetching
        self._loading.update(new)
        try:
            what = new[0] if len(new) == 1 else f"{len(new)} parameters"
            with self.fetcher.stoppable(f"Loading {what}…") as (stop, set_progress):
                results = await self.fetcher.fetch_many(new, fetched_range, stop, set_progress, "Loading")
                stopped = stop.is_set()
        finally:
            self._loading.difference_update(new)

        with_data, summary = plot_summary(new, results, already, stopped)
        for name in with_data:
            result = results[name]
            self.plot_model.add(name, result.timestamps, result.values, fetched_range, result.incomplete)
        if with_data:
            self.plot_model.xlimits = (self.time_range.start, self.time_range.end)
            self.plot_canvas.draw_model()
            self._render_info()  # its plotted samples
        self._message(summary.message, summary.severity)
        return summary

    async def _reload(self) -> Summary | None:
        """Fetch the plotted parameters again for the current time range (see `merge_reload()`)."""

        names = self.plot_model.names()
        if not names:
            return None
        time_range = self.time_range
        period = f"{format_datetime(time_range.start)} – {format_datetime(time_range.end)}"
        with self.fetcher.stoppable(f"Reloading {len(names)} parameter(s)…") as (stop, set_progress):
            results = await self.fetcher.fetch_many(names, time_range, stop, set_progress, "Reloading")
            stopped = stop.is_set()
        outcome = reload_outcome(names, results, time_range, period, stopped)
        self.plot_model.series = merge_reload(self.plot_model.series, names, outcome.reloaded, outcome.without_data)
        self.plot_model.xlimits = (self.time_range.start, self.time_range.end)
        self.plot_canvas.draw_model()
        self._render_info()
        self._message(outcome.summary.message, outcome.summary.severity)
        return outcome.summary

    def clear_plot(self) -> None:
        self.plot_model.clear()
        self.plot_canvas.draw_model()
        self._render_info()

    def _points_only_changed(self, checked: bool) -> None:
        self.plot_canvas.points_only = checked
        self.plot_canvas.draw_model()

    async def ask(self, title: str, question: str) -> bool:
        """Ask a Yes/No question; True for Yes.

        Not `QMessageBox.question()`: its nested event loop, inside a running asyncio task, hung the qasync loop
        (seen in a test with another task running).
        """

        box = QMessageBox(QMessageBox.Icon.Question, title, question,
                          QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, self)
        answer: asyncio.Future[bool] = asyncio.get_event_loop().create_future()

        def finished(_result: int) -> None:
            if not answer.done():
                answer.set_result(box.clickedButton() is box.button(QMessageBox.StandardButton.Yes))

        box.finished.connect(finished)
        box.open()
        try:
            return await answer
        finally:
            box.deleteLater()

    # --- progress, messages, status -----------------------------------------------------------------------

    def _show_progress(self) -> None:
        self.progress_label.setText(self.fetcher.progress_text())

    def _busy_changed(self) -> None:
        self.stop_button.setVisible(self.fetcher.busy)

    def _message(self, message: str, severity: str = "information", logged: bool = False) -> None:
        """Show a message in the status bar; a warning stays (red) until the next message, and is logged (unless
        `logged`: it was already)."""

        bar = self.statusBar()
        if severity == "information":
            bar.setStyleSheet("")
            bar.showMessage(message, STATUS_MESSAGE_MS)
        else:
            if not logged:
                log.warning(message)
            if self._startup_warnings is not None:
                self._startup_warnings.append(message)
            bar.setStyleSheet("QStatusBar { color: #c0392b; }")
            bar.showMessage(message)

    def _update_status(self) -> None:
        connection = "offline" if self.offline else ("online" if self.fetcher.ctx.authenticated else "…")
        count = len(self.catalog.all_labels)
        plugin = f" · plugin: {self.plugin.name}" if self.plugin is not None else ""
        self.status_label.setText(
            f"{self.profile.name} ({self.profile.data_provider}) · {connection} · {count:,} parameters · "
            f"{format_mib_status(self.mib)}{plugin}"
        )

    # --- tasks ------------------------------------------------------------------------------------------------

    def _run(self, name: str, coroutine: Coroutine, exclusive: bool = False) -> asyncio.Task:
        """Run `coroutine` as a task; `exclusive` cancels a running task of the same `name` first.

        An exception is logged and shown, never lost.
        """

        if exclusive and (running := self._tasks.get(name)) is not None and not running.done():
            running.cancel()
        task = asyncio.get_event_loop().create_task(coroutine)
        self._tasks[name] = task
        self._background.add(task)
        task.add_done_callback(self._task_done)
        return task

    def _task_done(self, task: asyncio.Task) -> None:
        self._background.discard(task)
        if task.cancelled():
            return
        if (exc := task.exception()) is not None:
            log.error(f"{task.get_coro().__qualname__} failed: {exc!r}", exc_info=exc)
            self._message(f"Failed: {exc}", "warning")

    def closeEvent(self, event) -> None:  # noqa: N802 (Qt's name)
        self.fetcher.stop_all()
        for task in list(self._background):
            task.cancel()
        super().closeEvent(event)
