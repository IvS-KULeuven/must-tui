"""The Qt main window: parameter list with search and groups, parameter info, time range and the plot.

Everything that isn't a widget comes from the UI-free core: `ParameterCatalog` (what's listed), `Fetcher` (getting
data from MUST), `PlotModel` (what's plotted) and the decisions next to it (`plot_summary()`, `reload_outcome()`,
`merge_reload()`). Runs on a qasync event loop: one asyncio loop on the Qt thread, as the TUI has one on Textual's.
"""

from __future__ import annotations

import asyncio
import dataclasses
import html
import importlib.resources
import inspect
import re
from collections.abc import Callable, Coroutine
from pathlib import Path
from typing import Any

from egse.log import logging
from PySide6.QtCore import QAbstractListModel, QItemSelectionModel, QModelIndex, Qt, QTimer
from PySide6.QtGui import QActionGroup, QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QAbstractItemView,
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QHBoxLayout,
    QInputDialog,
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
from must_tui.csv_export import default_file_name, export_data, fetch_full_ranges, save_summary, write_csv
from must_tui.gui.dialogs import AUTO, SaveDataDialog, YRangeDialog
from must_tui.user_groups import UserGroups, user_groups_path
from must_tui.datetimes import TimeRange, format_datetime, naive_utc, parse_datetime
from must_tui.fetching import Fetcher
from must_tui.mib_source import MibLoadResult, format_mib_status, load_mib_async, mib_info_markdown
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
from must_tui.plugin_context import CommandContext
from must_tui.plugins import (
    LoadedPlugin,
    PluginCommand,
    activate_plugin,
    check_command_keys,
    commands_from_plugin,
    installed_plugins,
    parameter_groups_from_plugin,
)
from must_tui.profile import MissionProfile
from must_tui.search import MAX_FUZZY_MATCHES, match_options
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

WINDOW_KEYS = [
    ("F1", "show_help", "This help"),
    ("Ctrl+F", "focus_search", "Go to the search field"),
    ("Ctrl+M", "plot_marked", "Plot the marked parameters"),
    ("Ctrl+S", "open_save_dialog", "Save the plotted data as CSV"),
    ("F9", "show_mib_info", "MIB info: sources, versions, which source overrides which"),
    ("Esc", "stop_fetching", "Stop fetching (what arrived is plotted)"),
    ("Ctrl+Q", "close", "Quit"),
]
"""The window's own keys: (key, `MainWindow` method, description). Bound from here and listed in the help from
here, so the two can't differ."""

OTHER_KEYS = [
    ("Enter / double-click", "Plot the selected parameters (in the list)"),
    ("Ctrl-click / Shift-click", "Select several parameters (in the list)"),
    ("Space", "Mark the selected parameters, or unmark them when all are marked (in the list)"),
]
"""Keys of the widgets themselves, for the help."""

RESERVED_KEYS = frozenset(
    {key.lower() for key, _, _ in WINDOW_KEYS} | {"ctrl+a", "ctrl+c", "ctrl+v", "ctrl+x", "ctrl+y", "ctrl+z"}
)
"""Keys a plugin command can't have in the GUI: the window's own, and the text fields' editing keys."""

GUI_MIB_REFRESH_HINT = (
    "must-gui doesn't fetch remote MIB sources again yet: must-tui does (F5), and must-gui uses its cached copy "
    "at the next start."
)
"""The MIB info's line on refreshing (the TUI's says F5)."""

HELP_FILE = "data/gui-help.md"
"""The help (F1), in the package (`src/data/` in the repository)."""

WINDOW_MARGIN = 8
"""Pixels between the window's edges and its content (and between the two panes)."""

USER_GROUP_MARK = "★ "
"""Before the user's own groups in the group selector."""

GROUP_SELECT_MAX_ROWS = 20
"""Rows the group selector's dropdown shows at most; it scrolls for more."""

STATUS_MESSAGE_MS = 15_000
"""How long a summary stays in the status bar (a warning stays until the next message)."""


def help_markdown(plugin: LoadedPlugin | None, commands: dict[str, PluginCommand]) -> str:
    """The bundled help (`HELP_FILE`), with the keys (`WINDOW_KEYS`, `OTHER_KEYS`) and the active plugin's
    commands filled in."""

    text = importlib.resources.files("must_tui").joinpath(HELP_FILE).read_text(encoding="utf-8")
    rows = [(key, description) for key, _, description in WINDOW_KEYS] + OTHER_KEYS
    keys = "| Key | Does |\n| --- | --- |\n" + "\n".join(f"| {key} | {description} |" for key, description in rows)
    if plugin is None:
        plugin_part = "No plugin is active."
    elif not commands:
        plugin_part = f"Plugin {plugin.name} has no commands."
    else:
        header = f"Commands of plugin {plugin.name}:\n\n| Key | Command | Does |\n| --- | --- | --- |\n"
        plugin_part = header + "\n".join(
            f"| {qt_key(command.key) if command.key else '–'} | {command.title} | {command.help} |"
            for command in commands.values()
        )
    return text.replace("<!-- KEYS -->", keys).replace("<!-- PLUGIN_COMMANDS -->", plugin_part)


def qt_key(key: str) -> str:
    """A plugin command's key (Textual's id: `ctrl+g`, `f7`) as a `QKeySequence` string (`Ctrl+G`, `F7`)."""

    def part(name: str) -> str:
        is_function_key = name[:1] == "f" and name[1:].isdigit()
        return name.upper() if len(name) == 1 or is_function_key else name.capitalize()

    return "+".join(part(name) for name in key.split("+"))


MARKED_ROWS = 6
"""How many rows the Marked list shows before it scrolls (until the user drags the splitter above it)."""

CLEAR_MARKS_CONFIRM = 5
"""Clearing more marks than this asks first."""


