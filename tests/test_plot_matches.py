"""Plotting all matches at once (Ctrl+T), and fetching several parameters at the same time."""

import asyncio
import contextlib
import datetime as dt

import pytest
from textual.worker import WorkerCancelled

import must_tui.must_app as must_app
from must_tui.dialogs import ErrorDialog
from must_tui.series import DerivedParameter
from must_tui.time_range_input import TimeRange

START = dt.datetime(2025, 12, 1)
DAY = TimeRange(START, START + dt.timedelta(days=1))
HANG = None
"""In a page plan: the request for this page never returns (until stopped)."""

CATALOG = ["FC2_1_T_CCD_VAL", "FC2_2_T_CCD_VAL", "FC2_3_T_CCD_VAL", "FC2_1_T_HK_P_VAL"]


def _ms(moment):
    return int(moment.replace(tzinfo=dt.timezone.utc).timestamp() * 1000)


@pytest.fixture
def plot_app(monkeypatch):
    """The real MainScreen with a fake MUST: `plan[name]` = page sizes (`HANG`: a page that never comes), `delay[name]`
    = seconds before the first page, `fail` = names whose fetch raises. `state` records the requests and how many ran
    at the same time."""

    plan: dict[str, list] = {}
    delay: dict[str, float] = {}
    fail: set[str] = set()
    state = {"active": 0, "max_active": 0, "requests": []}
    notifications: list[tuple[str, str]] = []

    async def fake_initialize(self):
        self.install_screen(must_app.MainScreen(), name="main")
        self.push_screen("main")

    async def fake_get_parameter_data(_ctx, _provider, name, start, end, paginated=False, truncated=None):
        state["requests"].append(name)
        state["active"] += 1
        state["max_active"] = max(state["max_active"], state["active"])
        try:
            await asyncio.sleep(delay.get(name, 0))
            if name in fail:
                raise RuntimeError("connection reset")
            first = dt.datetime.fromisoformat(start)
            offset = 0
            for size in plan.get(name, [10]):
                if size is HANG:
                    await asyncio.Event().wait()
                data = [
                    {"date": str(_ms(first + dt.timedelta(minutes=offset + m))), "value": float(m)}
                    for m in range(size)
                ]
                offset += size
                yield {"content": [{"data": data}]}
        finally:
            state["active"] -= 1

    monkeypatch.setattr(must_app.MUSTApp, "_initialize_and_show_main_screen", fake_initialize)
    monkeypatch.setattr(must_app, "get_parameter_data", fake_get_parameter_data)
    app = must_app.MUSTApp()
    app.time_range = DAY
    app.notify = lambda message, severity="information", **_kwargs: notifications.append((message, severity))
    return app, plan, delay, fail, state, notifications


async def _main_screen(app, pilot, catalog=CATALOG):
    while not isinstance(app.screen, must_app.MainScreen):
        await pilot.pause(0.05)
    await pilot.pause()
    app._apply_parameter_catalog({name: {"description": ""} for name in catalog})
    await pilot.pause()


async def _until(pilot, condition, timeout=5.0):
    for _ in range(int(timeout / 0.02)):
        if condition():
            return
        await pilot.pause(0.02)
    assert condition()


async def _search(app, pilot, text):
    search_input, option_list = app._get_main_controls()
    search_input.value = text
    await pilot.pause()
    await _until(pilot, lambda: not option_list.loading)


async def _plot_matches(app, pilot):
    await pilot.press("ctrl+t")
    await pilot.pause()
    await app.workers.wait_for_complete()
    await pilot.pause()


def test_ctrl_t_plots_every_match_in_list_order_with_one_notification(plot_app):
    app, plan, delay, _fail, state, notifications = plot_app
    plan.update({"FC2_1_T_CCD_VAL": [30], "FC2_2_T_CCD_VAL": [20], "FC2_3_T_CCD_VAL": [10]})
    delay["FC2_1_T_CCD_VAL"] = 0.3  # finishes last, but is first in the list

    async def main():
        async with app.run_test(size=(120, 40)) as pilot:
            await _main_screen(app, pilot)
            await _search(app, pilot, "t_ccd_val")
            await _plot_matches(app, pilot)

            plot = app.plot_widget
            assert plot.labels == ["FC2_1_T_CCD_VAL", "FC2_2_T_CCD_VAL", "FC2_3_T_CCD_VAL"]
            assert [len(times) for times in plot.time] == [30, 20, 10]
            assert plot.fetched_ranges == [(DAY, False)] * 3
            assert plot.xlimits == (DAY.start, DAY.end)
            assert state["max_active"] == 3  # fetched at the same time
            assert notifications == [("Plotted 3 of 3 parameter(s).", "information")]
            assert not plot.loading and app.fetch_progress_text() == ""

    asyncio.run(main())


