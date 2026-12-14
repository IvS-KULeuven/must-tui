"""What to plot right after startup: `must-tui --plot PATTERN [--start TIME] [--end TIME] [--backend matplotlib]`."""

from __future__ import annotations

import datetime
import re
from dataclasses import dataclass

from must_tui.time_range_input import TimeRange, parse_datetime, relative_anchor

BACKENDS = {"tui": "textual", "matplotlib": "matplotlib"}
"""Command-line backend name → `MUSTApp.plot_backend`."""

DEFAULT_DURATION = datetime.timedelta(days=1)
"""The duration when only `--end` is given."""


@dataclass(frozen=True)
class StartupPlot:
    """What the app plots once its parameter list is loaded."""

    patterns: tuple[str, ...] = ()
    """Regular expressions, matched like the search box does (case-insensitive, against the name, the
    descriptions and the label); every parameter matching one of them is plotted."""
    time_range: TimeRange | None = None
    """The time range to use; `None` keeps the last one used."""
    backend: str = "textual"
    """`"textual"` (the TUI plot) or `"matplotlib"` (also opens the Matplotlib window)."""


def startup_plot_from_args(
    patterns: list[str] | None,
    start: str | None,
    end: str | None,
    backend: str = "tui",
    now: datetime.datetime | None = None,
) -> StartupPlot | None:
    """Check the command-line options; `None` when none of them is given.

    `start`/`end` take what the time range fields take (`2025-12-01 06:00`, `now-7d`, `yesterday`, …), and `start`
    can be relative to `end` (`end-6h`) or `end` to `start` (`start+2h`). Without `--end` the range ends now;
    without `--start` it is the day before `end`.

    Raises:
        ValueError: with a message for the user, e.g. an invalid regex or a start that isn't before the end.
    """

    if not patterns and start is None and end is None and backend == "tui":
        return None
    if backend not in BACKENDS:
        raise ValueError(f"unknown backend '{backend}' (choose from {', '.join(BACKENDS)})")
    for pattern in patterns or ():
        try:
            re.compile(pattern)
        except re.error as exc:
            raise ValueError(f"--plot '{pattern}' is not a valid regular expression: {exc}") from None

    time_range = None
    if start is not None or end is not None:
        time_range = _time_range(start, end, now)
    return StartupPlot(tuple(patterns or ()), time_range, BACKENDS[backend])


def _time_range(start: str | None, end: str | None, now: datetime.datetime | None) -> TimeRange:
    def parse(option: str, text: str, anchor: TimeRange | None = None) -> datetime.datetime:
        try:
            return parse_datetime(text, now=now, time_range=anchor)
        except ValueError as exc:
            raise ValueError(f"{option} '{text}': {exc}") from None

    if end is not None and start is not None and relative_anchor(end) == "start":
        start_time = parse("--start", start)
        end_time = parse("--end", end, TimeRange(start_time, start_time))
    else:
        end_time = parse("--end", end) if end is not None else parse("--end", "now")
        if start is None:
            start_time = end_time - DEFAULT_DURATION
        else:
            start_time = parse("--start", start, TimeRange(end_time, end_time))
    time_range = TimeRange(start_time, end_time)
    if not time_range.is_valid():
        raise ValueError(f"the start ({start_time}) must be before the end ({end_time})")
    return time_range