class ParameterListModel(QAbstractListModel):
    """The labels shown in the parameter list. A `QListView` with uniform item sizes shows the whole catalog
    (~70k) at once, unlike the TUI's list, which has to stop at 500.

    Each entry has a checkbox: the parameter's mark (`catalog.marked`). `on_marks_changed` is called after the
    checkbox changed a mark."""

    def __init__(self, catalog: ParameterCatalog, on_marks_changed: Callable[[], None], parent=None) -> None:
        super().__init__(parent)
        self.labels: list[str] = []
        self.catalog = catalog
        self.on_marks_changed = on_marks_changed

    def set_labels(self, labels: list[str]) -> None:
        self.beginResetModel()
        self.labels = labels
        self.endResetModel()

    def rowCount(self, parent: QModelIndex = QModelIndex()) -> int:  # noqa: B008 (Qt's own signature)
        return 0 if parent.isValid() else len(self.labels)

    def data(self, index: QModelIndex, role: int = Qt.ItemDataRole.DisplayRole) -> Any:
        if not index.isValid():
            return None
        if role == Qt.ItemDataRole.DisplayRole:
            return self.labels[index.row()]
        if role == Qt.ItemDataRole.CheckStateRole:
            marked = self.catalog.is_marked(self.catalog.name_of(self.labels[index.row()]) or "")
            return Qt.CheckState.Checked if marked else Qt.CheckState.Unchecked
        return None

    def flags(self, index: QModelIndex) -> Qt.ItemFlag:
        return super().flags(index) | Qt.ItemFlag.ItemIsUserCheckable

    def setData(self, index: QModelIndex, value: Any, role: int = Qt.ItemDataRole.EditRole) -> bool:
        if not index.isValid() or role != Qt.ItemDataRole.CheckStateRole:
            return False
        name = self.catalog.name_of(self.labels[index.row()])
        if not name:
            return False
        self.catalog.set_mark(name, Qt.CheckState(value) == Qt.CheckState.Checked)
        self.dataChanged.emit(index, index, [Qt.ItemDataRole.CheckStateRole])
        self.on_marks_changed()
        return True

    def marks_changed(self) -> None:
        """Redraw every checkbox (after marks changed elsewhere)."""

        if self.labels:
            self.dataChanged.emit(self.index(0), self.index(len(self.labels) - 1), [Qt.ItemDataRole.CheckStateRole])


class ParameterListView(QListView):
    """The parameter list: Space marks the selected entries (Qt's own Space toggles only the current one)."""

    def __init__(self, on_space: Callable[[], None], parent=None) -> None:
        super().__init__(parent)
        self.on_space = on_space

    def keyPressEvent(self, event) -> None:
        if event.key() == Qt.Key.Key_Space and not event.modifiers():
            self.on_space()
            event.accept()
            return
        super().keyPressEvent(event)


