"""The Qt window (`must-gui`), offscreen, with MUST faked. Skipped without the `gui` extra (PySide6, qasync)."""

import asyncio
import datetime as dt
import os
import subprocess
import sys

import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
pytest.importorskip("PySide6.QtWidgets")
qasync = pytest.importorskip("qasync")

from must_tui.gui.__main__ import import_qt  # noqa: E402

import_qt()

from PySide6.QtCore import QEvent  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

import must_tui.fetching as fetching  # noqa: E402
import must_tui.gui.window as window_module  # noqa: E402
from must_tui.datetimes import TimeRange  # noqa: E402
from must_tui.mib_source import MibLoadResult  # noqa: E402
from must_tui.must import MustContext  # noqa: E402
from must_tui.profile import load_profile  # noqa: E402

DAY = TimeRange(dt.datetime(2025, 10, 1), dt.datetime(2025, 10, 2))
CATALOG = {"TEMP_A": {"description": "Temp A"}, "TEMP_B": {"description": "Temp B"}, "VOLT_C": {"description": ""}}
HANG = "hang"


@pytest.fixture(scope="module")
def qt_app():
    return QApplication.instance() or QApplication([])


def _ms(when: dt.datetime) -> int:
    return int(when.replace(tzinfo=dt.timezone.utc).timestamp() * 1000)


def _fake_must(monkeypatch, authenticated=True, catalog=CATALOG):
    """Fake login, catalog, MIB and data; returns the data requests made, as (name, start, end)."""

    requests = []
    catalog_calls = []

    async def fake_login(**_kwargs):
        return MustContext(base_url="http://x", token="t", authenticated=authenticated)

    async def fake_catalog(**_kwargs):
        catalog_calls.append(True)
        return dict(catalog)

    async def fake_mib(*_args, **_kwargs):
        return MibLoadResult(pcf={"TEMP_A": {"description": "ICU_TERM_1", "unit": "degC"}}, origin="local")

    async def fake_data(_ctx, _provider, name, start, end, paginated=False, truncated=None):
        requests.append((name, start, end))
        if name == HANG:
            await asyncio.Event().wait()
        first = dt.datetime.fromisoformat(start)
        yield {"content": [{"data": [
            {"date": str(_ms(first + dt.timedelta(minutes=minute))), "value": float(minute)} for minute in range(10)
        ]}]}

    monkeypatch.setattr(window_module, "login", fake_login)
    monkeypatch.setattr(window_module, "load_parameter_catalog_async", fake_catalog)
    monkeypatch.setattr(window_module, "load_mib_async", fake_mib)
    monkeypatch.setattr(fetching, "get_parameter_data", fake_data)
    _fake_metadata(monkeypatch, {})
    return requests, catalog_calls


def _fake_metadata(monkeypatch, records, error=None):
    """Fake `get_parameter_metadata`: `records[name]` (a list, one per data provider); returns the names asked."""

    calls = []

    async def fake_get_parameter_metadata(_ctx, name):
        calls.append(name)
        if error is not None:
            raise error
        return records.get(name, [])

    monkeypatch.setattr(window_module, "get_parameter_metadata", fake_get_parameter_metadata)
    return calls


METADATA_A = {
    "description": "ICU_TERM_1", "data-type": "DOUBLE", "first-sample": "2025-01-01 00:00:00",
    "last-sample": "2025-10-01 12:00:00", "subsystem": "TM", "id": "1823", "unit": "none", "parameter-type": "TM",
    "name": "TEMP_A", "provider": "PLATO",
}


def _select(window, name):
    """Make `name` the list's current entry, as clicking it does."""

    row = next(row for row, label in enumerate(window.list_model.labels) if window.catalog.name_of(label) == name)
    window.list_view.setCurrentIndex(window.list_model.index(row))


async def _metadata_loaded(window):
    await asyncio.sleep(window_module.METADATA_DELAY_MS / 1000 + 0.1)
    if (task := window._tasks.get("metadata")) is not None:
        await asyncio.wait([task])


