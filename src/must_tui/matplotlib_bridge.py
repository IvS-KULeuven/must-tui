import contextlib
import datetime
import json
import os
import subprocess
import sys
from pathlib import Path
from collections.abc import Callable, Iterator
from typing import Any


def can_open_matplotlib_window() -> bool:
    """Return True when a graphical plotting window is likely available."""

    if sys.platform == "darwin":
        return True

    return any(os.environ.get(variable) for variable in ("DISPLAY", "WAYLAND_DISPLAY", "MIR_SOCKET"))


def plot_title(labels: list[str]) -> str:
    """The plot title for the given plotted parameter labels (in plot order, possibly with repeats)."""

    unique = list(dict.fromkeys(labels))
    if not unique:
        return "Parameter Data Plot"
    if len(unique) == 1:
        return f"Parameter: {unique[0]}"
    return "Parameters: " + ", ".join(unique)


def legend_label(name: str, description: str) -> str:
    """A series' legend entry: `"NAME – description"`, or just the name without a (distinct) description."""

    description = description.strip()
    return f"{name} – {description}" if description and description != name else name


class MatplotlibPlotter:
    """Render the selected parameter data in a separate matplotlib process."""

    MARKERS = {
        "braille": ".",
        "sd": "s",
        "hd": "o",
        "dot": ".",
    }

    def __init__(self, describe: Callable[[str], str] | None = None) -> None:
        """`describe(name)` gives the description shown after a parameter's name in the legend ("" for none)."""

        self._describe = describe
        self.title: str = "Parameter Data Plot"
        self.data: list[list[float]] = []
        self.time: list[list[datetime.datetime]] = []
        self.labels: list[str] = []
        self.xlimits: tuple[datetime.datetime, datetime.datetime] | None = None
        self.ylimits: tuple[float, float] | None = None
        self.marker: str = "dot"
        self.points_only: bool = False
        self._process: subprocess.Popen[str] | None = None
        self._stdin: Any = None
        self._batching: bool = False

    @contextlib.contextmanager
    def batch(self) -> Iterator[None]:
        """Send the plot state once at the end of the block instead of after every change.

        The full state (all series) is sent on every change, which can be tens of MB.
        """

        self._batching = True
        try:
            yield
        finally:
            self._batching = False
            self._send_state()

    def set_context(self, _must_ctx: Any) -> None:
        # Keeps the same app-facing API as the textual plotter.
        return

    def set_title(self, title: str) -> None:
        self.title = title
        self._send_state()

    def is_running(self) -> bool:
        """Whether the Matplotlib window process is still alive (False once the user closes the window)."""

        return self._process is not None and self._process.poll() is None

    def start(self) -> None:
        if self._process is not None and self._process.poll() is None:
            return

        script_path = Path(__file__).with_name("mpl_plotter.py")
        self._process = subprocess.Popen(
            [sys.executable, "-u", str(script_path)],
            stdin=subprocess.PIPE,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            text=True,
        )
        self._stdin = self._process.stdin
        self._send_state()

    def set_xlimits(self, start: datetime.datetime, end: datetime.datetime) -> None:
        self.xlimits = (start, end)
        self._send_state()

    def set_ylimits(self, ymin: float, ymax: float) -> None:
        self.ylimits = (ymin, ymax)
        self._send_state()

    def reset_ylimits(self) -> None:
        """Go back to auto-scaling the Y-axis to fit whatever is currently plotted."""

        self.ylimits = None
        self._send_state()

    def clear_plot(self) -> None:
        self.data = []
        self.time = []
        self.labels = []
        self.title = plot_title(self.labels)
        self._send_state()

    def sync_from_plotter(self, plotter: Any) -> None:
        # Not plotter.title: in the TUI plot each parameter name is colored (ANSI escapes) to make up for not
        # having a real legend there. This backend does have a legend, so it gets the plain title instead.
        self.title = plot_title(plotter.labels)
        self.data = [series[:] for series in plotter.data]
        self.time = [timestamps[:] for timestamps in plotter.time]
        self.labels = plotter.labels[:]
        self.xlimits = plotter.xlimits
        self.ylimits = plotter.ylimits
        self.marker = plotter.marker
        self.points_only = plotter.points_only
        self._send_state()

    async def update(
        self,
        par_name: str,
        timestamps: list[datetime.datetime],
        values: list[float],
        _time_range: Any,
        truncated: bool = False,  # accepted for the same signature as TimeRangePlotter.update(); not needed here
        redraw: bool = True,
    ) -> None:
        """Add a series; with `redraw=False` the state isn't sent yet (call `replot()` after adding several)."""

        self.time.append(timestamps)
        self.data.append(values)
        self.labels.append(par_name)
        self.title = plot_title(self.labels)
        if redraw:
            self._send_state()

    def close(self) -> None:
        if self._stdin is not None:
            try:
                self._stdin.write(json.dumps({"type": "close"}) + "\n")
                self._stdin.flush()
            except Exception:
                pass

        if self._process is None:
            return

        try:
            self._process.terminate()
        finally:
            self._process = None
            self._stdin = None

    def _send_state(self) -> None:
        if self._stdin is None or self._batching:
            return

        payload = {
            "type": "update",
            "title": self.title,
            "marker": self.marker,
            "points_only": self.points_only,
            "labels": self.labels,
            "legend": [legend_label(name, self._description(name)) for name in self.labels],
            "time": [[timestamp.isoformat() for timestamp in series] for series in self.time],
            "data": self.data,
            "xlimits": [self.xlimits[0].isoformat(), self.xlimits[1].isoformat()] if self.xlimits else None,
            "ylimits": list(self.ylimits) if self.ylimits else None,
        }

        try:
            self._stdin.write(json.dumps(payload) + "\n")
            self._stdin.flush()
        except Exception:
            self._stdin = None

    def replot(self) -> None:
        self._send_state()

    def _description(self, name: str) -> str:
        if self._describe is None:
            return ""
        try:
            return str(self._describe(name) or "")
        except Exception:  # a legend without a description is better than no plot
            return ""
