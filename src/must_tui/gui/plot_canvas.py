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


class PlotToolbar(NavigationToolbar2QT):
    """Matplotlib's toolbar, whose Home (button and `h` key) also forgets the Y range chosen with pan/zoom."""

    def __init__(self, canvas, plot: PlotCanvas) -> None:
        self._plot = plot  # before super().__init__(): that binds the buttons to the methods
        super().__init__(canvas, plot)

    def home(self, *args) -> None:
        self._plot.reset_view()


class PlotCanvas(QWidget):
    """Draws a `PlotModel`; the Matplotlib toolbar pans and zooms it.

    After the user changed the time axis (toolbar pan/zoom, home/back/forward), `view_changed` is emitted with the
    range now shown (naive UTC, whole seconds), once the changes stop for `VIEW_CHANGE_DEBOUNCE_MS`.

    The Y range chosen with pan/zoom (`view_ylimits`) stays when the same parameters are drawn again (Points only,
    a reload for a new time range); it goes back to automatic with Home, or when other parameters are plotted.
    A Y range in the model (`PlotModel.ylimits`) wins over it.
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
        self.toolbar = PlotToolbar(self.canvas, self)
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
        """Draw every series of the model, its title and limits; resets the toolbar's view history."""

        axes = self.axes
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
        self.toolbar.update()  # the toolbar's home view is what was just drawn
        self.canvas.draw_idle()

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

    def reset_view(self) -> None:
        """Home: the time range in the model, the Y range automatic again."""

        self._debounce.stop()  # a pan just before: not a view change any more
        self.view_ylimits = None
        self.draw_model()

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
