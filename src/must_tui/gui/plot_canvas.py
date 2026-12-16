"""The plot of the Qt window: Matplotlib embedded in Qt, drawing a `PlotModel`."""

from __future__ import annotations

import datetime
from collections.abc import Callable

import matplotlib.dates as mdates
from matplotlib.backends.backend_qtagg import FigureCanvasQTAgg, NavigationToolbar2QT
from matplotlib.figure import Figure
from PySide6.QtCore import QSize, QTimer, Signal
from PySide6.QtGui import QFontInfo
from PySide6.QtWidgets import QVBoxLayout, QWidget

from must_tui.datetimes import TimeRange
from must_tui.plot_model import PlotModel
from must_tui.plotting import legend_label

TITLE_SCALE = 1.15
"""The plot title's size relative to the window's text."""

VIEW_CHANGE_DEBOUNCE_MS = 300
"""Milliseconds after the last pan/zoom with the toolbar before `view_changed` is emitted."""


class PlotCanvas(QWidget):
    """Draws a `PlotModel`; the Matplotlib toolbar pans and zooms it.

    After the user changed the time axis (toolbar pan/zoom, home/back/forward), `view_changed` is emitted with the
    range now shown (naive UTC, whole seconds), once the changes stop for `VIEW_CHANGE_DEBOUNCE_MS`.

    The Y range chosen with pan/zoom or `set_y_range()` (`view_ylimits`) stays when the same parameters are drawn
    again (Points only, a reload for a new time range); `auto_y_range()` or plotting other parameters makes it
    automatic again. The toolbar itself works as Matplotlib's always does. A Y range in the model
    (`PlotModel.ylimits`, which the GUI doesn't set) would win over it.
    """

    view_changed = Signal(object)
    """The time range shown after the user panned or zoomed (a `TimeRange`)."""

    def __init__(self, model: PlotModel, describe: Callable[[str], str] | None = None, parent=None) -> None:
        super().__init__(parent)
        self.model = model
        self._describe = describe
        self.points_only = False
        self.figure = Figure(layout="constrained")
        self.canvas = FigureCanvasQTAgg(self.figure)
        self.view_ylimits: tuple[float, float] | None = None
        """The Y range chosen with the toolbar, for the plotted parameters `_view_names`; `None`: automatic."""
        self._view_names: list[str] = []
        self._drawn_names: list[str] | None = None
        self.toolbar = NavigationToolbar2QT(self.canvas, self)
        # Matplotlib's icons are 24 px, in a 39 px toolbar: far bigger and bolder than the rest of the window. As high
        # as the text, the buttons are as high as the other buttons (and the lines as thin as the text's).
        icon = self.fontMetrics().height()
        self.toolbar.setIconSize(QSize(icon, icon))
        self.toolbar.setStyleSheet("QToolBar { spacing: 2px; padding: 0px; border: 0px; }")
        self.axes = self.figure.add_subplot()
        self.text_points = self._window_text_points()
        """The size of the window's text in Matplotlib points: for the ticks, labels and legend (Matplotlib's own
        10 pt at 100 dpi was 14 px, the window's text 12 px)."""
        self._drawing = False
        self._debounce = QTimer(self)
        self._debounce.setSingleShot(True)
        self._debounce.setInterval(VIEW_CHANGE_DEBOUNCE_MS)
        self._debounce.timeout.connect(self._emit_view)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.addWidget(self.toolbar)
        layout.addWidget(self.canvas, 1)
        self.draw_model()

    def draw_model(self) -> None:
        """Draw every series of the model, its title and limits.

        Other parameters than at the last draw: a new plot, so the toolbar's view history starts again (Home goes
        to the plot as drawn now). The same parameters (Points only, a reload after pan/zoom): the history stays.
        """

        axes = self.axes
        names = self.model.names()
        new_plot = names != self._drawn_names
        self._drawn_names = names
        self._drawing = True
        try:
            axes.clear()
            for series in self.model.series:
                style = {"linestyle": "none", "marker": "."} if self.points_only else {"linewidth": 1}
                label = legend_label(series.name, self._description(series.name))
                axes.plot(series.timestamps, series.values, label=label, **style)
            size = self.text_points
            axes.set_title(self.model.title(), fontsize=size * TITLE_SCALE)
            if self.model.series:
                axes.legend(loc="upper left", fontsize=size)
            if self.model.xlimits is not None:
                axes.set_xlim(*self.model.xlimits)
            if self.view_ylimits is not None and self.model.names() != self._view_names:
                self.view_ylimits = None  # other parameters: their data may lie outside it
            if self.model.ylimits is not None:
                axes.set_ylim(*self.model.ylimits)
            elif self.view_ylimits is not None:
                axes.set_ylim(*self.view_ylimits)
            axes.xaxis.set_major_formatter(mdates.ConciseDateFormatter(axes.xaxis.get_major_locator()))
            axes.set_xlabel("UTC", fontsize=size)
            axes.tick_params(labelsize=size)
            axes.xaxis.get_offset_text().set_fontsize(size)  # the date under the axis (ConciseDateFormatter)
            axes.yaxis.get_offset_text().set_fontsize(size)
            axes.grid(True, alpha=0.3)
        finally:
            self._drawing = False
        # Axes.clear() replaces the axes' callback registry: connect again.
        axes.callbacks.connect("xlim_changed", self._xlim_changed)
        axes.callbacks.connect("ylim_changed", self._ylim_changed)
        if new_plot:
            self.new_home()
        self.canvas.draw_idle()

    def new_home(self) -> None:
        """Start the toolbar's view history again: Home then goes to the view shown when the user first pans or
        zooms (Matplotlib pushes it then). For a new plot, or a time range the user set (not by pan/zoom)."""

        self.toolbar.update()

    def _window_text_points(self) -> float:
        """The window's font size (Qt, in logical pixels) as Matplotlib points at the figure's dpi.

        The figure's original dpi: on a HiDPI screen Matplotlib's Qt canvas multiplies the figure's dpi by the
        device pixel ratio, and Qt's logical pixels are scaled the same way.
        """

        pixels = QFontInfo(self.font()).pixelSize()
        dpi = getattr(self.figure, "_original_dpi", None) or self.figure.dpi
        return pixels * 72 / dpi

    def shown_range(self) -> TimeRange:
        """The time range on the x-axis now (naive UTC, whole seconds)."""

        low, high = self.axes.get_xlim()
        start, end = (
            mdates.num2date(value, tz=datetime.timezone.utc).replace(tzinfo=None, microsecond=0)
            for value in (low, high)
        )
        return TimeRange(start, end)

    def set_y_range(self, low: float, high: float) -> None:
        """Show Y from `low` to `high`, as a zoom would: the toolbar's Back goes back to the view before."""

        self.toolbar.push_current()  # the view before (also the home view, when nothing was pushed yet)
        self.axes.set_ylim(low, high)  # -> _ylim_changed: view_ylimits
        self.toolbar.push_current()
        self.canvas.draw_idle()

    def auto_y_range(self) -> None:
        """Fit the Y-axis to the plotted data again (the time axis stays); Back goes back to the view before."""

        self.toolbar.push_current()
        self.axes.relim()
        self.axes.set_autoscaley_on(True)  # set_ylim() (a zoom, a typed range) switched it off
        self.axes.autoscale_view(scalex=False)
        self.view_ylimits = None  # not kept: a reload for another time range fits its data again
        self.toolbar.push_current()
        self.canvas.draw_idle()

    def _xlim_changed(self, _axes) -> None:
        if not self._drawing:
            self._debounce.start()

    def _ylim_changed(self, axes) -> None:
        if not self._drawing and self.model.series:
            self.view_ylimits = tuple(axes.get_ylim())
            self._view_names = self.model.names()

    def _emit_view(self) -> None:
        time_range = self.shown_range()
        if time_range.is_valid():
            self.view_changed.emit(time_range)

    def _description(self, name: str) -> str:
        if self._describe is None:
            return ""
        try:
            return str(self._describe(name) or "")
        except Exception:  # a legend without a description is better than no plot
            return ""