def _run(qt_app, test):
    """Start a window (`start()` awaited), run `test(window)` on the qasync loop, close the window."""

    async def main():
        window = window_module.MainWindow(load_profile())
        try:
            await window.start()
            await test(window)
        finally:
            window.close()
            window.deleteLater()

    qasync.run(main())
    # Delete the window now, so closed windows don't pile up over the tests (with their shortcuts).
    QApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)


async def _search(window, text, regex=True):
    window.regex_box.setChecked(regex)
    window.search_edit.setText(text)
    await window._search()


def test_startup_fills_the_list_and_the_search_filters_it(monkeypatch, qt_app):
    _fake_must(monkeypatch)

    async def test(window):
        assert window.list_model.labels == ["TEMP_A [Temp A]", "TEMP_B [Temp B]", "VOLT_C [no description]"]
        assert "online · 3 parameters · MIB: 1 (local)" in window.status_label.text()
        await _search(window, "^temp")
        assert window.list_model.labels == ["TEMP_A [Temp A]", "TEMP_B [Temp B]"]
        assert window.match_label.text() == "2 of 3"
        await _search(window, "temp_[")
        assert window.match_label.text().startswith("Invalid regex")
        assert len(window.list_model.labels) == 2  # the previous result stays

    _run(qt_app, test)


def test_offline_startup_has_no_catalog(monkeypatch, qt_app):
    _, catalog_calls = _fake_must(monkeypatch, authenticated=False)

    async def test(window):
        assert window.offline and catalog_calls == []
        assert window.list_model.labels == []
        assert "· offline ·" in window.status_label.text()
        assert "offline" in window.statusBar().currentMessage()

    _run(qt_app, test)


def test_plot_selected_fetches_the_new_ones_and_sums_up(monkeypatch, qt_app):
    requests, _ = _fake_must(monkeypatch)

    async def test(window):
        window.time_range = DAY
        await _search(window, "^temp")
        window.list_view.selectAll()
        summary = await window.plot_parameters(window.selected_names())
        assert summary.message == "Plotted 2 of 2 parameter(s)." and summary.severity == "information"
        assert window.plot_model.names() == ["TEMP_A", "TEMP_B"]
        assert all(series.fetched_range == DAY for series in window.plot_model.series)
        assert [line.get_label() for line in window.plot_canvas.axes.get_lines()] == ["TEMP_A – ICU_TERM_1", "TEMP_B"]
        assert window.statusBar().currentMessage() == summary.message

        requests.clear()
        assert await window.plot_parameters(["TEMP_A", "VOLT_C"]) is not None
        assert [name for name, *_ in requests] == ["VOLT_C"]  # TEMP_A is plotted already

    _run(qt_app, test)


def test_a_range_the_data_covers_is_not_fetched_again_a_wider_one_is(monkeypatch, qt_app):
    requests, _ = _fake_must(monkeypatch)

    async def test(window):
        window.time_range = DAY
        await window.plot_parameters(["TEMP_A"])
        requests.clear()

        window.set_time_range(TimeRange(dt.datetime(2025, 10, 1, 6), dt.datetime(2025, 10, 1, 12)))
        assert "reload" not in window._tasks
        assert window.plot_canvas.shown_range() == window.time_range

        wider = TimeRange(dt.datetime(2025, 9, 30), dt.datetime(2025, 10, 1, 12))
        window.set_time_range(wider)
        await window._tasks["reload"]
        assert requests == [("TEMP_A", "2025-09-30 00:00:00", "2025-10-01 12:00:00")]
        assert window.plot_model.series[0].fetched_range == wider
        assert window.statusBar().currentMessage().startswith("Reloaded 1 of 1 parameter(s)")

    _run(qt_app, test)


