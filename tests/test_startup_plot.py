"""Plotting from the command line: `must-tui --plot PATTERN [--start TIME] [--end TIME] [--backend matplotlib]`."""

import asyncio
import datetime as dt

import pytest
from textual.widgets import Input

import must_tui.fetching as fetching
import must_tui.must_app as must_app
from must_tui.__main__ import main as cli_main
from must_tui.startup_plot import StartupPlot, startup_plot_from_args
from must_tui.time_range_input import TimeRange, format_datetime

NOW = dt.datetime(2025, 12, 10, 12, 0, 0)
CATALOG = {
    "CFBA1687": {"description": "FC2_1_T_CCD_VAL"},
    "CFBA4579": {"description": "FC2_2_T_CCD_VAL"},
    "CFBA1688": {"description": "FC2_1_T_HK_P_VAL"},
    "CNAA0966": {"description": "NC01_CCD1_TS"},
}


# --- the options --------------------------------------------------------------------------------------------------


def test_no_plotting_options_means_no_startup_plot():
    assert startup_plot_from_args(None, None, None, "tui") is None


def test_patterns_backend_and_a_relative_range():
    plot = startup_plot_from_args(["t_ccd_val", "NC01"], "now-7d", None, "matplotlib", now=NOW)
    assert plot == StartupPlot(("t_ccd_val", "NC01"), TimeRange(NOW - dt.timedelta(days=7), NOW), "matplotlib")


@pytest.mark.parametrize(
    "start, end, expected",
    [
        (None, "2025-12-02", TimeRange(dt.datetime(2025, 12, 1), dt.datetime(2025, 12, 2))),  # a day before --end
        ("end-6h", "2025-12-02", TimeRange(dt.datetime(2025, 12, 1, 18), dt.datetime(2025, 12, 2))),
        ("2025-12-01 06:00", "start+2h", TimeRange(dt.datetime(2025, 12, 1, 6), dt.datetime(2025, 12, 1, 8))),
        ("yesterday", None, TimeRange(dt.datetime(2025, 12, 9), NOW)),  # until now
    ],
)
def test_time_range_options(start, end, expected):
    assert startup_plot_from_args(None, start, end, now=NOW).time_range == expected


@pytest.mark.parametrize(
    "patterns, start, end, message",
    [
        (["("], None, None, "not a valid regular expression"),
        (None, "now", "now-1d", "must be before the end"),
        (None, "the day after", None, "--start 'the day after'"),
    ],
)
def test_invalid_options_are_errors(patterns, start, end, message):
    with pytest.raises(ValueError, match=message):
        startup_plot_from_args(patterns, start, end, now=NOW)


def test_the_command_line_rejects_an_invalid_option_before_starting(monkeypatch, capsys):
    monkeypatch.setattr("sys.argv", ["must-tui", "--plot", "("])
    with pytest.raises(SystemExit) as exit_info:
        cli_main()
    assert exit_info.value.code == 2
    assert "--plot '(' is not a valid regular expression" in capsys.readouterr().err


def test_the_command_line_passes_the_startup_plot_to_the_app(monkeypatch):
    created = {}

    class FakeApp:
        def __init__(self, **kwargs):
            created.update(kwargs)
            self.log = type("Log", (), {"info": staticmethod(lambda *_args: None)})()

        def run(self):
            pass

    monkeypatch.setattr("must_tui.__main__.MUSTApp", FakeApp)
    monkeypatch.setenv("MUST_LINK_BASE_URL", "http://x")  # no offer to create a config
    monkeypatch.setattr("sys.argv", ["must-tui", "--plot", "T_CCD", "--backend", "matplotlib"])
    cli_main()
    assert created["startup_plot"] == StartupPlot(("T_CCD",), None, "matplotlib")


# --- the app ------------------------------------------------------------------------------------------------------


