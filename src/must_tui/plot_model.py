"""What is plotted: the series, the time range shown, and a locked Y range. Shared by every plot view.

`PlotModel` is the single store of the plotted data; a view (the TUI plot, the Matplotlib window, a Qt plot) draws
it. The functions below hold the decisions around fetching for the plot that don't depend on a view: which series
to keep after a reload (`merge_reload()`), and the summaries shown to the user (`reload_summary()`,
`plot_summary()`), returned as a `Summary` for the front-end to show its own way.
"""

from __future__ import annotations

import datetime
from dataclasses import dataclass

from must_tui.datetimes import TimeRange
from must_tui.plotting import plot_title
from must_tui.series import FetchResult


PLOT_MATCHES_CONFIRM = 20
"""Plotting several parameters at once asks first when there are more than this many new ones."""

MAX_PLOT_MATCHES = 200
"""Plotting several parameters at once refuses more than this many new ones: refine the search or pick a group."""


@dataclass
class Series:
    """One plotted series: a parameter's samples, sorted by time, and what it was fetched for."""

    name: str
    timestamps: list[datetime.datetime]
    values: list[float]
    fetched_range: TimeRange | None = None
    """The time range the data was fetched for (`None`: unknown)."""
    truncated: bool = False
    """Whether that fetch was incomplete (cut short by MUST's page limit, or stopped)."""


@dataclass(frozen=True)
class Summary:
    """What a plot action did, for the user: a message and how serious it is ("information" or "warning")."""

    message: str
    severity: str = "information"


class PlotModel:
    def __init__(self) -> None:
        self.series: list[Series] = []
        """The plotted series, in plot order (a name can occur more than once: plotted from two fetches)."""
        self.xlimits: tuple[datetime.datetime, datetime.datetime] | None = None
        """The time range shown; `None` = fit the data."""
        self.ylimits: tuple[float, float] | None = None
        """A locked Y range; `None` = fit the data."""

    def add(
        self,
        name: str,
        timestamps: list[datetime.datetime],
        values: list[float],
        fetched_range: TimeRange | None = None,
        truncated: bool = False,
    ) -> Series:
        """Add a series, sorted by time if it isn't (MUST link doesn't document the order of its samples)."""

        if any(later < earlier for earlier, later in zip(timestamps, timestamps[1:])):
            pairs = sorted(zip(timestamps, values), key=lambda pair: pair[0])
            timestamps, values = [time for time, _ in pairs], [value for _, value in pairs]
        series = Series(name, timestamps, values, fetched_range, truncated)
        self.series.append(series)
        return series

    def clear(self) -> None:
        """Remove every series; the limits stay (clearing the plot isn't unlocking the Y axis)."""

        self.series = []

    def remove(self, names: set[str]) -> list[str]:
        """Remove every series of `names`; returns the names removed (unique, in plot order)."""

        removed = list(dict.fromkeys(series.name for series in self.series if series.name in names))
        self.series = [series for series in self.series if series.name not in names]
        return removed

    def names(self) -> list[str]:
        """The plotted parameter names: unique, in plot order."""

        return list(dict.fromkeys(series.name for series in self.series))

    def title(self) -> str:
        return plot_title([series.name for series in self.series])

    def covers(self, time_range: TimeRange) -> bool:
        """Whether every plotted series already has all its data for `time_range`, so it needn't be fetched again."""

        return all(
            series.fetched_range is not None
            and not series.truncated
            and series.fetched_range.start <= time_range.start
            and time_range.end <= series.fetched_range.end
            for series in self.series
        )

    def value_range(self) -> tuple[float, float] | None:
        """The lowest and highest plotted value; `None` without values."""

        values = [value for series in self.series for value in series.values]
        return (min(values), max(values)) if values else None