def test_panning_the_plot_sets_the_time_range_and_fetches(monkeypatch, qt_app):
    requests, _ = _fake_must(monkeypatch)

    async def test(window):
        window.time_range = DAY
        await window.plot_parameters(["TEMP_A"])
        requests.clear()
        axes = window.plot_canvas.axes
        low, high = axes.get_xlim()
        axes.set_xlim(low - (high - low) / 2, high - (high - low) / 2)  # what the toolbar's pan does
        await asyncio.sleep(0.6)  # the debounce
        expected = TimeRange(dt.datetime(2025, 9, 30, 12), dt.datetime(2025, 10, 1, 12))
        assert window.time_range == expected
        assert window.start_edit.text() == "2025-09-30 12:00:00"
        await window._tasks["reload"]
        assert requests == [("TEMP_A", "2025-09-30 12:00:00", "2025-10-01 12:00:00")]
        assert window.recent_time_ranges[0] == expected

        # A second pan replaces that recent range instead of adding one; a typed range is added.
        before = list(window.recent_time_ranges)
        low, high = axes.get_xlim()
        axes.set_xlim(low + (high - low) / 4, high + (high - low) / 4)
        await asyncio.sleep(0.6)
        assert window.recent_time_ranges == [window.time_range, *before[1:]]
        window.set_time_range(DAY)
        assert window.recent_time_ranges[:2] == [DAY, TimeRange(*_shifted(expected, 0.25))]

    _run(qt_app, test)


def _shifted(time_range, fraction):
    shift = (time_range.end - time_range.start) * fraction
    return time_range.start + shift, time_range.end + shift


def test_typed_time_range_with_relative_expressions(monkeypatch, qt_app):
    _fake_must(monkeypatch)

    async def test(window):
        window.time_range = DAY
        window.start_edit.setText("end-6h")
        window.end_edit.setText("2025-10-02")
        window.apply_time_range_fields()
        assert window.time_range == TimeRange(dt.datetime(2025, 10, 1, 18), dt.datetime(2025, 10, 2))

        window.start_edit.setText("2025-10-03")
        window.apply_time_range_fields()
        assert window.time_range.start == dt.datetime(2025, 10, 1, 18)  # refused: start after end
        assert window.statusBar().currentMessage() == "The start must be before the end."

    _run(qt_app, test)


def test_stop_ends_a_fetch_and_hides_the_stop_button(monkeypatch, qt_app):
    _fake_must(monkeypatch, catalog={**CATALOG, HANG: {"description": ""}})

    async def test(window):
        window.time_range = DAY
        task = asyncio.ensure_future(window.plot_parameters([HANG]))
        await asyncio.sleep(0.05)
        assert window.fetcher.busy and not window.stop_button.isHidden()
        assert window.progress_label.text().startswith(f"Loading {HANG}")
        window.stop_button.click()
        summary = await asyncio.wait_for(task, 2)
        assert summary.message.startswith("Stopped: Plotted 0 of 1")
        assert window.stop_button.isHidden() and window.progress_label.text() == ""
        assert window.plot_model.series == []

    _run(qt_app, test)


def test_the_gui_does_not_load_textual():
    code = (
        "import sys, must_tui.gui.window; "
        "loaded = sorted(name for name in sys.modules "
        "if name.split('.')[0] in ('textual', 'textual_plotext', 'PyQt5')); "
        "assert not loaded, loaded"
    )
    env = {"CGSE_DOTENV_DISABLED": "1", "PATH": "", "QT_QPA_PLATFORM": "offscreen"}
    result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env=env)
    assert result.returncode == 0, result.stderr[-2000:]


def test_without_the_gui_extra_main_says_how_to_install_it(monkeypatch):
    import must_tui.gui.__main__ as gui_main

    def missing():
        raise ImportError("No module named 'PySide6'")

    monkeypatch.setattr(gui_main, "import_qt", missing)
    with pytest.raises(SystemExit) as exit_info:
        gui_main.main([])
    assert "pip install 'must-tui[gui]'" in str(exit_info.value.code)


