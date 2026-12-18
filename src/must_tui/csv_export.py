"""Saving plotted data to a CSV file, for both front-ends; knows nothing about widgets.

The file has one row per sample: `time_utc,parameter,value`, the time in ISO 8601 (UTC, milliseconds, no zone
suffix: every time in must-tui is naive UTC), the rows per parameter (in plot order) and by time. One row per sample
rather than a column per parameter: each parameter has its own timestamps, so columns would be mostly empty.

What is saved: by default the samples fetched for the plot (all of them, also outside the time range shown). With
`full_data_ranges()` + `Fetcher.fetch_many()` a front-end fetches each parameter's whole data range on MUST instead.
"""

from __future__ import annotations

import asyncio
import csv
import datetime
import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

from must_tui.catalog import ParameterCatalog
from must_tui.datetimes import TimeRange
from must_tui.must import MustContext, get_parameter_metadata
from must_tui.parameter_metadata import metadata_for_provider, parameter_data_range
from must_tui.plot_model import Series, Summary

if TYPE_CHECKING:
    from must_tui.fetching import Fetcher

CSV_HEADER = ("time_utc", "parameter", "value")

METADATA_REQUESTS = 3
"""How many metadata requests `full_data_ranges()` sends at the same time."""

FULL_RANGE_WARNING = (
    "This fetches each plotted parameter's whole data range from MUST (first to last sample) again: that can be "
    "millions of samples and take minutes. Escape stops it; what arrived until then is saved, marked incomplete."
)


@dataclass
class ExportData:
    """The samples to save: per parameter, sorted by time."""

    samples: dict[str, tuple[list[datetime.datetime], list]] = field(default_factory=dict)

    @property
    def count(self) -> int:
        return sum(len(timestamps) for timestamps, _ in self.samples.values())


def export_data(series: Iterable[Series | tuple[str, Sequence[datetime.datetime], Sequence]]) -> ExportData:
    """Combine series (a `Series`, or `(name, timestamps, values)`) per parameter, in order of first appearance.

    A parameter plotted more than once (e.g. from two fetches) gets one set of rows: merged, sorted by time,
    without repeating a sample (same time and value).
    """

    merged: dict[str, list[tuple[datetime.datetime, object]]] = {}
    for item in series:
        name, timestamps, values = (item.name, item.timestamps, item.values) if isinstance(item, Series) else item
        merged.setdefault(name, []).extend(zip(timestamps, values))
    data = ExportData()
    for name, pairs in merged.items():
        unique = sorted(dict.fromkeys(pairs), key=lambda pair: pair[0])
        data.samples[name] = ([time for time, _ in unique], [value for _, value in unique])
    return data


def format_time(time: datetime.datetime) -> str:
    return time.isoformat(timespec="milliseconds")


def write_csv(path: str | Path, data: ExportData) -> int:
    """Write `data` to `path` (overwriting it); returns the number of rows written (without the header)."""

    rows = 0
    with open(path, "w", newline="", encoding="utf-8") as file:
        writer = csv.writer(file)
        writer.writerow(CSV_HEADER)
        for name, (timestamps, values) in data.samples.items():
            for time, value in zip(timestamps, values):
                writer.writerow((format_time(time), name, value))
                rows += 1
    return rows


def default_file_name(names: Sequence[str], time_range: TimeRange | None = None) -> str:
    """A file name for the plotted parameters, e.g. `DCUA1823_DCUA1824_2026-12-14T0857_2026-12-15T0604.csv`."""

    unique = list(dict.fromkeys(names))
    part = "_".join(unique) if 0 < len(unique) <= 3 else f"{len(unique)}_parameters"
    part = re.sub(r"[^A-Za-z0-9_.-]+", "-", part) or "plot"
    if time_range is not None:
        part += "_" + "_".join(time.strftime("%Y-%m-%dT%H%M") for time in (time_range.start, time_range.end))
    return f"{part}.csv"


async def full_data_ranges(
    ctx: MustContext, catalog: ParameterCatalog, names: Sequence[str], data_provider: str
) -> tuple[dict[str, TimeRange], dict[str, str]]:
    """Each parameter's whole data range on MUST (its metadata's first to last sample), and why a parameter has
    none (name → message). A derived parameter gets the span of its inputs' ranges."""

    slots = asyncio.Semaphore(METADATA_REQUESTS)
    must_names = list(dict.fromkeys(
        input_name
        for name in names
        for input_name in (catalog.derived[name].inputs if name in catalog.derived else (name,))
    ))

    async def data_range(name: str) -> TimeRange | str:
        async with slots:
            records = await get_parameter_metadata(ctx, name)
        try:
            return parameter_data_range(metadata_for_provider(records, data_provider))
        except ValueError as exc:
            return f"no data range on MUST ({exc})" if records else "no metadata on MUST"

    found = dict(zip(must_names, await asyncio.gather(*(data_range(name) for name in must_names))))
    ranges: dict[str, TimeRange] = {}
    problems: dict[str, str] = {}
    for name in names:
        inputs = catalog.derived[name].inputs if name in catalog.derived else (name,)
        input_ranges = [found[input_name] for input_name in inputs]
        missing = [f"{input_name}: {result}" for input_name, result in zip(inputs, input_ranges)
                   if not isinstance(result, TimeRange)]
        if missing:
            problems[name] = "; ".join(missing) if name in catalog.derived else input_ranges[0]
            continue
        ranges[name] = TimeRange(min(r.start for r in input_ranges), max(r.end for r in input_ranges))
    return ranges, problems


@dataclass
class FullRangeData:
    """What `fetch_full_ranges()` got: the data, and the parameters left out or incomplete, with why."""

    data: ExportData
    ranges: dict[str, TimeRange]
    left_out: dict[str, str]
    """Parameters not in `data`: no data range on MUST, the fetch failed, or no samples."""
    incomplete: list[str]
    """Parameters with only part of their range (stopped with Escape, or MUST's page limit)."""


async def fetch_full_ranges(
    fetcher: Fetcher, names: Sequence[str], stop: asyncio.Event, set_progress
) -> FullRangeData:
    """Fetch each of `names` for its whole data range on MUST (see `full_data_ranges()`), for a CSV file."""

    set_progress(f"Asking MUST for the data range of {len(names)} parameter(s)…")
    ranges, left_out = await full_data_ranges(fetcher.ctx, fetcher.catalog, names, fetcher.data_provider)
    fetch_names = [name for name in names if name in ranges]
    results = await fetcher.fetch_many(fetch_names, ranges, stop, set_progress, "Fetching the full range of") \
        if fetch_names else {}
    series = []
    incomplete = []
    for name in fetch_names:
        result = results[name]
        if result.error:
            left_out[name] = result.error
        elif not result.timestamps:
            left_out[name] = "no samples" if result.responded else "no response from MUST"
        else:
            series.append((name, result.timestamps, result.values))
            if result.incomplete:
                incomplete.append(name)
    return FullRangeData(export_data(series), ranges, left_out, incomplete)


def save_summary(path: str | Path, rows: int, parameters: int, left_out: dict[str, str] | None = None,
                 incomplete: Sequence[str] = ()) -> Summary:
    """The message after saving: a warning when parameters were left out or are incomplete."""

    message = f"Saved {rows:,} samples of {parameters} parameter(s) to {path}."
    problems = [f"{name}: {why}" for name, why in (left_out or {}).items()]
    if problems:
        message += " Not saved: " + "; ".join(problems) + "."
    if incomplete:
        message += " Incomplete (stopped, or MUST's page limit): " + ", ".join(incomplete) + "."
    return Summary(message, "warning" if problems or incomplete else "information")