def test_at_most_max_parallel_fetches_run_at_once(plot_app, monkeypatch):
    app, _plan, delay, _fail, state, notifications = plot_app
    names = [f"PAR_{i}" for i in range(7)]
    delay.update({name: 0.05 for name in names})

    async def main():
        async with app.run_test(size=(120, 40)) as pilot:
            await _main_screen(app, pilot, names)
            await _plot_matches(app, pilot)  # empty search: the whole list

            assert app.plot_widget.labels == names
            assert state["max_active"] == must_app.MAX_PARALLEL_FETCHES
            assert notifications[-1] == ("Plotted 7 of 7 parameter(s).", "information")

    asyncio.run(main())


def test_derived_parameters_in_a_batch_dont_deadlock_with_one_slot(plot_app, monkeypatch):
    """The limit is per MUST request: a derived parameter must not hold a slot while its inputs wait for one."""

    app, _plan, _delay, _fail, state, notifications = plot_app
    monkeypatch.setattr(must_app, "MAX_PARALLEL_FETCHES", 1)
    app._fetch_slots = asyncio.Semaphore(1)
    derived = {
        name: DerivedParameter(name, "sum", ("IN_A", "IN_B"), lambda inputs: inputs["IN_A"], plugin="test")
        for name in ("DER_1", "DER_2")
    }

    async def main():
        async with app.run_test(size=(120, 40)) as pilot:
            await _main_screen(app, pilot, ["IN_A", "IN_B"])
            app.derived = derived
            app._build_options()
            await pilot.pause()
            await _search(app, pilot, "DER_")
            await pilot.press("ctrl+t")
            await pilot.pause()
            await asyncio.wait_for(app.workers.wait_for_complete(), timeout=5)
            await pilot.pause()

            assert app.plot_widget.labels == ["DER_1", "DER_2"]
            assert state["max_active"] == 1
            assert notifications[-1] == ("Plotted 2 of 2 parameter(s).", "information")

    asyncio.run(main())


def test_a_failing_fetch_doesnt_stop_the_others(plot_app):
    app, _plan, _delay, fail, _state, notifications = plot_app
    fail.add("FC2_2_T_CCD_VAL")

    async def main():
        async with app.run_test(size=(120, 40)) as pilot:
            await _main_screen(app, pilot)
            await _search(app, pilot, "T_CCD_VAL")
            await _plot_matches(app, pilot)

            assert app.plot_widget.labels == ["FC2_1_T_CCD_VAL", "FC2_3_T_CCD_VAL"]
            message, severity = notifications[-1]
            assert message == "Plotted 2 of 3 parameter(s). Failed (see the log): FC2_2_T_CCD_VAL."
            assert severity == "warning"

    asyncio.run(main())


def test_already_plotted_parameters_are_skipped(plot_app):
    app, _plan, _delay, _fail, state, notifications = plot_app

    async def main():
        async with app.run_test(size=(120, 40)) as pilot:
            await _main_screen(app, pilot)
            await app.plot_parameter("FC2_2_T_CCD_VAL").wait()
            state["requests"].clear()
            await _search(app, pilot, "T_CCD_VAL")
            await _plot_matches(app, pilot)

            assert app.plot_widget.labels == ["FC2_2_T_CCD_VAL", "FC2_1_T_CCD_VAL", "FC2_3_T_CCD_VAL"]
            assert sorted(state["requests"]) == ["FC2_1_T_CCD_VAL", "FC2_3_T_CCD_VAL"]
            assert notifications[-1] == ("Plotted 2 of 2 parameter(s). 1 already plotted.", "information")

            notifications.clear()
            await _plot_matches(app, pilot)
            assert notifications == [("All 3 parameter(s) are plotted already.", "information")]

    asyncio.run(main())


def test_escape_stops_and_plots_what_arrived(plot_app):
    app, plan, _delay, _fail, _state, notifications = plot_app
    plan.update({"FC2_1_T_CCD_VAL": [30], "FC2_2_T_CCD_VAL": [5, HANG], "FC2_3_T_CCD_VAL": [HANG]})

    async def main():
        async with app.run_test(size=(120, 40)) as pilot:
            await _main_screen(app, pilot)
            await _search(app, pilot, "T_CCD_VAL")
            await pilot.press("ctrl+t")
            await _until(pilot, lambda: "FC2_2_T_CCD_VAL: 5 samples" in app.fetch_progress_text())
            assert app.fetch_progress_text().startswith("Loading 3 parameters: 1/3 done")
            await pilot.press("escape")
            await app.workers.wait_for_complete()
            await pilot.pause()

            plot = app.plot_widget
            assert plot.labels == ["FC2_1_T_CCD_VAL", "FC2_2_T_CCD_VAL"]
            assert plot.fetched_ranges == [(DAY, False), (DAY, True)]
            message, severity = notifications[-1]
            assert message == (
                "Stopped: Plotted 2 of 3 parameter(s). Not loaded: FC2_3_T_CCD_VAL. "
                "Only partial data for: FC2_2_T_CCD_VAL."
            )
            assert severity == "warning"
            assert app.fetch_progress_text() == "" and not plot.loading

    asyncio.run(main())