def test_escape_stops_and_ctrl_q_closes_the_window(monkeypatch, qt_app):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest

    _fake_must(monkeypatch)

    async def test(window):
        window.show()
        # Qt delivers window shortcuts to the active window only. Ask the QWindow: QWidget.isActiveWindow() said
        # True offscreen while it wasn't (after an earlier test's window).
        window.windowHandle().requestActivate()
        for _ in range(50):
            if window.windowHandle().isActive():
                break
            await asyncio.sleep(0.02)
        assert window.windowHandle().isActive()
        stops = []
        monkeypatch.setattr(window.fetcher, "stop_all", lambda: stops.append(True))
        window.search_edit.setFocus()
        QTest.keyClick(window.search_edit, Qt.Key.Key_Escape)
        assert stops == [True]
        QTest.keyClick(window.search_edit, Qt.Key.Key_Q, Qt.KeyboardModifier.ControlModifier)
        assert not window.isVisible()

    _run(qt_app, test)


def test_plotting_many_asks_first_while_other_tasks_run(monkeypatch, qt_app):
    from PySide6.QtCore import QTimer
    from PySide6.QtWidgets import QMessageBox

    requests, _ = _fake_must(monkeypatch)
    monkeypatch.setattr(window_module, "PLOT_MATCHES_CONFIRM", 1)
    answers = []

    def answer(button):
        def click():
            box = QApplication.activeModalWidget()
            answers.append(box.text() if box is not None else None)
            box.button(button).click()
        QTimer.singleShot(100, click)

    async def ticker():  # another task, as a search or reload would be
        while True:
            await asyncio.sleep(0.01)

    async def test(window):
        window.time_range = DAY
        other = asyncio.ensure_future(ticker())
        try:
            answer(QMessageBox.StandardButton.No)
            assert await window.plot_parameters(["TEMP_A", "TEMP_B"]) is None
            assert requests == [] and window.plot_model.series == []
            answer(QMessageBox.StandardButton.Yes)
            summary = await window.plot_parameters(["TEMP_A", "TEMP_B"])
            assert summary.message == "Plotted 2 of 2 parameter(s)."
        finally:
            other.cancel()
        assert answers == ["Fetch and plot 2 parameters for the current time range?"] * 2

    _run(qt_app, test)


def test_closing_the_window_ends_must_gui(tmp_path):
    """The real entry point, offline (no credentials, so no request is made): closing the window ends the process,
    without asyncio complaining about pending tasks."""

    code = (
        "from PySide6.QtCore import QTimer\n"
        "from PySide6.QtWidgets import QApplication\n"
        "from must_tui.gui.__main__ import import_qt, main\n"
        "import_qt()\n"
        "app = QApplication([])\n"
        "close = lambda: [w.close() for w in app.topLevelWidgets() if type(w).__name__ == 'MainWindow']\n"
        "QTimer.singleShot(1500, close)\n"
        "main([])\n"
    )
    env = {
        "CGSE_DOTENV_DISABLED": "1", "PATH": os.environ.get("PATH", ""), "HOME": str(tmp_path),
        "QT_QPA_PLATFORM": "offscreen", "XDG_CACHE_HOME": str(tmp_path / "cache"),
        "XDG_CONFIG_HOME": str(tmp_path / "config"),
    }
    result = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env=env, timeout=60)
    assert result.returncode == 0, result.stderr[-2000:]
    for complaint in ("Task was destroyed but it is pending", "was never awaited", "Traceback"):
        assert complaint not in result.stderr, result.stderr[-2000:]


def test_plugin_groups_fill_the_selector_and_filter_the_list(monkeypatch, qt_app):
    _fake_must(monkeypatch)

    class FakePlugin:
        name = "fake"

        def has_hook(self, hook):
            return hook == "parameter_groups"

    monkeypatch.setenv("MUST_TUI_PLUGIN", "fake")
    monkeypatch.setattr(window_module, "activate_plugin", lambda _profile: (FakePlugin(), None))
    monkeypatch.setattr(window_module, "parameter_groups_from_plugin",
                        lambda _plugin, _catalog, _mib: {"Temps": frozenset({"TEMP_A", "TEMP_B"})})

    async def test(window):
        select = window.group_select
        assert not select.isHidden()
        assert [select.itemText(index) for index in range(select.count())] == ["All parameters (3)", "Temps (2)"]
        assert "plugin: fake" in window.status_label.text()
        select.setCurrentIndex(1)
        await window._tasks["search"]
        assert window.list_model.labels == ["TEMP_A [Temp A]", "TEMP_B [Temp B]"]
        select.setCurrentIndex(0)
        await window._tasks["search"]
        assert len(window.list_model.labels) == 3

    _run(qt_app, test)