@pytest.fixture
def startup_app(monkeypatch):
    """The real startup (`_initialize_and_show_main_screen()`) with a fake MUST; records what is fetched."""

    fetched: list[tuple[str, str, str]] = []
    notifications: list[tuple[str, str]] = []
    matplotlib = {"started": 0}

    async def fake_login(**_kwargs):
        return must_app.MustContext(base_url="http://x", token="t", authenticated=True)

    async def fake_load_catalog(data_provider, ctx, force_refresh=False):
        return dict(CATALOG)

    async def fake_get_parameter_data(_ctx, _provider, name, start, end, paginated=False, truncated=None):
        fetched.append((name, start, end))
        ms = int(dt.datetime.fromisoformat(start).replace(tzinfo=dt.timezone.utc).timestamp() * 1000)
        yield {"content": [{"data": [{"date": str(ms + 60_000), "value": 1.0}]}]}

    fresh = dt.datetime.now(dt.timezone.utc)
    monkeypatch.setattr(must_app, "login", fake_login)
    monkeypatch.setattr(must_app, "load_parameter_catalog_async", fake_load_catalog)
    monkeypatch.setattr(must_app, "get_parameter_cache_updated_at", lambda data_provider=None: fresh)
    monkeypatch.setattr(fetching, "get_parameter_data", fake_get_parameter_data)
    monkeypatch.setattr(must_app.MUSTApp, "_matplotlib_backend_available", lambda self: True)
    monkeypatch.setattr(must_app.MatplotlibPlotter, "start", lambda self: matplotlib.update(started=1))
    # Else the app's window check (every 0.5 s) sees no process and goes back to the TUI plot.
    monkeypatch.setattr(must_app.MatplotlibPlotter, "is_running", lambda self: bool(matplotlib["started"]))

    def make(plot):
        app = must_app.MUSTApp(startup_plot=plot)
        app.notify = lambda message, severity="information", **_kwargs: notifications.append((message, severity))
        return app

    return make, fetched, notifications, matplotlib


async def _started(app, pilot):
    for _ in range(250):
        if isinstance(app.screen, must_app.MainScreen) and not any(
            worker.group in ("startup", "plot-many") and worker.is_running for worker in app.workers
        ):
            break
        await pilot.pause(0.02)
    await app.workers.wait_for_complete()
    await pilot.pause()


def test_startup_plots_the_matches_for_the_range_with_the_backend(startup_app):
    make, fetched, notifications, matplotlib = startup_app
    time_range = TimeRange(dt.datetime(2025, 12, 1), dt.datetime(2025, 12, 2))
    app = make(StartupPlot(("t_ccd_val",), time_range, "matplotlib"))

    async def main():
        async with app.run_test(size=(140, 40)) as pilot:
            await _started(app, pilot)

            assert sorted(name for name, _, _ in fetched) == ["CFBA1687", "CFBA4579"]
            assert {(start, end) for _, start, end in fetched} == {("2025-12-01 00:00:00", "2025-12-02 00:00:00")}
            assert app.plot_widget.labels == ["CFBA1687", "CFBA4579"]  # list order
            assert app.time_range == time_range and app.recent_time_ranges[0] == time_range
            assert app.screen.query_one("#time-range-start", Input).value == format_datetime(time_range.start)
            assert app.screen.query_one("#input-search", Input).value == "t_ccd_val"
            assert app.plot_backend == "matplotlib" and matplotlib["started"] == 1
            assert app.matplotlib_plotter.labels == ["CFBA1687", "CFBA4579"]
            assert ("Plotted 2 of 2 parameter(s).", "information") in notifications

    asyncio.run(main())


def test_several_patterns_and_one_that_matches_nothing(startup_app):
    make, fetched, notifications, _ = startup_app
    app = make(StartupPlot(("NC01_CCD1", "HK_P", "NO_SUCH_THING")))

    async def main():
        async with app.run_test(size=(140, 40)) as pilot:
            await _started(app, pilot)

            assert app.plot_widget.labels == ["CNAA0966", "CFBA1688"]  # in pattern order
            assert app.plot_backend == "textual"
            assert ("No parameter matches 'NO_SUCH_THING'.", "warning") in notifications
            assert app.screen.query_one("#input-search", Input).value == "NC01_CCD1|HK_P|NO_SUCH_THING"

    asyncio.run(main())


def test_a_time_range_without_patterns_only_sets_the_range(startup_app):
    make, fetched, _notifications, _ = startup_app
    time_range = TimeRange(dt.datetime(2025, 11, 1), dt.datetime(2025, 11, 3))
    app = make(StartupPlot((), time_range))

    async def main():
        async with app.run_test(size=(140, 40)) as pilot:
            await _started(app, pilot)
            assert fetched == [] and app.time_range == time_range and app.recent_time_ranges[0] == time_range

    asyncio.run(main())
