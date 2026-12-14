"""Derived parameters (`must_tui.series`): checking the plugin's hook and `compute`, fetching the inputs."""

import asyncio
import datetime as dt

import pytest

from must_tui.plugins import LoadedPlugin
from must_tui.series import (
    DerivedParameter,
    FetchResult,
    check_computed,
    derived_parameter_metadata,
    derived_parameters_from_plugin,
    fetch_derived,
)

T0 = dt.datetime(2026, 1, 1)


def _plugin(items):
    class Plugin:
        name = "demo"

        def derived_parameters(self, catalog, mib):
            return items

    return LoadedPlugin(name="demo", entry_point="x:y", distribution=None, obj=Plugin())


def test_derived_parameters_are_checked():
    def compute(inputs):
        return [], []

    function = compute

    class AsObject:  # an object with attributes works too
        name = "OBJ"
        inputs = ("A",)
        compute = staticmethod(function)

    items = [
        {"name": "SUM", "description": " sum ", "unit": "V", "inputs": ["A", "B"], "compute": compute},
        {"name": "A", "inputs": ["B"], "compute": compute},  # a MUST name
        {"name": "SUM", "inputs": ["A"], "compute": compute},  # twice
        {"name": "NOFUNC", "inputs": ["A"], "compute": None},
        {"name": "NOINPUTS", "inputs": [], "compute": compute},
        {"name": "TEXT", "inputs": "A", "compute": compute},
        {"name": "UNKNOWN", "inputs": ["A", "ZZ"], "compute": compute},
        {"name": "", "inputs": ["A"], "compute": compute},
        {"name": "GEN", "inputs": (name for name in ["B"]), "compute": compute},  # a generator, read once
        AsObject(),
    ]
    derived, problems = derived_parameters_from_plugin(_plugin(items), {"A": {}, "B": {}}, {})

    assert list(derived) == ["SUM", "GEN", "OBJ"]
    assert derived["SUM"] == DerivedParameter("SUM", "sum", ("A", "B"), compute, "V", "demo")
    assert derived["GEN"].inputs == ("B",) and derived["GEN"].description == "GEN"
    assert problems == [
        "derived parameter 'A' left out: MUST has a parameter with that name",
        "derived parameter 'SUM' left out: the name is used twice",
        "derived parameter 'NOFUNC' left out: it has no callable compute",
        "derived parameter 'NOINPUTS' left out: it has no inputs (a list of MUST parameter names)",
        "derived parameter 'TEXT' left out: it has no inputs (a list of MUST parameter names)",
        "derived parameter 'UNKNOWN' left out: input(s) not known to MUST: ZZ",
        "derived parameter '' left out: it has no name",
    ]


def test_a_bad_hook_result_gives_no_derived_parameters():
    derived, problems = derived_parameters_from_plugin(_plugin({"not": "a list"}), {}, {})
    assert derived == {} and "must return a list" in problems[0]


def test_check_computed():
    aware = dt.datetime(2026, 1, 1, 1, tzinfo=dt.timezone(dt.timedelta(hours=1)))
    assert check_computed(((T0, aware), (1, 2.5))) == ([T0, T0], [1.0, 2.5])
    with pytest.raises(ValueError, match="2 times but 1 values"):
        check_computed(([T0, T0], [1]))
    with pytest.raises(ValueError, match="numbers"):
        check_computed(([T0], ["1"]))
    with pytest.raises(ValueError, match="numbers"):
        check_computed(([T0], [True]))
    with pytest.raises(ValueError, match="must be a datetime"):
        check_computed((["2026-01-01"], [1]))
    with pytest.raises(ValueError, match="two sequences"):
        check_computed(None)


def _fetcher(pages, fetched):
    async def fetch_input(name, index):
        fetched.append((name, index))
        return pages[name]

    return fetch_input


def _result(n, **kwargs):
    return FetchResult([T0 + dt.timedelta(seconds=i) for i in range(n)], [float(i) for i in range(n)], True, **kwargs)


def test_fetch_derived_computes_from_its_inputs():
    seen = {}

    def compute(inputs):
        seen.update(inputs)
        (times, a), (_, b) = inputs["A"], inputs["B"]
        return times, [x + y for x, y in zip(a, b)]

    parameter = DerivedParameter("SUM", "sum", ("A", "B"), compute)
    fetched = []
    pages = {"A": _result(3), "B": _result(3, truncated=True)}
    result = asyncio.run(fetch_derived(parameter, _fetcher(pages, fetched)))

    assert fetched == [("A", 1), ("B", 2)] and list(seen) == ["A", "B"]
    assert result.values == [0.0, 2.0, 4.0] and result.responded and result.truncated and result.incomplete
    assert result.error is None


def test_fetch_derived_without_data_for_an_input_does_not_compute():
    def compute(_inputs):
        raise AssertionError("not called")

    parameter = DerivedParameter("SUM", "sum", ("A", "B", "C"), compute)
    fetched = []
    result = asyncio.run(fetch_derived(parameter, _fetcher({"A": _result(2), "B": _result(0)}, fetched)))
    assert fetched == [("A", 1), ("B", 2)]  # C isn't fetched any more
    assert result.timestamps == [] and result.error is None


def test_fetch_derived_stops_between_inputs():
    stop = asyncio.Event()

    async def main():
        fetched = []

        async def fetch_input(name, index):
            fetched.append(name)
            stop.set()  # Escape while the first input was fetched (completely)
            return _result(2)

        parameter = DerivedParameter("SUM", "sum", ("A", "B"), lambda inputs: inputs["A"])
        return await fetch_derived(parameter, fetch_input, stop), fetched

    result, fetched = asyncio.run(main())
    assert fetched == ["A"] and result.stopped and result.timestamps == []


def test_fetch_derived_reports_a_failing_compute():
    def compute(_inputs):
        raise RuntimeError("bad input")

    parameter = DerivedParameter("BAD", "bad", ("A",), compute)
    result = asyncio.run(fetch_derived(parameter, _fetcher({"A": _result(2)}, [])))
    assert result.error == "Computing BAD failed: bad input" and result.timestamps == []

    parameter = DerivedParameter("BAD", "bad", ("A",), lambda inputs: 42)
    result = asyncio.run(fetch_derived(parameter, _fetcher({"A": _result(2)}, [])))
    assert result.error == "Computing BAD failed: compute must return (times, values): two sequences"


def test_derived_metadata_has_every_metadata_field():
    from must_tui.must_app import PARAMETER_METADATA_FIELDS, parameter_data_range

    metadata = derived_parameter_metadata(DerivedParameter("SUM", "sum", ("A",), print, "V", "demo"))
    assert list(metadata) == PARAMETER_METADATA_FIELDS  # each row of the panel is overwritten
    with pytest.raises(ValueError, match="A derived parameter has no data range on MUST."):
        parameter_data_range(metadata)


def test_fetch_derived_gives_compute_the_inputs_in_time_order():
    unsorted = FetchResult([T0 + dt.timedelta(seconds=s) for s in (2, 0, 1)], [2.0, 0.0, 1.0], True)
    parameter = DerivedParameter("COPY", "copy", ("A",), lambda inputs: inputs["A"])
    result = asyncio.run(fetch_derived(parameter, _fetcher({"A": unsorted}, [])))
    assert result.values == [0.0, 1.0, 2.0] and result.timestamps == [T0 + dt.timedelta(seconds=s) for s in range(3)]
