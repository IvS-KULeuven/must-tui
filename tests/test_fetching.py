"""`Fetcher`: fetching parameter data without any widget (what a GUI front-end builds on)."""

import asyncio
import datetime as dt

import pytest

import must_tui.fetching as fetching
from must_tui.catalog import ParameterCatalog
from must_tui.datetimes import TimeRange
from must_tui.series import DerivedParameter

DAY = TimeRange(dt.datetime(2025, 12, 1), dt.datetime(2025, 12, 2))
HANG = object()
"""A page that never comes."""


def _ms(value: dt.datetime) -> int:
    return int(value.replace(tzinfo=dt.timezone.utc).timestamp() * 1000)


@pytest.fixture
def must(monkeypatch):
    """A fake MUST: `plan[name]` lists the page sizes (or HANG, or an exception to raise); records concurrency."""

    plan: dict[str, list] = {}
    state = {"active": 0, "max_active": 0, "requests": []}

    async def fake_get_parameter_data(ctx, provider, name, start, end, paginated=False, truncated=None):
        state["requests"].append((provider, name, start, end, paginated))
        state["active"] += 1
        state["max_active"] = max(state["max_active"], state["active"])
        try:
            first = dt.datetime.fromisoformat(start)
            offset = 0
            for size in plan[name]:
                await asyncio.sleep(0.01)
                if size is HANG:
                    await asyncio.Event().wait()
                if isinstance(size, Exception):
                    raise size
                data = [
                    {"date": str(_ms(first + dt.timedelta(minutes=offset + m))), "value": float(m)} for m in range(size)
                ]
                offset += size
                yield {"content": [{"data": data}]}
        finally:
            state["active"] -= 1

    monkeypatch.setattr(fetching, "get_parameter_data", fake_get_parameter_data)
    return plan, state


def test_pages_are_collected_with_progress(must):
    plan, state = must
    plan["A"] = [3, 2]
    progress = []
    fetcher = fetching.Fetcher("PLATO", ParameterCatalog())

    result = asyncio.run(fetcher.fetch_parameter_data("A", DAY, on_progress=progress.append))

    assert len(result.timestamps) == len(result.values) == 5 and result.responded and not result.incomplete
    assert progress == ["3 samples", "5 samples"]
    assert state["requests"] == [("PLATO", "A", "2025-12-01 00:00:00", "2025-12-02 00:00:00", True)]


def test_many_in_order_limited_in_parallel_and_one_failing_doesnt_stop_the_others(must):
    plan, state = must
    plan.update({name: [1, 1] for name in "ABCDE"})
    plan["C"] = [RuntimeError("MUST said no")]
    fetcher = fetching.Fetcher("PLATO", ParameterCatalog())
    lines = []

    async def run():
        with fetcher.stoppable("Loading…") as (stop, set_progress):
            return await fetcher.fetch_many(list("EDCBA"), DAY, stop, lambda text: lines.append(text), "Loading")

    results = asyncio.run(run())

    assert list(results) == list("EDCBA")  # the order asked for, not the order finished
    assert results["C"].error == "Fetching C failed: MUST said no"
    assert all(len(results[name].values) == 2 for name in "ABDE")
    assert state["max_active"] == fetching.MAX_PARALLEL_FETCHES
    assert lines[-1] == "Loading 5 parameters: 5/5 done"


def test_stop_all_keeps_what_was_fetched_and_reports_progress(must):
    plan, _state = must
    plan["A"] = [4, HANG]
    events = []
    fetcher = fetching.Fetcher("PLATO", ParameterCatalog(), on_progress=lambda: events.append("progress"),
                               on_busy=lambda: events.append("busy"), stop_hint="Stop button")

    async def run():
        with fetcher.stoppable("Loading A…") as (stop, set_progress):
            task = asyncio.ensure_future(
                fetcher.fetch_parameter_data("A", DAY, stop, lambda text: set_progress(f"Loading A: {text}"))
            )
            while fetcher.progress_text() != "Loading A: 4 samples – Stop button":
                await asyncio.sleep(0.01)
            assert fetcher.busy
            fetcher.stop_all()
            assert fetcher.progress_text() == ""  # stopped ones aren't shown
            return await task

    result = asyncio.run(run())
    assert result.stopped and len(result.values) == 4
    assert not fetcher.busy and fetcher.stops == {}
    assert events.count("busy") == 2 and "progress" in events


def test_a_derived_parameter_fetches_its_inputs_from_the_catalog(must):
    plan, state = must
    plan.update({"IN_A": [2], "IN_B": [2]})
    catalog = ParameterCatalog()
    catalog.derived = {
        "SUM": DerivedParameter("SUM", "sum", ("IN_A", "IN_B"), lambda inputs: inputs["IN_A"]),
    }
    progress = []

    fetcher = fetching.Fetcher("PLATO", catalog)
    result = asyncio.run(fetcher.fetch_parameter_data("SUM", DAY, on_progress=progress.append))

    assert [request[1] for request in state["requests"]] == ["IN_A", "IN_B"]  # never "SUM"
    assert len(result.values) == 2 and result.error is None
    assert progress[0] == "input 1/2 IN_A…"
