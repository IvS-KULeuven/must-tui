"""Saving plotted data to CSV (`csv_export`), without any widget."""

import asyncio
import csv
import datetime as dt

import pytest

import must_tui.csv_export as csv_export
import must_tui.fetching as fetching
from must_tui.catalog import ParameterCatalog
from must_tui.datetimes import TimeRange
from must_tui.plot_model import Series
from must_tui.series import DerivedParameter

T0 = dt.datetime(2025, 12, 1, 12, 0, 0, 123000)


def _t(minutes):
    return T0 + dt.timedelta(minutes=minutes)


def _ms(value):
    return int(value.replace(tzinfo=dt.timezone.utc).timestamp() * 1000)


def test_export_data_merges_a_parameter_plotted_twice_without_repeating_samples():
    data = csv_export.export_data([
        Series("A", [_t(0), _t(2)], [1.0, 3.0]),
        Series("B", [_t(1)], ["ON"]),
        ("A", [_t(1), _t(2)], [2.0, 3.0]),  # overlaps the first A at minute 2
    ])
    assert list(data.samples) == ["A", "B"]  # order of first appearance
    assert data.samples["A"] == ([_t(0), _t(1), _t(2)], [1.0, 2.0, 3.0])
    assert data.count == 4


def test_write_csv_has_one_row_per_sample_in_utc_iso(tmp_path):
    data = csv_export.export_data([Series("A", [_t(0), _t(1)], [1.5, 2.0]), Series("B", [_t(0)], ["ON"])])
    path = tmp_path / "out.csv"
    assert csv_export.write_csv(path, data) == 3
    with open(path, newline="") as file:
        rows = list(csv.reader(file))
    assert rows == [
        ["time_utc", "parameter", "value"],
        ["2025-12-01T12:00:00.123", "A", "1.5"],
        ["2025-12-01T12:01:00.123", "A", "2.0"],
        ["2025-12-01T12:00:00.123", "B", "ON"],
    ]


def test_default_file_name():
    day = TimeRange(dt.datetime(2026, 12, 14, 8, 57, 34), dt.datetime(2026, 12, 15, 6, 4))
    assert csv_export.default_file_name(["A", "B", "A"], day) == "A_B_2026-12-14T0857_2026-12-15T0604.csv"
    assert csv_export.default_file_name(["A", "B", "C", "D"]) == "4_parameters.csv"
    assert csv_export.default_file_name(["X/Y Z"]) == "X-Y-Z.csv"


def _metadata(monkeypatch, ranges):
    """Fake MUST metadata: name → (first, last) sample, or None for a parameter MUST doesn't know."""

    requested = []

    async def fake(_ctx, name):
        requested.append(name)
        if ranges.get(name) is None:
            return []
        first, last = ranges[name]
        return [
            {"provider": "OTHER", "first-sample": "2000-01-01 00:00:00", "last-sample": "2000-01-02 00:00:00"},
            {"provider": "PLATO", "first-sample": first, "last-sample": last},
        ]

    monkeypatch.setattr(csv_export, "get_parameter_metadata", fake)
    return requested


def _catalog():
    catalog = ParameterCatalog()
    catalog.derived = {"SUM": DerivedParameter("SUM", "sum", ("IN_A", "IN_B"), lambda inputs: inputs["IN_A"])}
    return catalog


def test_full_data_ranges_takes_the_missions_record_and_spans_a_derived_parameters_inputs(monkeypatch):
    requested = _metadata(monkeypatch, {
        "A": ("2025-01-01 00:00:00", "2025-01-03 00:00:00"),
        "IN_A": ("2025-02-01 00:00:00", "2025-02-05 00:00:00"),
        "IN_B": ("2025-01-20 00:00:00", "2025-02-03 00:00:00"),
        "NONE": None,
    })
    ranges, problems = asyncio.run(
        csv_export.full_data_ranges(None, _catalog(), ["A", "SUM", "NONE"], "PLATO")
    )
    assert ranges == {
        "A": TimeRange(dt.datetime(2025, 1, 1), dt.datetime(2025, 1, 3)),
        "SUM": TimeRange(dt.datetime(2025, 1, 20), dt.datetime(2025, 2, 5)),
    }
    assert problems == {"NONE": "no metadata on MUST"}
    assert sorted(requested) == ["A", "IN_A", "IN_B", "NONE"]  # never the derived name itself


def test_fetch_full_ranges_fetches_each_parameter_for_its_own_range(monkeypatch):
    _metadata(monkeypatch, {
        "A": ("2025-01-01 00:00:00", "2025-01-03 00:00:00"),
        "B": ("2025-06-01 00:00:00", "2025-06-02 00:00:00"),
        "EMPTY": ("2025-06-01 00:00:00", "2025-06-02 00:00:00"),
        "GONE": None,
    })
    requests = []

    async def fake_data(_ctx, _provider, name, start, end, paginated=False, truncated=None):
        requests.append((name, start, end))
        if name == "EMPTY":
            yield {"content": [{"data": []}]}
            return
        first = dt.datetime.fromisoformat(start)
        yield {"content": [{"data": [{"date": str(_ms(first + dt.timedelta(hours=h))), "value": float(h)}
                                     for h in range(3)]}]}

    monkeypatch.setattr(fetching, "get_parameter_data", fake_data)
    fetcher = fetching.Fetcher("PLATO", ParameterCatalog())
    progress = []
    result = asyncio.run(csv_export.fetch_full_ranges(fetcher, ["A", "B", "EMPTY", "GONE"], asyncio.Event(),
                                                      progress.append))
    assert sorted(requests) == [
        ("A", "2025-01-01 00:00:00", "2025-01-03 00:00:00"),
        ("B", "2025-06-01 00:00:00", "2025-06-02 00:00:00"),
        ("EMPTY", "2025-06-01 00:00:00", "2025-06-02 00:00:00"),
    ]
    assert list(result.data.samples) == ["A", "B"] and result.data.count == 6
    assert result.left_out == {"GONE": "no metadata on MUST", "EMPTY": "no samples"}
    assert result.incomplete == []
    assert progress[0].startswith("Asking MUST for the data range")

    summary = csv_export.save_summary("x.csv", 6, 2, result.left_out, ["B"])
    assert summary.severity == "warning"
    assert "Not saved: GONE: no metadata on MUST; EMPTY: no samples." in summary.message
    assert "Incomplete (stopped, or MUST's page limit): B." in summary.message
    assert csv_export.save_summary("x.csv", 6, 2) == csv_export.Summary(
        "Saved 6 samples of 2 parameter(s) to x.csv.", "information")


def test_fetch_many_takes_a_range_per_parameter(monkeypatch):
    requests = []

    async def fake_data(_ctx, _provider, name, start, end, paginated=False, truncated=None):
        requests.append((name, start))
        yield {"content": [{"data": []}]}

    monkeypatch.setattr(fetching, "get_parameter_data", fake_data)
    fetcher = fetching.Fetcher("PLATO", ParameterCatalog())
    ranges = {"A": TimeRange(dt.datetime(2025, 1, 1), dt.datetime(2025, 1, 2)),
              "B": TimeRange(dt.datetime(2025, 3, 1), dt.datetime(2025, 3, 2))}
    asyncio.run(fetcher.fetch_many(["A", "B"], ranges, asyncio.Event(), lambda _text: None, "Fetching"))
    assert sorted(requests) == [("A", "2025-01-01 00:00:00"), ("B", "2025-03-01 00:00:00")]
