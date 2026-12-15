"""`PlotModel` and the plot decisions around it, without any view (what a GUI front-end builds on)."""

import datetime as dt

from must_tui.datetimes import TimeRange
from must_tui.plot_model import PlotModel, Series, merge_reload, plot_summary, reload_outcome
from must_tui.series import FetchResult

T = [dt.datetime(2025, 10, 1, hour) for hour in range(4)]
DAY = TimeRange(dt.datetime(2025, 10, 1), dt.datetime(2025, 10, 2))


def test_series_are_sorted_by_time_and_names_are_unique_in_plot_order():
    model = PlotModel()
    series = model.add("A", [T[2], T[0], T[1]], [2.0, 0.0, 1.0], DAY)
    model.add("B", [T[0]], [5.0])
    model.add("A", [T[3]], [3.0])
    assert series.timestamps == T[:3] and series.values == [0.0, 1.0, 2.0]
    assert model.names() == ["A", "B"]
    assert model.title() == "Parameters: A, B"
    assert model.value_range() == (0.0, 5.0)


def test_remove_and_clear_keep_the_limits():
    model = PlotModel()
    model.xlimits, model.ylimits = (T[0], T[3]), (0.0, 1.0)
    model.add("A", [T[0]], [1.0])
    model.add("B", [T[0]], [2.0])
    model.add("A", [T[1]], [3.0])
    assert model.remove({"A", "X"}) == ["A"]
    assert model.names() == ["B"]
    model.clear()
    assert model.series == [] and model.value_range() is None and model.title() == "Parameter Data Plot"
    assert model.xlimits == (T[0], T[3]) and model.ylimits == (0.0, 1.0)


def test_covers_needs_every_series_complete_and_wide_enough():
    model = PlotModel()
    assert model.covers(DAY)  # nothing plotted: nothing to fetch
    model.add("A", [T[0]], [1.0], DAY)
    assert model.covers(TimeRange(T[1], T[2]))
    assert not model.covers(TimeRange(T[0], dt.datetime(2025, 10, 3)))
    model.add("B", [T[0]], [1.0], DAY, truncated=True)
    assert not model.covers(TimeRange(T[1], T[2]))
    model.clear()
    model.add("C", [T[0]], [1.0])  # fetched for an unknown range
    assert not model.covers(TimeRange(T[1], T[2]))


def test_merge_reload_keeps_what_was_added_and_drops_what_was_cleared():
    old_a, old_b, old_c = Series("A", [T[0]], [1.0]), Series("B", [T[0]], [2.0]), Series("C", [T[0]], [3.0])
    new_a = Series("A", [T[1]], [10.0], DAY)
    added = Series("D", [T[1]], [4.0], DAY)

    # Reloading A, B, C: A got new data, B none (removed), C was stopped before any (kept); D was added meanwhile.
    merged = merge_reload([old_a, old_b, old_c, added], ["A", "B", "C"], {"A": new_a}, ["B"])
    assert merged == [new_a, old_c, added]

    # The plot was cleared while fetching: nothing comes back.
    assert merge_reload([], ["A"], {"A": new_a}, []) == []


def test_reload_outcome_sorts_the_results_and_sums_up():
    results = {
        "A": FetchResult([T[1]], [10.0], responded=True),
        "B": FetchResult(responded=True),
        "C": FetchResult(stopped=True),
        "D": FetchResult(error="Fetching D failed: boom"),
        "E": FetchResult([T[1]], [1.0], responded=True, truncated=True),
    }
    outcome = reload_outcome(list(results), results, DAY, "the day", stopped=True)

    assert list(outcome.reloaded) == ["A", "E"] and outcome.reloaded["E"].truncated
    assert outcome.reloaded["A"] == Series("A", [T[1]], [10.0], DAY, False)
    assert outcome.without_data == ["B"]
    assert outcome.summary.severity == "warning"
    assert outcome.summary.message == (
        "Stopped: Reloaded 2 of 5 parameter(s) for the day. Not reloaded (the earlier data is still shown): C."
        " Failed (the earlier data is still shown, see the log): D. No data in this range for: B (removed from the"
        " plot). Only partial data for: E."
    )

    quiet = reload_outcome(["A"], {"A": results["A"]}, DAY, "the day", stopped=False)
    assert quiet.summary.severity == "information"
    assert quiet.summary.message == "Reloaded 1 of 1 parameter(s) for the day."


def test_plot_summary():
    results = {
        "A": FetchResult([T[0]], [1.0], responded=True),
        "B": FetchResult(),  # no response
        "C": FetchResult(responded=True),  # no data
    }
    with_data, summary = plot_summary(["A", "B", "C"], results, already=1, stopped=False)
    assert with_data == ["A"]
    assert summary.severity == "warning"
    assert summary.message == (
        "Plotted 1 of 3 parameter(s). 1 already plotted. No response from MUST for: B. No data in this range for: C."
    )
    assert plot_summary(["A"], {"A": results["A"]}, 0, False)[1].severity == "information"