def merge_reload(
    current: list[Series], names: list[str], reloaded: dict[str, Series], without_data: list[str]
) -> list[Series]:
    """The series to show after reloading `names` (the names plotted when the reload started).

    `current` is what is plotted now: a parameter may have been added while fetching (it was fetched for the new
    range already: kept), or the plot cleared (what's gone stays gone). A reloaded parameter replaces its earlier
    series; one stopped before it got data keeps its earlier series; one without data in the new range is removed.
    Reloaded series come first, in `names` order, then the kept ones in their plot order.
    """

    current_names = {series.name for series in current}
    merged = [reloaded[name] for name in names if name in reloaded and name in current_names]
    kept = {name for name in names if name not in reloaded and name not in without_data}
    merged += [series for series in current if series.name not in names or series.name in kept]
    return merged


@dataclass
class ReloadOutcome:
    reloaded: dict[str, Series]
    """The series fetched again, by name."""
    without_data: list[str]
    """The parameters with no data in the new range (not stopped): removed from the plot."""
    summary: Summary


def reload_outcome(
    names: list[str], results: dict[str, FetchResult], time_range: TimeRange, period: str, stopped: bool
) -> ReloadOutcome:
    """Sort the results of reloading `names` for `time_range`, and sum it up (`period` is the range as shown)."""

    reloaded: dict[str, Series] = {}
    without_data: list[str] = []
    truncated_names: list[str] = []
    failed: list[str] = []
    for name, result in results.items():
        if result.error:
            failed.append(name)
        elif result.timestamps and result.values:
            reloaded[name] = Series(name, result.timestamps, result.values, time_range, result.incomplete)
            if result.incomplete:
                truncated_names.append(name)
        elif not result.stopped:
            without_data.append(name)
    kept = {name for name in names if name not in reloaded and name not in without_data}

    message = f"Reloaded {len(reloaded)} of {len(names)} parameter(s) for {period}."
    if stopped:
        message = f"Stopped: {message}"
        if kept - set(failed):
            message += f" Not reloaded (the earlier data is still shown): {', '.join(sorted(kept - set(failed)))}."
    if failed:
        message += f" Failed (the earlier data is still shown, see the log): {', '.join(failed)}."
    if without_data:
        message += f" No data in this range for: {', '.join(without_data)} (removed from the plot)."
    if truncated_names:
        message += f" Only partial data for: {', '.join(truncated_names)}."
    severity = "warning" if (stopped or without_data or truncated_names or failed) else "information"
    return ReloadOutcome(reloaded, without_data, Summary(message, severity))


def plot_summary(
    new: list[str], results: dict[str, FetchResult], already: int, stopped: bool
) -> tuple[list[str], Summary]:
    """The parameters of `new` to plot (those with data, in `new` order), and the summary of plotting them;
    `already` is how many asked for were plotted already."""

    with_data = [name for name in new if results[name].timestamps and results[name].values]
    failed = [name for name in new if results[name].error]
    no_response = [
        name for name in new
        if name not in with_data and not results[name].error and not results[name].responded
        and not results[name].stopped
    ]
    without_data = [
        name for name in new
        if name not in with_data and not results[name].error and results[name].responded
        and not results[name].stopped
    ]
    not_fetched = [name for name in new if name not in with_data and results[name].stopped]
    incomplete = [name for name in with_data if results[name].incomplete]

    message = f"Plotted {len(with_data)} of {len(new)} parameter(s)."
    if stopped:
        message = f"Stopped: {message}"
        if not_fetched:
            message += f" Not loaded: {', '.join(not_fetched)}."
    if already:
        message += f" {already} already plotted."
    if failed:
        message += f" Failed (see the log): {', '.join(failed)}."
    if no_response:
        message += f" No response from MUST for: {', '.join(no_response)}."
    if without_data:
        message += f" No data in this range for: {', '.join(without_data)}."
    if incomplete:
        message += f" Only partial data for: {', '.join(incomplete)}."
    problems = stopped or failed or no_response or without_data or incomplete
    return with_data, Summary(message, "warning" if problems else "information")