def test_metadata_is_requested_once_the_selection_stays_and_is_the_missions(monkeypatch, qt_app):
    _fake_must(monkeypatch)
    calls = _fake_metadata(monkeypatch, {"TEMP_A": [{**METADATA_A, "provider": "OTHER", "unit": "V"}, METADATA_A]})

    async def test(window):
        for name in ("VOLT_C", "TEMP_B", "TEMP_A"):  # moving through the list: no request per row
            _select(window, name)
            await asyncio.sleep(0.05)
        assert "Loading…" in window.info_view.toPlainText()
        await _metadata_loaded(window)
        assert calls == ["TEMP_A"]
        assert window.metadata["unit"] == "none"  # the PLATO record, not the other provider's
        text = window.info_view.toPlainText()
        assert "ICU_TERM_1" in text and "2025-10-01 12:00:00" in text and "DOUBLE" in text
        assert "plotted samples" not in text

        window.time_range = DAY
        await window.plot_parameters(["TEMP_A"])
        assert "plotted samples 10" in window.info_view.toPlainText()
        window.clear_plot()
        assert "plotted samples" not in window.info_view.toPlainText()

    _run(qt_app, test)


def test_the_ranges_menu_offers_the_selected_parameters_data_range(monkeypatch, qt_app):
    _fake_must(monkeypatch)
    _fake_metadata(monkeypatch, {"TEMP_A": [METADATA_A]})

    async def test(window):
        window._fill_range_menu()
        assert not any(action.text().startswith("All data") for action in window.range_menu.actions())
        _select(window, "TEMP_A")
        await _metadata_loaded(window)
        window._fill_range_menu()
        actions = {action.text(): action for action in window.range_menu.actions()}
        assert "Data of TEMP_A" in actions
        actions["All data: 2025-01-01 00:00:00 – 2025-10-01 12:00:00"].trigger()
        assert window.time_range == TimeRange(dt.datetime(2025, 1, 1), dt.datetime(2025, 10, 1, 12))
        actions["Last 6 hours of data"].trigger()
        assert window.time_range == TimeRange(dt.datetime(2025, 10, 1, 6), dt.datetime(2025, 10, 1, 12))

    _run(qt_app, test)


def test_no_metadata_request_offline_for_a_derived_parameter_or_after_a_failure(monkeypatch, qt_app):
    from must_tui.series import DerivedParameter

    _fake_must(monkeypatch, authenticated=False)
    calls = _fake_metadata(monkeypatch, {})

    async def offline(window):
        window.show_parameter_info("TEMP_A")
        await _metadata_loaded(window)
        assert calls == [] and "Offline" in window.info_view.toPlainText()

    _run(qt_app, offline)

    _fake_must(monkeypatch)
    calls = _fake_metadata(monkeypatch, {}, error=RuntimeError("boom"))

    async def derived_and_failure(window):
        window.catalog.derived = {"SUM": DerivedParameter("SUM", "A plus B", ("TEMP_A", "TEMP_B"), sum, unit="degC")}
        window.show_parameter_info("SUM")
        await _metadata_loaded(window)
        assert calls == [] and window.metadata["data-type"] == "derived"
        assert window.data_range() is None

        window.show_parameter_info("TEMP_B")
        await _metadata_loaded(window)
        assert calls == ["TEMP_B"] and window.metadata is None
        assert "failed (see the log)" in window.info_view.toPlainText()

    _run(qt_app, derived_and_failure)