class MainWindow(QMainWindow):
    def __init__(self, profile: MissionProfile) -> None:
        super().__init__()
        self.profile = profile
        self.offline = False
        self.save_directory: Path | None = None
        """The folder of the last CSV file saved in this session (`None`: the current folder). Never stored: each
        start begins in the current folder again."""
        self.plugin: LoadedPlugin | None = None
        self.mib = MibLoadResult()
        self.catalog = ParameterCatalog()
        self.user_groups = UserGroups(user_groups_path(None if profile.legacy else profile.name))
        """The user's own parameter groups (see `user_groups`), loaded in `start()`."""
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
        self.plugin_commands: dict[str, PluginCommand] = {}
        """The active plugin's commands by id (in the plugin button's menu)."""
        self._loop: asyncio.AbstractEventLoop | None = None
        """The (qasync) event loop, for `call_from_thread()`; set by `start()`."""
        self._markdown_dialogs: list[QDialog] = []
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
        # In the Fusion style, a dropdown shows every entry at once, as tall as the screen and without a scrollbar,
        # so the last groups (PLATO: 49 of them) couldn't be reached; `combobox-popup: 0` makes it respect
        # maxVisibleItems and scroll.
        self.group_select.setStyleSheet("QComboBox { combobox-popup: 0; }")
        self.group_select.setMaxVisibleItems(GROUP_SELECT_MAX_ROWS)
        self.group_select.currentIndexChanged.connect(self._group_changed)
        self.groups_menu = QMenu(self)
        self.groups_menu.setToolTipsVisible(True)
        self.groups_menu.aboutToShow.connect(self._fill_groups_menu)
        self.groups_button = QToolButton()
        self.groups_button.setText("Groups")
        self.groups_button.setToolTip("Your own parameter groups: make one from the marked parameters, and more")
        self.groups_button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.groups_button.setMenu(self.groups_menu)
        self.search_edit = QLineEdit()
        self.search_edit.setClearButtonEnabled(True)
        self.regex_box = QCheckBox("Regex")
        self.regex_box.setChecked(True)
        self.regex_box.setToolTip(
            "Ticked: the parameters a regular expression matches (name or descriptions, case-insensitive).\n"
            f"Unticked: fuzzy matching, the best {MAX_FUZZY_MATCHES} matches first (it ranks, it doesn't filter)."
        )
        self.regex_box.toggled.connect(lambda _checked: self._show_search_mode())
        self.match_label = QLabel("")
        self.list_model = ParameterListModel(self.catalog, self._marks_changed, self)
        self.list_view = ParameterListView(self.toggle_marks_selected)
        self.list_view.setModel(self.list_model)
        self.list_view.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.list_view.customContextMenuRequested.connect(self._show_list_menu)
        self.list_view.setUniformItemSizes(True)
        self.list_view.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.list_view.activated.connect(lambda _index: self.plot_selected())
        self.list_view.selectionModel().currentChanged.connect(
            lambda current, _previous: self._current_changed(self.list_model, current)
        )
        # The marked parameters, all of them (also outside the search and group), in marking order.
        self.marked_model = ParameterListModel(self.catalog, self._marks_changed, self)
        self.marked_view = ParameterListView(lambda: self.toggle_marks_selected(self.marked_view))
        self.marked_view.setModel(self.marked_model)
        self.marked_view.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.marked_view.customContextMenuRequested.connect(self._show_marked_menu)
        self.marked_view.setUniformItemSizes(True)
        self.marked_view.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.marked_view.activated.connect(lambda _index: self.plot_selected(self.marked_view))
        self.marked_view.selectionModel().currentChanged.connect(
            lambda current, _previous: self._current_changed(self.marked_model, current)
        )
        self.marked_title = QLabel("")
        self.marked_title.setStyleSheet("QLabel { font-weight: bold; }")
        self.fold_button = QToolButton()
        self.fold_button.setCheckable(True)
        self.fold_button.setAutoRaise(True)
        self.fold_button.setArrowType(Qt.ArrowType.DownArrow)
        self.fold_button.setToolTip("Fold the Marked list to this line, or unfold it")
        self.fold_button.toggled.connect(self._fold_marked)
        self.clear_marks_button = QPushButton("Clear")
        self.clear_marks_button.setToolTip(f"Unmark all (asks first for more than {CLEAR_MARKS_CONFIRM})")
        self.clear_marks_button.clicked.connect(self.ask_clear_marks)
        self.add_to_group_button = QPushButton("Add to group…")
        self.add_to_group_button.setToolTip("Add the marked parameters to one of your groups, or to a new one")
        self.add_to_group_button.clicked.connect(lambda: self._run("groups", self.add_marked_to_group()))
        self.plot_selected_button = QPushButton("Plot selected")
        self.plot_selected_button.setToolTip("Enter or double-click in the list; Ctrl/Shift-click selects several")
        self.plot_selected_button.clicked.connect(self.plot_selected)
        self.plot_marked_button = QPushButton("Plot marked")
        self.plot_marked_button.setToolTip(
            "Ctrl+M. Mark parameters with their checkbox, Space or the list's right-click menu; marks stay when\n"
            "the search or the group changes, so the marked parameters can come from several searches."
        )
        self.plot_marked_button.clicked.connect(self.plot_marked)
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

        # Top left: the plugin (a dropdown: switch plugin, its commands), and its parameter groups next to it.
        self.plugin_menu = QMenu(self)
        self.plugin_menu.setToolTipsVisible(True)
        self.use_plugin_menu = self.plugin_menu.addMenu("Use plugin")
        self.use_plugin_menu.aboutToShow.connect(self._fill_use_plugin_menu)
        self._command_actions: list = []
        self.plugin_button = QToolButton()
        self.plugin_button.setText("No plugin")
        self.plugin_button.setToolTip("Switch plugin, and the active plugin's commands")
        self.plugin_button.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.plugin_button.setMenu(self.plugin_menu)
        top_row = QHBoxLayout()
        top_row.addWidget(self.plugin_button, 0, Qt.AlignmentFlag.AlignLeft)  # its own width, also without groups
        top_row.addWidget(self.group_select, 1)
        top_row.addWidget(self.groups_button)

        search_row = QHBoxLayout()
        search_row.addWidget(self.search_edit, 1)
        search_row.addWidget(self.regex_box)
        list_panel = QWidget()
        list_layout = QVBoxLayout(list_panel)
        list_layout.setContentsMargins(0, 0, 0, 0)
        list_layout.addLayout(top_row)
        list_layout.addLayout(search_row)
        marked_header = QHBoxLayout()
        marked_header.setContentsMargins(0, 0, 0, 0)
        marked_header.addWidget(self.fold_button)
        marked_header.addWidget(self.marked_title, 1)
        marked_header.addWidget(self.plot_marked_button)
        marked_header.addWidget(self.add_to_group_button)
        marked_header.addWidget(self.clear_marks_button)
        self.marked_header = QWidget()
        self.marked_header.setLayout(marked_header)
        self.marked_panel = QWidget()
        marked_layout = QVBoxLayout(self.marked_panel)
        marked_layout.setContentsMargins(0, 0, 0, 0)
        marked_layout.setSpacing(2)
        marked_layout.addWidget(self.marked_header)
        marked_layout.addWidget(self.marked_view, 1)
        # The results with their count, and below them the Marked list: a first mark shortens the results at the
        # bottom instead of shifting them down (user: shifting was confusing).
        results_panel = QWidget()
        results_layout = QVBoxLayout(results_panel)
        results_layout.setContentsMargins(0, 0, 0, 0)
        results_layout.addWidget(self.list_view, 1)
        list_row = QHBoxLayout()
        list_row.addWidget(self.match_label, 1)
        list_row.addWidget(self.plot_selected_button)
        results_layout.addLayout(list_row)
        self.lists_splitter = QSplitter(Qt.Orientation.Vertical)
        self.lists_splitter.setChildrenCollapsible(False)
        self.lists_splitter.addWidget(results_panel)
        self.lists_splitter.addWidget(self.marked_panel)
        self.lists_splitter.setStretchFactor(0, 1)
        self.lists_splitter.setStretchFactor(1, 0)
        self.lists_splitter.splitterMoved.connect(self._marked_panel_moved)
        self._marked_auto_size = True
        """The Marked list's height follows the number of marks, until the user drags the splitter."""
        list_layout.addWidget(self.lists_splitter, 1)
        self._show_search_mode()
        self._show_marks()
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
        self.y_range_button = QPushButton("Y range…")
        self.y_range_button.setToolTip("Set the Y-axis range (pan and zoom change it again), or fit it to the data")
        self.y_range_button.clicked.connect(self.open_y_range_dialog)
        self._y_range_dialog: YRangeDialog | None = None
        self.save_button = QPushButton("Save CSV…")
        self.save_button.setToolTip("Save the plotted data as a CSV file (Ctrl+S)")
        self.save_button.clicked.connect(self.open_save_dialog)
        self._save_dialog: SaveDataDialog | None = None
        clear_button = QPushButton("Clear plot")
        clear_button.clicked.connect(self.clear_plot)
        self.help_button = QPushButton("Help")
        self.help_button.setToolTip("Help (F1)")
        self.help_button.clicked.connect(self.show_help)
        self._help_dialog: QDialog | None = None
        self._mib_dialog: QDialog | None = None

        time_row = QHBoxLayout()
        time_row.addWidget(QLabel("Start"))
        time_row.addWidget(self.start_edit)
        time_row.addWidget(QLabel("End"))
        time_row.addWidget(self.end_edit)
        time_row.addWidget(apply_button)
        time_row.addWidget(self.range_button)
        time_row.addStretch(1)
        time_row.addWidget(self.points_box)
        time_row.addWidget(self.y_range_button)
        time_row.addWidget(self.save_button)
        time_row.addWidget(clear_button)
        time_row.addWidget(self.help_button)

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
        splitter.setHandleWidth(WINDOW_MARGIN)
        central = QWidget()
        central_layout = QVBoxLayout(central)
        central_layout.setContentsMargins(WINDOW_MARGIN, WINDOW_MARGIN, WINDOW_MARGIN, 0)  # the status bar below
        central_layout.addWidget(splitter)
        self.setCentralWidget(central)


        self.status_label = QLabel("")
        self.status_label.setTextFormat(Qt.TextFormat.RichText)
        self.status_label.linkActivated.connect(lambda _link: self.show_mib_info())  # the MIB part: F9
        self.statusBar().addPermanentWidget(self.status_label)
        self.statusBar().setContentsMargins(WINDOW_MARGIN, 0, WINDOW_MARGIN, 0)

        for key, method, _description in WINDOW_KEYS:
            # Looked up when pressed (tests replace e.g. fetcher.stop_all).
            QShortcut(QKeySequence(key), self, activated=lambda method=method: getattr(self, method)())

    # --- startup ----------------------------------------------------------------------------------------------

    async def start(self) -> None:
        """Log in, load the plugin, MIB and parameter catalog, then fill the list (the TUI's loading screen)."""

        self._startup_warnings = []
        self._loop = asyncio.get_running_loop()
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
            for warning in self._apply_plugin_commands():
                self._message(warning, "warning")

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
        await asyncio.to_thread(self.user_groups.load)
        if self.user_groups.warning:
            self._message(self.user_groups.warning, "warning")
        await self._apply_catalog()
        # The progress messages above replaced each warning at once: show them again, together.
        warnings, self._startup_warnings = self._startup_warnings, None
        if warnings:
            self._message(" · ".join(warnings), "warning", logged=True)
        else:
            self._message(f"Ready: {len(self.catalog.all_labels):,} parameters.")

    async def _apply_catalog(self) -> None:
        """Rebuild the list for the catalog, MIB and plugin (descriptions, derived parameters, groups)."""

        if self.plugin is not None:
            await self._apply_plugin_parameters()
        self.catalog.set_user_groups(self.user_groups.groups)
        self.catalog.rebuild(self._describe())  # drops marks of parameters that are gone
        self._marks_changed()
        self._update_group_select()
        self._update_status()
        await self._search()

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

    # --- plugin commands ------------------------------------------------------------------------------------

    def _apply_plugin_commands(self) -> list[str]:
        """Put the active plugin's commands in the plugin button's menu, with their keys; returns a message per key
        refused."""

        for action in self._command_actions:
            self.plugin_menu.removeAction(action)
            action.deleteLater()
        self._command_actions = []
        commands: list[PluginCommand] = []
        warnings: list[str] = []
        if self.plugin is not None:
            commands, warnings = check_command_keys(
                commands_from_plugin(self.plugin), RESERVED_KEYS, self.plugin.name, where="the plugin button's menu"
            )
        self.plugin_commands = {command.id: command for command in commands}
        if commands:
            self._command_actions.append(self.plugin_menu.addSeparator())
        for command in commands:
            # Its key works while the menu is closed too: tested (test_a_commands_key_works_without_opening_the_menu).
            action = self.plugin_menu.addAction(command.title)
            self._command_actions.append(action)
            if command.key:
                action.setShortcut(QKeySequence(qt_key(command.key)))
            if command.help:
                action.setToolTip(command.help)
                action.setStatusTip(command.help)
            action.triggered.connect(
                lambda _checked=False, command_id=command.id: self.start_plugin_command(command_id)
            )
        self.plugin_button.setText(f"Plugin: {self.plugin.name}" if self.plugin is not None else "No plugin")
        return warnings

    def _fill_use_plugin_menu(self) -> None:
        """The installed plugins (from their entry points: nothing is imported) and "No plugin"; the active one
        checked."""

        menu = self.use_plugin_menu
        menu.clear()
        group = QActionGroup(menu)
        names = [None, *dict.fromkeys(info.name for info in installed_plugins())]
        for name in names:
            action = menu.addAction(name or "No plugin")
            action.setCheckable(True)
            action.setChecked(name == self.profile.plugin)
            group.addAction(action)
            action.triggered.connect(lambda _checked=False, name=name: self._run("plugin", self.switch_plugin(name)))

    async def switch_plugin(self, name: str | None) -> bool:
        """Make plugin `name` (an entry-point name; `None` = no plugin) the active one until must-gui stops (the
        config isn't changed). When it can't be loaded, the current one stays and the error is shown."""

        if name == self.profile.plugin:
            return True
        profile = dataclasses.replace(self.profile, plugin=name)
        plugin, error = await asyncio.to_thread(activate_plugin, profile) if name else (None, None)
        if error:
            self._message(error, "warning")
            return False
        self.profile, self.plugin = profile, plugin
        self.catalog.group = None
        self.catalog.groups = {}
        old_derived, self.catalog.derived = set(self.catalog.derived), {}
        if old_derived:
            # Not MUST's: a reload would ask MUST for them. A fetch running for one is stopped with the rest.
            self._cancel("plot", "reload")
            if self.plot_model.remove(old_derived):
                self.plot_canvas.draw_model()
        warnings = self._apply_plugin_commands()
        await self._apply_catalog()
        if self.info_name is not None and self.info_name not in self.catalog.names():
            self.info_name = None  # a derived parameter of the previous plugin
        self._render_info()
        active = f"Plugin {plugin.name} is" if plugin is not None else "No plugin is"
        self._message(" · ".join([f"{active} active until must-gui stops.", *warnings]),
                      "warning" if warnings else "information")
        return True

    def start_plugin_command(self, command_id: str) -> asyncio.Task:
        return self._run("plugin-command", self.run_plugin_command(command_id))

    async def run_plugin_command(self, command_id: str) -> None:
        """Run a plugin command: a plain function on a worker thread, an `async` one on the loop. Errors are shown,
        and the command stays (as in the TUI)."""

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
        except Exception as exc:  # a plugin bug must not break must-gui
            log.error(f"Plugin {plugin.name}: command {command.id} failed: {exc!r}")
            self._message(f"Plugin {plugin.name}: '{command.title}' failed: {exc}", "warning", logged=True)

    # What `CommandContext` uses of the front-end (see its module docstring).

    @property
    def selected_parameter(self) -> str | None:
        """The parameter in the info panel: the list's current one, or the one `select_parameter()` picked."""
        return self.info_name

    def call_from_thread(self, function: Callable, *args):
        """Run `function(*args)` on the Qt thread (the event loop's) from a worker thread; returns its result, raises
        its exception."""

        if self._loop is None:
            raise RuntimeError("must-gui hasn't started yet")

        async def call():
            return function(*args)

        return asyncio.run_coroutine_threadsafe(call(), self._loop).result()

    def notify(self, message: str, title: str | None = None, severity: str = "information") -> None:
        text = f"{title}: {message}" if title else message
        self._message(text, "information" if severity == "information" else "warning")

    def show_plugin_markdown(self, title: str, markdown: str) -> QDialog:
        """Show Markdown in a dialog of its own; the main window stays usable."""

        dialog = QDialog(self)
        dialog.setWindowTitle(title)
        dialog.resize(700, 500)
        browser = QTextBrowser()
        browser.setOpenExternalLinks(True)
        browser.setMarkdown(markdown)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        buttons.rejected.connect(dialog.close)
        layout = QVBoxLayout(dialog)
        layout.addWidget(browser)
        layout.addWidget(buttons)
        dialog.finished.connect(lambda _result: self._markdown_dialogs.remove(dialog))
        self._markdown_dialogs.append(dialog)
        dialog.show()
        return dialog

    # --- the window's keys (see WINDOW_KEYS) ------------------------------------------------------------------

    def show_help(self) -> None:
        """The help (F1), in a window of its own; again F1 brings it to the front."""

        if self._help_dialog is not None and self._help_dialog.isVisible():
            self._help_dialog.raise_()
            self._help_dialog.activateWindow()
            return
        self._help_dialog = self.show_plugin_markdown("MUST GUI help", help_markdown(self.plugin, self.plugin_commands))
        self._help_dialog.resize(760, 700)

    def show_mib_info(self) -> None:
        """The MIB info (F9, or the MIB in the status bar): what is loaded, from where, which version, and which
        source overrides which. In a window of its own; again F9 shows it up to date, in front."""

        markdown = mib_info_markdown(self.profile, self.mib, GUI_MIB_REFRESH_HINT)
        if self._mib_dialog is not None and self._mib_dialog.isVisible():
            self._mib_dialog.findChild(QTextBrowser).setMarkdown(markdown)
            self._mib_dialog.raise_()
            self._mib_dialog.activateWindow()
            return
        self._mib_dialog = self.show_plugin_markdown("MIB info", markdown)
        self._mib_dialog.resize(760, 600)

    def focus_search(self) -> None:
        self.search_edit.setFocus()
        self.search_edit.selectAll()

    def stop_fetching(self) -> None:
        self.fetcher.stop_all()

    def select_parameter(self, mib_name: str) -> None:
        """Pick `mib_name` as in the list: its info and metadata, and its plot. Raises `ValueError` for a name
        that isn't a parameter."""

        if mib_name not in self.catalog.names():
            raise ValueError(f"There is no parameter '{mib_name}'.")
        shown = [row for row, label in enumerate(self.list_model.labels) if self.catalog.name_of(label) == mib_name]
        if shown:
            self.list_view.setCurrentIndex(self.list_model.index(shown[0]))  # shows its info
        else:
            self.show_parameter_info(mib_name)
        self._run("plot", self.plot_parameters([mib_name]))

    def select_group(self, name: str | None) -> None:
        """Select parameter group `name` (`None`: all parameters)."""

        if name is not None and name not in self.catalog.groups:
            raise ValueError(f"There is no parameter group '{name}'.")
        self.group_select.setCurrentIndex(max(0, self.group_select.findData(name)) if name is not None else 0)

    def set_time_range_from_plugin(self, time_range: TimeRange) -> None:
        """Apply `time_range` (from a plugin command) as if typed in the time range fields."""

        time_range = TimeRange(naive_utc(time_range.start), naive_utc(time_range.end))
        if not time_range.is_valid():
            raise ValueError(f"The start ({time_range.start}) must be before the end ({time_range.end}).")
        if time_range != self.time_range:
            self.set_time_range(time_range)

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
                if generation == self._search_generation:  # e.g. half-typed: the list stays as it was
                    self._show_matches(f"Invalid regex: {exc}", error=True)
                return
        if generation != self._search_generation or fields is not self.catalog.search_fields:
            return  # a newer search, or the list changed meanwhile
        self.list_model.set_labels([labels[index] for index in indices])
        total = len(labels)
        if not text:
            self._show_matches(f"{total:,} parameters")
        elif self.regex_box.isChecked():
            self._show_matches(f"{len(indices):,} of {total:,}")
        else:  # fuzzy matching ranks: there are (nearly) always MAX_FUZZY_MATCHES, the count says little
            self._show_matches(f"best {len(indices):,} of {total:,} (fuzzy)")

    def _show_matches(self, text: str, error: bool = False) -> None:
        self.match_label.setText(text)
        self.match_label.setStyleSheet("QLabel { color: #c0392b; }" if error else "")

    def _show_search_mode(self) -> None:
        """Say in the search field which kind of search it does."""

        if self.regex_box.isChecked():
            self.search_edit.setPlaceholderText("Search parameters: regular expression…")
        else:
            self.search_edit.setPlaceholderText(f"Search parameters: fuzzy, best {MAX_FUZZY_MATCHES} first…")

    def _update_group_select(self) -> None:
        sizes = self.catalog.group_sizes()
        select = self.group_select
        select.blockSignals(True)
        select.clear()
        select.addItem(f"All parameters ({len(self.catalog.all_labels):,})", None)
        user = [(name, size) for name, size in sizes if self.catalog.is_user_group(name)]
        plugin = [(name, size) for name, size in sizes if not self.catalog.is_user_group(name)]
        for name, size in user:
            select.addItem(f"{USER_GROUP_MARK}{name} ({size:,})", name)
        if user and plugin:
            select.insertSeparator(select.count())
        for name, size in plugin:
            select.addItem(f"{name} ({size:,})", name)
        select.setCurrentIndex(max(0, select.findData(self.catalog.group)) if self.catalog.group else 0)
        select.blockSignals(False)
        select.setVisible(bool(sizes))

    def _group_changed(self, _index: int) -> None:
        self.catalog.group = self.group_select.currentData()
        self.catalog.apply_group_filter()
        self._run("search", self._search(), exclusive=True)

    def selected_names(self, view: QListView | None = None) -> list[str]:
        """The MIB names of the selected entries of `view` (the parameter list, or the Marked list), in its order."""

        view = view or self.list_view
        labels = view.model().labels
        rows = sorted(index.row() for index in view.selectionModel().selectedRows())
        names = (self.catalog.name_of(labels[row]) for row in rows if row < len(labels))
        return [name for name in names if name]

    def _current_changed(self, model: ParameterListModel, current: QModelIndex) -> None:
        if current.isValid() and current.row() < len(model.labels):
            name = self.catalog.name_of(model.labels[current.row()])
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
            self.plot_canvas.new_home()  # a time range set by the user: Home returns to it, not to an older one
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

    def plot_selected(self, view: QListView | None = None) -> None:
        names = self.selected_names(view)
        if names:
            self._run("plot", self.plot_parameters(names))

    def plot_marked(self) -> None:
        """Plot the marked parameters (the marks stay)."""

        if not self.catalog.marked:
            self._message("No parameters are marked: mark them with their checkbox, Space, or the list's menu.")
            return
        self._run("plot", self.plot_parameters(list(self.catalog.marked)))

    # --- marks (catalog.marked) -----------------------------------------------------------------------------------

    def _shown_names(self) -> list[str]:
        names = (self.catalog.name_of(label) for label in self.list_model.labels)
        return [name for name in names if name]

    def set_marks(self, names: list[str], mark: bool) -> int:
        """Mark or unmark `names`; returns how many changed."""

        changed = sum(self.catalog.set_mark(name, mark) for name in names)
        if changed:
            self._marks_changed()
        return changed

    def toggle_marks_selected(self, view: QListView | None = None) -> None:
        """Space: mark the selected parameters, or unmark them when all of them are marked."""

        names = self.selected_names(view)
        if names:
            self.set_marks(names, not all(self.catalog.is_marked(name) for name in names))

    def clear_marks(self) -> None:
        if self.catalog.clear_marks():
            self._marks_changed()

    def ask_clear_marks(self) -> None:
        """Unmark all; asks first for more than `CLEAR_MARKS_CONFIRM` marks."""

        count = len(self.catalog.marked)
        if count <= CLEAR_MARKS_CONFIRM:
            self.clear_marks()
            return

        async def confirmed() -> None:
            if await self.ask("Clear marks?", f"Unmark all {count} marked parameters?"):
                self.clear_marks()

        self._run("clear-marks", confirmed(), exclusive=True)

    def _marks_changed(self) -> None:
        self.list_model.marks_changed()
        self._show_marks()
        # Not now: unticking a checkbox in the Marked list calls this from inside that list's own event handling,
        # where resetting its model is asking for trouble.
        QTimer.singleShot(0, self._refresh_marked)

    def _refresh_marked(self) -> None:
        """Fill the Marked list with the marked parameters, in marking order."""

        labels = [self.catalog.label_of(name) for name in self.catalog.marked]
        labels = [label for label in labels if label]
        if labels != self.marked_model.labels:
            self.marked_model.set_labels(labels)
        self._size_marked_panel()

    def _show_marks(self) -> None:
        count = len(self.catalog.marked)
        self.marked_title.setText(f"Marked ({count:,})")
        self.plot_marked_button.setEnabled(bool(count))
        self.clear_marks_button.setEnabled(bool(count))
        if bool(count) != self.marked_panel.isVisibleTo(self):
            self.marked_panel.setVisible(bool(count))
            self._size_marked_panel()

    def _fold_marked(self, folded: bool) -> None:
        self.fold_button.setArrowType(Qt.ArrowType.RightArrow if folded else Qt.ArrowType.DownArrow)
        self.marked_view.setVisible(not folded)
        self._size_marked_panel()

    def _marked_panel_moved(self, _position: int, _index: int) -> None:
        self._marked_auto_size = False  # the user chose a height: keep it

    def _size_marked_panel(self) -> None:
        """The Marked list as high as its rows (at most `MARKED_ROWS`), or just its header when folded."""

        if not self.marked_panel.isVisibleTo(self):
            return
        header = self.marked_header.sizeHint().height()
        if self.fold_button.isChecked():
            self.marked_panel.setMaximumHeight(header)
            wanted = header
        else:
            self.marked_panel.setMaximumHeight(16_777_215)  # QWIDGETSIZE_MAX
            if not self._marked_auto_size:
                return
            row = self.marked_view.sizeHintForRow(0) if self.marked_model.labels else self.fontMetrics().height()
            rows = max(1, min(len(self.marked_model.labels), MARKED_ROWS))
            wanted = header + 2 + rows * row + 2 * self.marked_view.frameWidth() + 2
        total = sum(self.lists_splitter.sizes())
        if total > wanted:
            self.lists_splitter.setSizes([total - wanted, wanted])

    def _show_marked_menu(self, position) -> None:
        selected = self.selected_names(self.marked_view)
        marked = len(self.catalog.marked)
        menu = QMenu(self)
        action = menu.addAction(f"Unmark selected ({len(selected):,})", lambda: self.set_marks(selected, False))
        action.setEnabled(bool(selected))
        action = menu.addAction(f"Plot selected ({len(selected):,})", lambda: self.plot_selected(self.marked_view))
        action.setEnabled(bool(selected))
        menu.addSeparator()
        menu.addAction("Plot marked\tCtrl+M", self.plot_marked).setEnabled(bool(marked))
        menu.addAction("Add marked to group…", lambda: self._run("groups", self.add_marked_to_group())) \
            .setEnabled(bool(marked))
        menu.addAction(f"Clear all marks ({marked:,})", self.ask_clear_marks).setEnabled(bool(marked))
        menu.popup(self.marked_view.viewport().mapToGlobal(position))

    def _show_list_menu(self, position) -> None:
        selected = self.selected_names()
        shown = len(self.list_model.labels)
        marked = len(self.catalog.marked)
        menu = QMenu(self)
        action = menu.addAction(f"Mark selected ({len(selected):,})", lambda: self.set_marks(selected, True))
        action.setEnabled(bool(selected))
        action = menu.addAction(f"Unmark selected ({len(selected):,})", lambda: self.set_marks(selected, False))
        action.setEnabled(bool(selected))
        menu.addSeparator()
        action = menu.addAction(f"Mark all shown ({shown:,})", lambda: self.set_marks(self._shown_names(), True))
        action.setEnabled(bool(shown))
        action = menu.addAction(f"Unmark all shown ({shown:,})", lambda: self.set_marks(self._shown_names(), False))
        action.setEnabled(bool(shown))
        action = menu.addAction(f"Clear all marks ({marked:,})", self.ask_clear_marks)
        action.setEnabled(bool(marked))
        menu.addSeparator()
        action = menu.addAction("Plot marked\tCtrl+M", self.plot_marked)
        action.setEnabled(bool(marked))
        group = self.catalog.group
        if self.catalog.is_user_group(group):
            menu.addSeparator()
            action = menu.addAction(f"Remove selected from '{group}' ({len(selected):,})",
                                    self.remove_selected_from_group)
            action.setEnabled(bool(selected))
        menu.popup(self.list_view.viewport().mapToGlobal(position))

    # --- the user's groups (user_groups) ----------------------------------------------------------------------

    def _fill_groups_menu(self) -> None:
        menu = self.groups_menu
        menu.clear()
        marked = len(self.catalog.marked)
        menu.addAction("Mark by name…", lambda: self._run("groups", self.ask_mark_by_names())).setToolTip(
            "Mark parameters by their MIB names or mnemonics: paste a list"
        )
        action = menu.addAction(f"Add marked to group… ({marked:,})",
                                lambda: self._run("groups", self.add_marked_to_group()))
        action.setEnabled(bool(marked))
        menu.addSeparator()
        group = self.catalog.group
        if self.catalog.is_user_group(group):
            selected = len(self.selected_names())
            action = menu.addAction(f"Remove selected from '{group}' ({selected:,})", self.remove_selected_from_group)
            action.setEnabled(bool(selected))
            menu.addAction(f"Rename '{group}'…", lambda: self._run("groups", self.rename_group()))
            menu.addAction(f"Delete '{group}'…", lambda: self._run("groups", self.delete_group()))
        else:
            action = menu.addAction("Select one of your groups (★) to change it")
            action.setEnabled(False)

    async def ask_text(self, title: str, label: str, text: str = "", items: list[str] | None = None,
                       multiline: bool = False) -> str | None:
        """Ask for a text (`items`: an editable choice of these); `None` when cancelled. Not `exec()`: see `ask()`."""

        dialog = QInputDialog(self)
        dialog.setWindowTitle(title)
        dialog.setLabelText(label)
        if items is not None:
            dialog.setComboBoxItems(items)
            dialog.setComboBoxEditable(True)
        if multiline:
            dialog.setOption(QInputDialog.InputDialogOption.UsePlainTextEditForTextInput)
            dialog.resize(500, 400)
        dialog.setTextValue(text)
        answer: asyncio.Future[str | None] = asyncio.get_event_loop().create_future()

        def finished(result: int) -> None:
            if not answer.done():
                answer.set_result(dialog.textValue() if result == QDialog.DialogCode.Accepted else None)

        dialog.finished.connect(finished)
        self._input_dialog = dialog  # for the tests
        dialog.open()
        try:
            return await answer
        finally:
            dialog.deleteLater()

    async def ask_mark_by_names(self) -> None:
        text = await self.ask_text(
            "Mark by name",
            "MIB names (CNAA0970) or mnemonics (NC01_PRT1), one per line or separated by spaces or commas:",
            multiline=True,
        )
        if text is not None:
            self.mark_by_names(text)

    def mark_by_names(self, text: str) -> Summary:
        """Mark the parameters named in `text` (see `ParameterCatalog.resolve_names()`); the summary says what
        wasn't found and which mnemonics gave several parameters."""

        resolved = self.catalog.resolve_names(text)
        added = self.set_marks(resolved.names, True)
        parts = [f"Marked {added:,} parameter(s) ({len(resolved.names):,} found, {len(self.catalog.marked):,} "
                 "marked in all)."]
        if resolved.unknown:
            parts.append("Not found: " + ", ".join(resolved.unknown) + ".")
        if resolved.ambiguous:
            parts.append("Several parameters for: " + "; ".join(
                f"{word} ({', '.join(names)})" for word, names in resolved.ambiguous.items()) + ".")
        summary = Summary(" ".join(parts), "warning" if resolved.unknown or not resolved.names else "information")
        self._message(summary.message, summary.severity)
        return summary

    async def add_marked_to_group(self, name: str | None = None) -> None:
        """Add the marked parameters to group `name` (asked when `None`), creating it when it is new."""

        marked = list(self.catalog.marked)
        if not marked:
            self._message("No parameters are marked: mark them first (checkbox, Space, or Groups → Mark by name).")
            return
        if name is None:
            mine = list(self.user_groups.groups)
            current = self.catalog.group if self.catalog.is_user_group(self.catalog.group) else ""
            items = [current] + [group for group in mine if group != current] if current else [""] + mine
            name = await self.ask_text(
                "Add to group", f"Add the {len(marked):,} marked parameter(s) to the group (pick one, or type a new "
                "name):", items=items)
            if name is None:
                return
        try:
            group, added = self.user_groups.add(name, marked, reserved=self.catalog.plugin_groups)
        except ValueError as exc:
            self._message(str(exc), "warning")
            return
        self._user_groups_changed()
        size = len(self.user_groups.groups[group])
        self._message(f"Added {added:,} parameter(s) to your group '{group}' ({size:,} in it). The marks stay.")

    def remove_selected_from_group(self) -> None:
        group, names = self.catalog.group, self.selected_names()
        if not self.catalog.is_user_group(group) or not names:
            return
        try:
            removed = self.user_groups.remove(group, names)
        except ValueError as exc:
            self._message(str(exc), "warning")
            return
        self._user_groups_changed()
        self._message(f"Removed {removed:,} parameter(s) from your group '{group}'.")

    async def rename_group(self) -> None:
        group = self.catalog.group
        if not self.catalog.is_user_group(group):
            return
        new_name = await self.ask_text("Rename group", f"New name for your group '{group}':", text=group)
        if new_name is None or new_name.strip() == group:
            return
        try:
            new_name = self.user_groups.rename(group, new_name, reserved=self.catalog.plugin_groups)
        except ValueError as exc:
            self._message(str(exc), "warning")
            return
        self.catalog.group = new_name
        self._user_groups_changed()
        self._message(f"Renamed your group '{group}' to '{new_name}'.")

    async def delete_group(self) -> None:
        group = self.catalog.group
        if not self.catalog.is_user_group(group):
            return
        size = len(self.user_groups.groups.get(group, []))
        if not await self.ask("Delete group?", f"Delete your group '{group}' ({size:,} parameters)? The parameters "
                              "stay, only the group goes."):
            return
        try:
            self.user_groups.delete(group)
        except ValueError as exc:
            self._message(str(exc), "warning")
            return
        self._user_groups_changed()
        self._message(f"Deleted your group '{group}'.")

    def _user_groups_changed(self) -> None:
        """Show the user's groups as `user_groups` has them now (a deleted selected group: back to all)."""

        self.catalog.set_user_groups(self.user_groups.groups)
        self.catalog.apply_group_filter()
        self._update_group_select()
        self._run("search", self._search(), exclusive=True)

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

    # --- saving as CSV --------------------------------------------------------------------------------------------

    def open_save_dialog(self) -> None:
        """Ask where to save the plotted data, and whether to fetch each parameter's full data range for it."""

        names = self.plot_model.names()
        if not names:
            self._message("Nothing is plotted: there is no data to save.")
            return
        if self._save_dialog is not None and self._save_dialog.isVisible():
            self._save_dialog.raise_()
            return
        default_path = str((self.save_directory or Path.cwd()) / default_file_name(names, self.time_range))
        samples = export_data(self.plot_model.series).count
        can_fetch = not self.offline and self.fetcher.ctx.authenticated
        dialog = SaveDataDialog(default_path, samples, len(names), can_fetch,
                                lambda path, full: self._run("save", self.save_csv(path, full), exclusive=True), self)

        def finished(_result: int) -> None:
            if self._save_dialog is dialog:
                self._save_dialog = None
            dialog.deleteLater()

        dialog.finished.connect(finished)
        self._save_dialog = dialog
        dialog.open()

    async def save_csv(self, path: str, full_range: bool = False) -> Summary | None:
        """Save the plotted parameters' samples to `path` (see `csv_export`): those fetched for the plot, or with
        `full_range` each parameter's whole data range, fetched from MUST again."""

        target = Path(path).expanduser()
        if target.is_dir():
            self._message(f"{target} is a directory: enter a file name.", "warning")
            return None
        if target.exists() and not await self.ask("Overwrite?", f"{target} exists. Overwrite it?"):
            return None
        names = self.plot_model.names()
        left_out: dict[str, str] = {}
        incomplete: list[str] = []
        if full_range:
            with self.fetcher.stoppable(f"Fetching the full data range of {len(names)} parameter(s)…") as (
                stop, set_progress
            ):
                fetched = await fetch_full_ranges(self.fetcher, names, stop, set_progress)
            data, left_out, incomplete = fetched.data, fetched.left_out, fetched.incomplete
        else:
            data = export_data(self.plot_model.series)
        if not data.count:
            self._message("No samples to save" + (f" ({'; '.join(f'{n}: {w}' for n, w in left_out.items())})."
                                                   if left_out else "."), "warning")
            return None
        try:
            rows = await asyncio.to_thread(write_csv, target, data)
        except OSError as exc:
            self._message(f"Saving {target} failed: {exc}", "warning")
            return None
        self.save_directory = target.resolve().parent  # proposed next time, in this session
        summary = save_summary(target, rows, len(data.samples), left_out, incomplete)
        self._message(summary.message, summary.severity)
        return summary

    # --- Y range -------------------------------------------------------------------------------------------

    def open_y_range_dialog(self) -> None:
        """Set the Y range once (like typing a time range), prefilled with the Y range shown now."""

        if self._y_range_dialog is not None and self._y_range_dialog.isVisible():
            self._y_range_dialog.raise_()
            return
        current = tuple(self.plot_canvas.axes.get_ylim()) if self.plot_model.series else None
        dialog = YRangeDialog(current, self.set_y_range, self)

        def finished(_result: int) -> None:
            if self._y_range_dialog is dialog:
                self._y_range_dialog = None
            dialog.deleteLater()

        dialog.finished.connect(finished)
        self._y_range_dialog = dialog
        dialog.open()

    def set_y_range(self, limits: tuple[float, float] | str) -> None:
        """Show Y from low to high (`limits`), or fit it to the data again (`AUTO`)."""

        if limits == AUTO:
            self.plot_canvas.auto_y_range()
        else:
            self.plot_canvas.set_y_range(*limits)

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
        mib = html.escape(format_mib_status(self.mib))
        self.status_label.setText(
            html.escape(f"{self.profile.name} ({self.profile.data_provider}) · {connection} · {count:,} parameters · ")
            + f'<a href="mib">{mib}</a>' + html.escape(plugin)
        )
        self.status_label.setToolTip("Click the MIB part (or press F9) for the MIB's sources and versions")

    # --- tasks ------------------------------------------------------------------------------------------------

    def _run(self, name: str, coroutine: Coroutine, exclusive: bool = False) -> asyncio.Task:
        """Run `coroutine` as a task; `exclusive` cancels a running task of the same `name` first.

        An exception is logged and shown, never lost.
        """

        if exclusive:
            self._cancel(name)
        task = asyncio.get_event_loop().create_task(coroutine, name=name)
        self._tasks[name] = task
        self._background.add(task)
        task.add_done_callback(self._task_done)
        return task

    def _cancel(self, *names: str) -> None:
        """Cancel every running task of these names."""

        for task in list(self._background):
            if task.get_name() in names and not task.done():
                task.cancel()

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