def test_picking_one_parameter_doesnt_cancel_plotting_all_matches(plot_app):
    app, _plan, delay, _fail, _state, _notifications = plot_app
    delay.update({"FC2_1_T_CCD_VAL": 0.2, "FC2_2_T_CCD_VAL": 0.2, "FC2_3_T_CCD_VAL": 0.2})

    async def main():
        async with app.run_test(size=(120, 40)) as pilot:
            await _main_screen(app, pilot)
            await _search(app, pilot, "T_CCD_VAL")
            await pilot.press("ctrl+t")
            await pilot.pause()
            app.plot_parameter("FC2_1_T_HK_P_VAL")
            await app.workers.wait_for_complete()
            await pilot.pause()

            assert sorted(app.plot_widget.labels) == sorted(CATALOG)

    asyncio.run(main())


def test_jump_mode_and_a_running_search_are_refused(plot_app):
    app, _plan, _delay, _fail, state, notifications = plot_app

    async def main():
        async with app.run_test(size=(120, 40)) as pilot:
            await _main_screen(app, pilot)
            await pilot.press("ctrl+j")  # jump mode
            await _plot_matches(app, pilot)
            assert "jump mode" in notifications[-1][0] and notifications[-1][1] == "warning"

            await pilot.press("ctrl+j")
            _, option_list = app._get_main_controls()
            option_list.loading = True  # as while a search is waiting out its debounce
            await _plot_matches(app, pilot)
            assert "still running" in notifications[-1][0]
            assert state["requests"] == [] and app.plot_widget.labels == []

    asyncio.run(main())


def test_many_matches_ask_first_and_too_many_are_refused(plot_app, monkeypatch):
    app, _plan, _delay, _fail, state, notifications = plot_app
    monkeypatch.setattr(must_app, "PLOT_MATCHES_CONFIRM", 2)
    monkeypatch.setattr(must_app, "MAX_PLOT_MATCHES", 3)

    async def main():
        async with app.run_test(size=(120, 40)) as pilot:
            await _main_screen(app, pilot)
            await _plot_matches(app, pilot)  # 4 in the list: more than 3
            assert notifications[-1][0].startswith("4 parameters is too many to plot at once (at most 3)")
            assert state["requests"] == []

            await _search(app, pilot, "T_CCD_VAL")  # 3: more than 2, asks first
            await pilot.press("ctrl+t")
            await _until(pilot, lambda: isinstance(app.screen, ErrorDialog))
            await pilot.press("escape")  # cancel
            await app.workers.wait_for_complete()
            assert state["requests"] == [] and app.plot_widget.labels == []

            await pilot.press("ctrl+t")
            await _until(pilot, lambda: isinstance(app.screen, ErrorDialog))
            await pilot.click("#btn-dialog-ok")
            await app.workers.wait_for_complete()
            await pilot.pause()
            assert len(app.plot_widget.labels) == 3

    asyncio.run(main())


def test_plot_all_matches_is_in_the_command_palette(plot_app):
    app = plot_app[0]

    async def main():
        async with app.run_test(size=(120, 40)) as pilot:
            await _main_screen(app, pilot)
            titles = [command.title for command in app.get_system_commands(app.screen)]
            assert "Plot all matches" in titles

    asyncio.run(main())


def test_switching_plugin_cancels_a_batch_with_its_derived_parameters(plot_app):
    """Else the batch could add the old plugin's derived series after the switch, and a reload would send their
    names to MUST."""

    app, plan, _delay, _fail, state, _notifications = plot_app
    plan["IN_A"] = [HANG]

    async def main():
        async with app.run_test(size=(120, 40)) as pilot:
            await _main_screen(app, pilot, ["IN_A", "IN_B"])
            app.derived = {"DER_1": DerivedParameter("DER_1", "d", ("IN_A",), lambda inputs: inputs["IN_A"])}
            app._build_options()
            await pilot.pause()
            await _search(app, pilot, "DER_")
            await pilot.press("ctrl+t")
            await _until(pilot, lambda: "IN_A" in state["requests"])

            assert await app.switch_plugin(None)
            with contextlib.suppress(WorkerCancelled):  # the batch was cancelled: that's the point
                await asyncio.wait_for(app.workers.wait_for_complete(), timeout=5)  # not cancelled: IN_A hangs
            await pilot.pause()

            assert app.plot_widget.labels == []
            assert "DER_1" not in state["requests"]

    asyncio.run(main())
