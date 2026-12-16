"""Saving the plotted data as CSV in the TUI (Ctrl+S); the CSV itself is tested in test_csv_export.py."""

import asyncio
import csv
import datetime as dt
from pathlib import Path

from textual.widgets import Checkbox, Input, Label

import must_tui.csv_export as csv_export
import must_tui.fetching as fetching
import must_tui.must_app as must_app
from must_tui.dialogs import ErrorDialog, SaveDataDialog
from must_tui.must import MustContext
from must_tui.time_range_input import TimeRange

DAY = TimeRange(dt.datetime(2025, 12, 1), dt.datetime(2025, 12, 2))


def _ms(moment):
    return int(moment.replace(tzinfo=dt.timezone.utc).timestamp() * 1000)


def _rows(path):
    with open(path, newline="") as file:
        return list(csv.reader(file))


async def _wait_for(pilot, condition, what):
    for _ in range(100):
        if condition():
            return
        await pilot.pause(0.02)
    raise AssertionError(f"timed out waiting for {what}")


def test_ctrl_s_saves_the_fetched_samples_or_each_parameters_full_range(monkeypatch, tmp_path):
    requests = []
    notifications = []

    async def fake_initialize(self):
        self.install_screen(must_app.MainScreen(), name="main")
        self.push_screen("main")

    async def fake_data(_ctx, _provider, name, start, end, paginated=False, truncated=None):
        requests.append((name, start, end))
        first = dt.datetime.fromisoformat(start)
        yield {"content": [{"data": [{"date": str(_ms(first + dt.timedelta(hours=h))), "value": float(h)}
                                     for h in range(4)]}]}

    async def fake_metadata(_ctx, name):
        return [{"provider": "PLATO", "first-sample": "2025-06-01 00:00:00", "last-sample": "2025-06-03 00:00:00"}]

    monkeypatch.setattr(must_app.MUSTApp, "_initialize_and_show_main_screen", fake_initialize)
    monkeypatch.setattr(fetching, "get_parameter_data", fake_data)
    monkeypatch.setattr(csv_export, "get_parameter_metadata", fake_metadata)
    app = must_app.MUSTApp()
    app.time_range = DAY
    app.notify = lambda message, severity="information", **_kwargs: notifications.append((message, severity))
    path = tmp_path / "plot.csv"

    async def main():
        async with app.run_test(size=(120, 40)) as pilot:
            await _wait_for(pilot, lambda: isinstance(app.screen, must_app.MainScreen), "the main screen")
            await pilot.press("ctrl+s")  # nothing plotted
            assert notifications[-1] == ("Nothing is plotted: there is no data to save.", "information")

            times = [DAY.start + dt.timedelta(minutes=m) for m in range(3)]
            app.plot_model.add("A", times, [1.0, 2.0, 3.0], DAY)
            app.plot_model.add("B", times[:2], [5.0, 6.0], DAY)
            app.plot_widget.refresh_detail()

            await pilot.press("ctrl+s")
            await _wait_for(pilot, lambda: isinstance(app.screen, SaveDataDialog), "the save dialog")
            dialog = app.screen
            first_proposal = dialog.query_one("#inp-save-path", Input).value
            assert first_proposal == str(Path.cwd() / "A_B_2025-12-01T0000_2025-12-02T0000.csv")  # a fresh start
            assert "the 5 samples of the 2 plotted" in str(dialog.query_one("#lbl-save-what", Label).content)
            box = dialog.query_one("#chk-save-full-range", Checkbox)
            assert box.disabled  # not connected to MUST
            dialog.query_one("#inp-save-path", Input).value = str(path)
            await pilot.click("#btn-dialog-save")
            await _wait_for(pilot, lambda: path.exists() and notifications[-1][0].startswith("Saved"), "the file")
            assert _rows(path) == [
                ["time_utc", "parameter", "value"],
                ["2025-12-01T00:00:00.000", "A", "1.0"], ["2025-12-01T00:01:00.000", "A", "2.0"],
                ["2025-12-01T00:02:00.000", "A", "3.0"],
                ["2025-12-01T00:00:00.000", "B", "5.0"], ["2025-12-01T00:01:00.000", "B", "6.0"],
            ]
            assert notifications[-1] == (f"Saved 5 samples of 2 parameter(s) to {path}.", "information")
            assert requests == []  # the default doesn't ask MUST

            # Connected: the full data range, with its warning; the file exists, so it asks first.
            app.fetcher.ctx = MustContext(base_url="http://x", token="t", authenticated=True)
            await pilot.press("ctrl+s")
            await _wait_for(pilot, lambda: isinstance(app.screen, SaveDataDialog), "the save dialog")
            dialog = app.screen
            # The folder of the last file saved in this session (never stored).
            assert dialog.query_one("#inp-save-path", Input).value == str(
                tmp_path.resolve() / "A_B_2025-12-01T0000_2025-12-02T0000.csv")
            warning = dialog.query_one("#lbl-save-warning", Label)
            assert not warning.display
            dialog.query_one("#chk-save-full-range", Checkbox).value = True
            await pilot.pause()
            assert warning.display
            dialog.query_one("#inp-save-path", Input).value = str(path)
            await pilot.click("#btn-dialog-save")
            await _wait_for(pilot, lambda: isinstance(app.screen, ErrorDialog), "the overwrite question")
            await pilot.click("#btn-dialog-ok")
            await _wait_for(pilot, lambda: len(_rows(path)) == 9, "the full range file")
            assert sorted(requests) == [("A", "2025-06-01 00:00:00", "2025-06-03 00:00:00"),
                                        ("B", "2025-06-01 00:00:00", "2025-06-03 00:00:00")]
            assert _rows(path)[1] == ["2025-06-01T00:00:00.000", "A", "0.0"]
            assert app.plot_model.names() == ["A", "B"] and len(app.plot_model.series[0].timestamps) == 3

    asyncio.run(main())
