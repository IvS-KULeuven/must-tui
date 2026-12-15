"""The plot of the Qt window: Matplotlib embedded in Qt, drawing a `PlotModel`."""

from __future__ import annotations

import datetime
from collections.abc import Callable

import matplotlib.dates as mdates
from matplotlib.backends.backend_qtagg import FigureCanvasQTAgg, NavigationToolbar2QT
from matplotlib.figure import Figure
from PySide6.QtCore import QTimer, Signal
from PySide6.QtWidgets import QVBoxLayout, QWidget

from must_tui.datetimes import TimeRange
from must_tui.plot_model import PlotModel
from must_tui.plotting import legend_label

VIEW_CHANGE_DEBOUNCE_MS = 300
"""Milliseconds after the last pan/zoom with the toolbar before `view_changed` is emitted."""


class PlotCanvas(QWidget):
    """Draws a `PlotModel`; the Matplotlib toolbar pans and zooms it.

    After the user changed the time axis (toolbar pan/zoom, home/back/forward), `view_changed` is emitted with the
    range now shown (naive UTC, whole seconds), once the changes stop for `VIEW_CHANGE_DEBOUNCE_MS`.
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
        self.toolbar = NavigationToolbar2QT(self.canvas, self)
        self.axes = self.figure.add_subplot()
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
        """Draw every series of the model, its title and limits; resets the toolbar's view history."""

        axes = self.axes
        self._drawing = True
        try:
            axes.clear()
            for series in self.model.series:
                style = {"linestyle": "none", "marker": "."} if self.points_only else {"linewidth": 1}
                label = legend_label(series.name, self._description(series.name))
                axes.plot(series.timestamps, series.values, label=label, **style)
            axes.set_title(self.model.title())
            if self.model.series:
                axes.legend(loc="upper left", fontsize="small")
            if self.model.xlimits is not None:
                axes.set_xlim(*self.model.xlimits)
            if self.model.ylimits is not None:
                axes.set_ylim(*self.model.ylimits)
            axes.xaxis.set_major_formatter(mdates.ConciseDateFormatter(axes.xaxis.get_major_locator()))
            axes.set_xlabel("UTC")
            axes.grid(True, alpha=0.3)
        finally:
            self._drawing = False
        # Axes.clear() replaces the axes' callback registry: connect again.
        axes.callbacks.connect("xlim_changed", self._xlim_changed)
        self.toolbar.update()  # the toolbar's home view is what was just drawn
        self.canvas.draw_idle()

    def shown_range(self) -> TimeRange:
        """The time range on the x-axis now (naive UTC, whole seconds)."""

        low, high = self.axes.get_xlim()
        start, end = (
            mdates.num2date(value, tz=datetime.timezone.utc).replace(tzinfo=None, microsecond=0)
            for value in (low, high)
        )
        return TimeRange(start, end)

    def _xlim_changed(self, _axes) -> None:
        if not self._drawing:
            self._debounce.start()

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
