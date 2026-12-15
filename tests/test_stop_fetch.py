"""Stopping a slow fetch with Escape: what arrived until then is plotted, marked incomplete."""

import asyncio
import datetime as dt

import pytest

import must_tui.fetching as fetching
import must_tui.must_app as must_app
from must_tui.time_range_input import TimeRange

START = dt.datetime(2025, 12, 1)
DAY = TimeRange(START, START + dt.timedelta(days=1))
HANG = None
"""In a page plan: the request for this page never returns (until stopped)."""


def _ms(moment):
    return int(moment.replace(tzinfo=dt.timezone.utc).timestamp() * 1000)


@pytest.fixture
def stop_app(monkeypatch):
    """The real MainScreen with a fake MUST: `plan[name]` is a list of page sizes, `HANG` for a page that hangs."""

    plan: dict[str, list] = {}
    notifications: list[tuple[str, str]] = []

    async def fake_initialize(self):
        self.install_screen(must_app.MainScreen(), name="main")
        self.push_screen("main")

    async def fake_get_parameter_data(_ctx, _provider, name, start, end, paginated=False, truncated=None):
        first = dt.datetime.fromisoformat(start)
        offset = 0
        for size in plan[name]:
            if size is HANG:
                await asyncio.Event().wait()
            data = [
                {"date": str(_ms(first + dt.timedelta(minutes=offset + m))), "value": float(m)} for m in range(size)
            ]
            offset += size
            yield {"content": [{"data": data}]}

    monkeypatch.setattr(must_app.MUSTApp, "_initialize_and_show_main_screen", fake_initialize)
    monkeypatch.setattr(fetching, "get_parameter_data", fake_get_parameter_data)
    app = must_app.MUSTApp()
    app.time_range = DAY
    app.notify = lambda message, severity="information", **_kwargs: notifications.append((message, severity))
    return app, plan, notifications


async def _main_screen(app, pilot):
    while not isinstance(app.screen, must_app.MainScreen):
        await pilot.pause(0.05)
    await pilot.pause()


async def _until(pilot, condition, timeout=5.0):
    for _ in range(int(timeout / 0.02)):
        if condition():
            return
        await pilot.pause(0.02)
    assert condition()


def test_escape_stops_a_fetch_and_plots_what_arrived(stop_app):
    app, plan, notifications = stop_app
    plan["PAR_A"] = [60, 40, HANG]

    async def main():
        async with app.run_test(size=(120, 40)) as pilot:
            await _main_screen(app, pilot)
            assert app.check_action("stop_fetch", ()) is False  # nothing to stop: Escape isn't taken

            worker = app.plot_parameter("PAR_A")
            await _until(pilot, lambda: "100 samples" in app.fetch_progress_text())
            assert app.fetch_progress_text() == "Loading PAR_A: 100 samples – Esc: stop"
            assert app.plot_widget.loading and app.check_action("stop_fetch", ()) is True
            label = app.screen.query_one("#fetch-progress")
            assert label.display and str(label.render()) == "Loading PAR_A: 100 samples – Esc: stop"

            await pilot.press("escape")
            await worker.wait()
            await pilot.pause()

            assert app.plot_widget.labels == ["PAR_A"] and len(app.plot_widget.time[0]) == 100
            assert app.plot_widget.fetched_ranges == [(DAY, True)]  # incomplete: pan/zoom fetches again
            assert any(
                "Stopped loading PAR_A: plotted the 100 samples" in message and severity == "warning"
                for message, severity in notifications
            )
            assert not app.plot_widget.loading and app.fetch_progress_text() == ""
            assert not label.display
            assert app._fetch_stops == {} and app.check_action("stop_fetch", ()) is False

    asyncio.run(main())


def test_stopping_before_any_data_plots_nothing(stop_app):
    app, plan, notifications = stop_app
    plan["PAR_A"] = [HANG]

    async def main():
        async with app.run_test(size=(120, 40)) as pilot:
            await _main_screen(app, pilot)
            worker = app.plot_parameter("PAR_A")
            await _until(pilot, lambda: bool(app._fetch_stops))
            await pilot.press("escape")
            await worker.wait()
            await pilot.pause()

            assert app.plot_widget.labels == []
            assert ("Stopped loading PAR_A before any data arrived.", "information") in notifications
            assert not app.plot_widget.loading

    asyncio.run(main())


def test_picking_another_parameter_still_cancels_the_running_fetch(stop_app):
    app, plan, _notifications = stop_app
    plan["PAR_A"] = [HANG]
    plan["PAR_B"] = [10]

    async def main():
        async with app.run_test(size=(120, 40)) as pilot:
            await _main_screen(app, pilot)
            app.plot_parameter("PAR_A")
            await _until(pilot, lambda: bool(app._fetch_stops))
            await app.plot_parameter("PAR_B").wait()
            await pilot.pause()

            assert app.plot_widget.labels == ["PAR_B"] and app.plot_widget.fetched_ranges == [(DAY, False)]
            assert app._fetch_stops == {} and app.fetch_progress_text() == ""

    asyncio.run(main())


def test_escape_stops_a_reload_and_keeps_what_was_not_reloaded(stop_app):
    app, plan, notifications = stop_app
    plan["PAR_A"] = [30]
    plan["PAR_B"] = [20]
    plan["PAR_C"] = [10]

    async def main():
        async with app.run_test(size=(120, 40)) as pilot:
            await _main_screen(app, pilot)
            for name in ("PAR_A", "PAR_B", "PAR_C"):
                await app.plot_parameter(name).wait()
            await pilot.pause()

            # The new range, all three fetched at once: A reloads in full, B stops after one page, C gets nothing.
            plan["PAR_A"] = [50]
            plan["PAR_B"] = [5, HANG]
            plan["PAR_C"] = [HANG]
            new_range = TimeRange(START + dt.timedelta(days=1), START + dt.timedelta(days=2))
            app.time_range = new_range
            worker = app.reload_plotted_parameters()
            await _until(pilot, lambda: "1/3 done · PAR_B: 5 samples" in app.fetch_progress_text())
            assert app.fetch_progress_text().startswith("Reloading 3 parameters: 1/3 done")
            await pilot.press("escape")
            await worker.wait()
            await pilot.pause()

            plot = app.plot_widget
            assert plot.labels == ["PAR_A", "PAR_B", "PAR_C"]
            assert [len(times) for times in plot.time] == [50, 5, 10]  # C: its earlier series
            assert plot.fetched_ranges == [(new_range, False), (new_range, True), (DAY, False)]
            message, severity = notifications[-1]
            assert message.startswith("Stopped: Reloaded 2 of 3 parameter(s)") and severity == "warning"
            assert "Not reloaded (the earlier data is still shown): PAR_C." in message
            assert "Only partial data for: PAR_B." in message
            assert app.fetch_progress_text() == "" and not plot.loading

    asyncio.run(main())
