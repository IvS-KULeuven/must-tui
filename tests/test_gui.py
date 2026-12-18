"""The Qt window (`must-gui`), offscreen, with MUST faked. Skipped without the `gui` extra (PySide6, qasync)."""

import asyncio
import datetime as dt
from pathlib import Path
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


def _status_text(window) -> str:
    """The status bar's text without its markup (the MIB part is a link)."""

    import html
    import re

    return html.unescape(re.sub(r"<[^>]+>", "", window.status_label.text()))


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


async def _activate(window):
    """Show `window` and wait until it is the active one: Qt delivers window shortcuts to the active window only.
    Ask the QWindow: QWidget.isActiveWindow() said True offscreen while it wasn't (after an earlier test's window)."""

    window.show()
    window.raise_()
    window.activateWindow()
    window.windowHandle().requestActivate()
    for _ in range(100):
        if window.windowHandle().isActive():
            return
        await asyncio.sleep(0.02)
    raise AssertionError("the window didn't become active")


async def _search(window, text, regex=True):
    window.regex_box.setChecked(regex)
    window.search_edit.setText(text)
    # setText() also started the debounced search: stop it, or (on a slow machine) it starts a second search while
    # this one runs, which then counts as outdated and leaves the list as it was.
    window._search_timer.stop()
    await window._search()


def test_startup_fills_the_list_and_the_search_filters_it(monkeypatch, qt_app):
    _fake_must(monkeypatch)

    async def test(window):
        assert window.list_model.labels == ["TEMP_A [Temp A]", "TEMP_B [Temp B]", "VOLT_C [no description]"]
        assert "online · 3 parameters · MIB: 1 (local)" in _status_text(window)
        await _search(window, "^temp")
        assert window.list_model.labels == ["TEMP_A [Temp A]", "TEMP_B [Temp B]"]
        assert window.match_label.text() == "2 of 3"
        assert window.search_edit.placeholderText() == "Search parameters: regular expression…"
        await _search(window, "temp_[")
        assert window.match_label.text().startswith("Invalid regex")
        assert "color" in window.match_label.styleSheet()  # shown in red
        assert len(window.list_model.labels) == 2  # the previous result stays

        await _search(window, "temp a", regex=False)
        assert window.list_model.labels[0] == "TEMP_A [Temp A]"  # the best match first
        assert window.match_label.text() == f"best {len(window.list_model.labels)} of 3 (fuzzy)"
        assert window.match_label.styleSheet() == ""
        assert window.search_edit.placeholderText() == "Search parameters: fuzzy, best 100 first…"

        window.regex_box.setChecked(True)  # what clicking the box does: searches again, as a regex
        window._search_timer.stop()
        await window._search()
        assert window.list_model.labels == ["TEMP_A [Temp A]"]  # the regex matches the description "Temp A"
        assert window.match_label.text() == "1 of 3"

    _run(qt_app, test)


def test_offline_startup_has_no_catalog(monkeypatch, qt_app):
    _, catalog_calls = _fake_must(monkeypatch, authenticated=False)

    async def test(window):
        assert window.offline and catalog_calls == []
        assert window.list_model.labels == []
        assert "· offline ·" in _status_text(window)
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
        await _activate(window)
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
        # Close the window once it shows (startup takes a few seconds with a new Matplotlib font cache).
        "def close():\n"
        "    windows = [w for w in app.topLevelWidgets() if type(w).__name__ == 'MainWindow' and w.isVisible()]\n"
        "    if windows:\n"
        "        QTimer.singleShot(500, lambda: [w.close() for w in windows])\n"
        "    else:\n"
        "        QTimer.singleShot(100, close)\n"
        "QTimer.singleShot(100, close)\n"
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

        def call(self, _hook, *_args, default=None):
            return default

    monkeypatch.setenv("MUST_TUI_PLUGIN", "fake")
    monkeypatch.setattr(window_module, "activate_plugin", lambda _profile: (FakePlugin(), None))
    monkeypatch.setattr(window_module, "parameter_groups_from_plugin",
                        lambda _plugin, _catalog, _mib: {"Temps": frozenset({"TEMP_A", "TEMP_B"})})

    async def test(window):
        select = window.group_select
        assert not select.isHidden()
        assert [select.itemText(index) for index in range(select.count())] == ["All parameters (3)", "Temps (2)"]
        assert "plugin: fake" in _status_text(window)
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


def _plugin_with_commands(monkeypatch, commands):
    """Activate a real `LoadedPlugin` (name "cmds") whose `commands()` hook returns `commands`."""

    from must_tui.plugins import LoadedPlugin

    class Plugin:
        name = "cmds"

        def commands(self):
            return commands

    loaded = LoadedPlugin("cmds", "test:create", None, Plugin())
    monkeypatch.setenv("MUST_TUI_PLUGIN", "cmds")
    monkeypatch.setattr(window_module, "activate_plugin", lambda _profile: (loaded, None))
    return loaded


def test_plugin_commands_are_in_the_menu_with_their_keys(monkeypatch, qt_app):
    _fake_must(monkeypatch)
    _plugin_with_commands(monkeypatch, [
        {"id": "hello", "title": "Say hello", "run": lambda ctx: None, "help": "Greets", "key": "ctrl+g"},
        {"id": "quit", "title": "Takes Ctrl+Q", "run": lambda ctx: None, "key": "ctrl+q"},
        {"id": "nokey", "title": "No key", "run": lambda ctx: None},
    ])

    async def test(window):
        assert window.plugin_button.text() == "Plugin: cmds"
        actions = {action.text(): action for action in window.plugin_menu.actions() if not action.isSeparator()}
        assert list(actions) == ["Use plugin", "Say hello", "Takes Ctrl+Q", "No key"]
        assert actions["Say hello"].shortcut().toString() == "Ctrl+G"
        assert actions["Say hello"].toolTip() == "Greets"
        assert actions["Takes Ctrl+Q"].shortcut().isEmpty()  # must-gui's own key
        assert "gets no key 'ctrl+q' (it is already in use); it is in the plugin button's menu." in (
            window.statusBar().currentMessage()
        )

    _run(qt_app, test)


def test_a_command_on_a_worker_thread_drives_the_window(monkeypatch, qt_app):
    import threading

    _fake_must(monkeypatch)
    seen = {}

    def run(ctx):
        seen["thread"] = threading.current_thread() is not threading.main_thread()
        seen["before"] = (ctx.selected_parameter, ctx.plotted_parameters, ctx.group, ctx.groups)
        brussels_summer = dt.timezone(dt.timedelta(hours=2))
        ctx.set_time_range(dt.datetime(2025, 10, 1, tzinfo=brussels_summer), dt.datetime(2025, 10, 2))
        ctx.select_parameter("TEMP_B")
        try:
            ctx.select_group("nope")
        except ValueError as exc:
            seen["error"] = str(exc)
        ctx.notify("done")

    _plugin_with_commands(monkeypatch, [{"id": "drive", "title": "Drive", "run": run}])

    async def test(window):
        await window.start_plugin_command("drive")
        assert seen["thread"]
        assert seen["before"] == (None, [], None, {})
        assert seen["error"] == "There is no parameter group 'nope'."
        assert window.time_range == TimeRange(dt.datetime(2025, 9, 30, 22), dt.datetime(2025, 10, 2))  # UTC
        assert window.info_name == "TEMP_B"
        await window._tasks["plot"]
        assert window.plot_model.names() == ["TEMP_B"]
        assert window.statusBar().currentMessage() == "cmds: done"

    _run(qt_app, test)


def test_async_and_failing_commands_and_markdown(monkeypatch, qt_app):
    _fake_must(monkeypatch)

    async def show(ctx):
        ctx.show_markdown("Report", "# Title\n\nSome **text**.")

    def fail(_ctx):
        raise RuntimeError("boom")

    loaded = _plugin_with_commands(monkeypatch, [
        {"id": "show", "title": "Show", "run": show},
        {"id": "fail", "title": "Fail", "run": fail},
    ])

    async def test(window):
        await window.start_plugin_command("show")
        (dialog,) = window._markdown_dialogs
        assert dialog.windowTitle() == "Report" and dialog.isVisible()
        assert "Some text." in dialog.findChild(window_module.QTextBrowser).toPlainText()
        dialog.close()
        assert window._markdown_dialogs == []

        await window.start_plugin_command("fail")
        assert window.statusBar().currentMessage() == "Plugin cmds: 'Fail' failed: boom"
        assert "fail" in window.plugin_commands and loaded.disabled_hooks == set()  # the command stays

    _run(qt_app, test)


def _menu_texts(menu):
    return [action.text() for action in menu.actions() if not action.isSeparator()]


def test_without_a_plugin_the_menu_offers_the_installed_ones(monkeypatch, qt_app):
    from must_tui.plugins import PluginInfo

    _fake_must(monkeypatch)
    monkeypatch.setattr(window_module, "installed_plugins", lambda: [
        PluginInfo("generic", "must_tui.generic_plugin:create_plugin", None),
        PluginInfo("plato", "must_tui_plato.plugin:create_plugin", None),
    ])

    async def test(window):
        assert window.plugin is None
        assert window.menuBar().actions() == []  # the plugin is a button above the search field, not a menu bar
        assert window.plugin_button.text() == "No plugin" and window.plugin_button.menu() is window.plugin_menu
        assert _menu_texts(window.plugin_menu) == ["Use plugin"]
        window._fill_use_plugin_menu()
        use = window.use_plugin_menu.actions()
        assert [action.text() for action in use] == ["No plugin", "generic", "plato"]
        assert [action.isChecked() for action in use] == [True, False, False]

    _run(qt_app, test)


def test_switching_plugins_brings_commands_groups_and_derived_and_takes_them_away(monkeypatch, qt_app):
    from must_tui.plugins import LoadedPlugin

    _fake_must(monkeypatch)

    class Plugin:
        name = "cmds"

        def commands(self):
            return [{"id": "hello", "title": "Say hello", "run": lambda ctx: None}]

        def parameter_groups(self, catalog, mib):
            return {"Temps": ["TEMP_A", "TEMP_B"]}

        def derived_parameters(self, catalog, mib):
            return [{"name": "SUM", "description": "A plus B", "inputs": ["TEMP_A", "TEMP_B"],
                     "compute": lambda data: (data["TEMP_A"][0], [a + b for a, b in zip(data["TEMP_A"][1],
                                                                                         data["TEMP_B"][1])])}]

    loaded = LoadedPlugin("cmds", "test:create", None, Plugin())
    activated = []

    def fake_activate(profile):
        activated.append(profile.plugin)
        if profile.plugin == "broken":
            return None, "Plugin 'broken' can't be loaded: boom"
        return loaded, None

    monkeypatch.setattr(window_module, "activate_plugin", fake_activate)

    async def test(window):
        assert await window.switch_plugin("cmds")
        assert window.profile.plugin == "cmds" and window.plugin is loaded
        assert window.statusBar().currentMessage() == "Plugin cmds is active until must-gui stops."
        assert _menu_texts(window.plugin_menu) == ["Use plugin", "Say hello"]
        assert "plugin: cmds" in _status_text(window)
        assert not window.group_select.isHidden()
        window.show()
        QApplication.processEvents()
        button, select, search = window.plugin_button, window.group_select, window.search_edit
        assert select.geometry().center().y() == button.geometry().center().y()  # the groups next to the plugin
        assert search.geometry().top() > button.geometry().bottom()  # the search on the line below
        assert "SUM [derived: A plus B]" in window.list_model.labels

        window.time_range = DAY
        await window.plot_parameters(["TEMP_A", "SUM"])
        assert window.plot_model.names() == ["TEMP_A", "SUM"]
        window.show_parameter_info("SUM")

        assert not await window.switch_plugin("broken")  # the current plugin stays
        assert window.plugin is loaded and window.profile.plugin == "cmds"
        assert "can't be loaded" in window.statusBar().currentMessage()

        assert await window.switch_plugin(None)
        assert window.plugin is None and window.profile.plugin is None
        assert window.plot_model.names() == ["TEMP_A"]  # the derived series is gone, MUST's stays
        assert _menu_texts(window.plugin_menu) == ["Use plugin"] and window.plugin_button.text() == "No plugin"
        assert window.group_select.isHidden() and window.catalog.group is None
        assert all("derived" not in label for label in window.list_model.labels)
        assert window.info_name is None
        assert activated == ["cmds", "broken"]

    _run(qt_app, test)


def test_a_commands_key_works_without_opening_the_menu(monkeypatch, qt_app):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest

    _fake_must(monkeypatch)
    ran = []
    _plugin_with_commands(monkeypatch, [{"id": "hello", "title": "Say hello", "run": ran.append, "key": "ctrl+g"}])

    async def test(window):
        # A few tries: in the full suite the key was once not delivered (not reproduced since; most likely offscreen
        # window activation). A shortcut that doesn't work at all still fails all three.
        states = []
        for _ in range(3):
            await _activate(window)
            window.list_view.setFocus()
            QTest.keyClick(window.list_view, Qt.Key.Key_G, Qt.KeyboardModifier.ControlModifier)
            if "plugin-command" in window._tasks:
                break
            states.append((window.windowHandle().isActive(), type(QApplication.focusWidget()).__name__))
        assert "plugin-command" in window._tasks, f"Ctrl+G did nothing; (active, focus) per try: {states}"
        await asyncio.wait([window._tasks["plugin-command"]])
        assert len(ran) == 1

    _run(qt_app, test)


def test_the_group_dropdown_scrolls_instead_of_filling_the_screen(monkeypatch, qt_app):
    """PLATO has 49 groups: in the Fusion style the dropdown showed them all, as tall as the screen, without a
    scrollbar, so the last ones (the user's own) couldn't be reached."""

    _fake_must(monkeypatch)

    async def test(window):
        window.catalog.set_groups({f"Group {index}": frozenset({"TEMP_A"}) for index in range(49)})
        window._update_group_select()
        window.show()
        select = window.group_select
        select.showPopup()
        QApplication.processEvents()
        view = select.view()
        rows_shown = view.viewport().height() / view.sizeHintForRow(0)
        select.hidePopup()
        assert select.count() == 50
        assert rows_shown <= window_module.GROUP_SELECT_MAX_ROWS + 0.5
        assert view.verticalScrollBar().maximum() > 0  # the rest is reached by scrolling

    _run(qt_app, test)


def test_the_content_keeps_a_margin_from_the_window_edges(monkeypatch, qt_app):
    _fake_must(monkeypatch)

    async def test(window):
        window.show()
        QApplication.processEvents()
        margin = window_module.WINDOW_MARGIN
        button = window.plugin_button.mapTo(window, window.plugin_button.rect().topLeft())
        assert button.x() >= margin and button.y() >= margin
        for widget in window.findChildren(window_module.QPushButton):  # Apply, Clear plot, …: none at the edge
            if widget.isVisible():
                right = widget.mapTo(window, widget.rect().topRight()).x()
                assert right <= window.width() - margin, widget.text()

    _run(qt_app, test)


def test_the_plot_toolbar_is_as_high_as_the_other_buttons(monkeypatch, qt_app):
    """Matplotlib's toolbar icons are 24 px (a 39 px toolbar): far bigger than the rest of the window."""

    _fake_must(monkeypatch)

    async def test(window):
        window.show()
        QApplication.processEvents()
        toolbar = window.plot_canvas.toolbar
        text_height = window.fontMetrics().height()
        assert toolbar.iconSize().height() == text_height
        apply_button = next(b for b in window.findChildren(window_module.QPushButton) if b.text() == "Apply")
        assert toolbar.height() <= apply_button.height() + 2

    _run(qt_app, test)


def test_the_plot_text_is_as_large_as_the_window_text(monkeypatch, qt_app):
    """Matplotlib's own 10 pt at 100 dpi gave 14 px tick labels (a 17 px title) next to the window's 12 px text."""

    from PySide6.QtGui import QFontInfo

    _fake_must(monkeypatch)

    async def test(window):
        window.time_range = DAY
        await window.plot_parameters(["TEMP_A"])
        canvas = window.plot_canvas
        axes = canvas.axes
        window_pixels = QFontInfo(canvas.font()).pixelSize()
        dpi = getattr(canvas.figure, "_original_dpi", None) or canvas.figure.dpi

        def pixels(text):
            return text.get_fontsize() * dpi / 72

        canvas.canvas.draw()
        for text in [*axes.get_xticklabels(), *axes.get_yticklabels(), axes.xaxis.label,
                     axes.xaxis.get_offset_text(), *axes.get_legend().get_texts()]:
            assert abs(pixels(text) - window_pixels) < 0.5, text.get_text()
        from must_tui.gui.plot_canvas import TITLE_SCALE

        assert abs(pixels(axes.title) - window_pixels * TITLE_SCALE) < 0.5

    _run(qt_app, test)


def test_f1_and_the_help_button_show_the_help_with_the_keys_and_plugin_commands(monkeypatch, qt_app):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest

    _fake_must(monkeypatch)
    _plugin_with_commands(monkeypatch, [
        {"id": "hello", "title": "Say hello", "run": lambda ctx: None, "help": "Greets", "key": "ctrl+g"},
        {"id": "f1", "title": "Wants F1", "run": lambda ctx: None, "key": "f1"},
    ])

    async def test(window):
        await _activate(window)
        window.list_view.setFocus()
        QTest.keyClick(window.list_view, Qt.Key.Key_F1)
        dialog = window._help_dialog
        assert dialog is not None and dialog.isVisible() and dialog.windowTitle() == "MUST GUI help"
        shown = dialog.findChild(window_module.QTextBrowser).toPlainText()
        assert "Finding a parameter" in shown and "Say hello" in shown and "This help" in shown

        markdown = window_module.help_markdown(window.plugin, window.plugin_commands)
        for key, _method, description in window_module.WINDOW_KEYS:
            assert f"| {key} | {description} |" in markdown, key
        assert "| Ctrl+G | Say hello | Greets |" in markdown
        assert "| – | Wants F1 |" in markdown  # F1 is the help's: the command gets no key
        assert "<!--" not in markdown

        window.help_button.click()  # again: the same window, to the front
        assert window._help_dialog is dialog
        dialog.close()
        window.help_button.click()
        assert window._help_dialog is not dialog and window._help_dialog.isVisible()

    _run(qt_app, test)


def test_the_help_says_which_plugin_is_active():
    from must_tui.plugins import LoadedPlugin

    assert "No plugin is active." in window_module.help_markdown(None, {})
    plugin = LoadedPlugin("plato", "x:y", None, object())
    assert "Plugin plato has no commands." in window_module.help_markdown(plugin, {})


def test_marks_stay_across_searches_and_plot_together(monkeypatch, qt_app):
    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest

    requests, _ = _fake_must(monkeypatch)

    def checked(window):
        return [label for row, label in enumerate(window.list_model.labels)
                if window.list_model.data(window.list_model.index(row), Qt.ItemDataRole.CheckStateRole)
                == Qt.CheckState.Checked]

    async def test(window):
        window.time_range = DAY
        assert not window.plot_marked_button.isEnabled() and window.marked_panel.isHidden()

        # The checkbox (what clicking it does).
        await _search(window, "temp_a")
        model = window.list_model
        assert model.flags(model.index(0)) & Qt.ItemFlag.ItemIsUserCheckable
        assert model.setData(model.index(0), Qt.CheckState.Checked.value, Qt.ItemDataRole.CheckStateRole)
        assert list(window.catalog.marked) == ["TEMP_A"]
        assert window.marked_title.text() == "Marked (1)" and window.plot_marked_button.isEnabled()

        # Another search: the mark stays; Space marks the selection there.
        await _search(window, "volt")
        await _activate(window)
        window.list_view.setFocus()
        window.list_view.selectAll()
        QTest.keyClick(window.list_view, Qt.Key.Key_Space)
        assert list(window.catalog.marked) == ["TEMP_A", "VOLT_C"]
        assert window.marked_title.text() == "Marked (2)"
        await asyncio.sleep(0.01)  # the Marked list is refreshed right after
        assert window.marked_model.labels == ["TEMP_A [Temp A]", "VOLT_C [no description]"]

        await _search(window, "")
        assert checked(window) == ["TEMP_A [Temp A]", "VOLT_C [no description]"]

        # Ctrl+M plots the marked ones together (the marks stay).
        QTest.keyClick(window.list_view, Qt.Key.Key_M, Qt.KeyboardModifier.ControlModifier)
        await window._tasks["plot"]
        assert sorted(name for name, _, _ in requests) == ["TEMP_A", "VOLT_C"]
        assert window.plot_model.names() == ["TEMP_A", "VOLT_C"]
        assert len(window.catalog.marked) == 2

        # Space again on a selection that is all marked: unmarks it.
        await _search(window, "volt")
        window.list_view.selectAll()
        QTest.keyClick(window.list_view, Qt.Key.Key_Space)
        assert list(window.catalog.marked) == ["TEMP_A"]

        # The list's menu: mark all shown, clear all.
        await _search(window, "temp")
        assert window.set_marks(window._shown_names(), True) == 1  # TEMP_A was marked already
        assert list(window.catalog.marked) == ["TEMP_A", "TEMP_B"]
        window.clear_marks()
        assert window.catalog.marked == {} and checked(window) == []
        assert not window.plot_marked_button.isEnabled()

        window.list_view.selectAll()  # two rows: Space marks both (Qt's own Space toggles only the current one)
        QTest.keyClick(window.list_view, Qt.Key.Key_Space)
        assert list(window.catalog.marked) == ["TEMP_A", "TEMP_B"]
        window.clear_marks()
        window.plot_marked()  # nothing marked: says so, plots nothing
        assert "No parameters are marked" in window.statusBar().currentMessage()

    _run(qt_app, test)


def test_the_list_menu_offers_the_mark_actions(monkeypatch, qt_app):
    from PySide6.QtCore import QPoint

    _fake_must(monkeypatch)
    menus = []
    monkeypatch.setattr(window_module.QMenu, "popup", lambda self, _pos: menus.append(self))

    async def test(window):
        await _search(window, "temp")
        window.list_view.selectAll()
        window._show_list_menu(QPoint(5, 5))
        actions = {action.text(): action for action in menus[-1].actions() if action.text()}
        assert list(actions) == ["Mark selected (2)", "Unmark selected (2)", "Mark all shown (2)",
                                 "Unmark all shown (2)", "Clear all marks (0)", "Plot marked\tCtrl+M"]
        assert not actions["Clear all marks (0)"].isEnabled() and not actions["Plot marked\tCtrl+M"].isEnabled()
        actions["Mark selected (2)"].trigger()
        assert list(window.catalog.marked) == ["TEMP_A", "TEMP_B"]

    _run(qt_app, test)


def test_the_y_range_chosen_with_the_toolbar_stays_for_the_same_parameters(monkeypatch, qt_app):
    """User: switching Points only lost the Y range they zoomed to."""

    _fake_must(monkeypatch)

    async def test(window):
        window.time_range = DAY
        await window.plot_parameters(["TEMP_A"])
        canvas = window.plot_canvas
        auto = canvas.axes.get_ylim()
        canvas.axes.set_ylim(2.0, 3.0)  # what zooming or panning with the toolbar does
        assert canvas.view_ylimits == (2.0, 3.0)

        window.points_box.setChecked(True)
        assert canvas.axes.get_ylim() == (2.0, 3.0)
        window.points_box.setChecked(False)
        assert canvas.axes.get_ylim() == (2.0, 3.0)

        window.set_time_range(TimeRange(DAY.start + dt.timedelta(hours=1), DAY.end))  # covered: just redrawn
        assert canvas.axes.get_ylim() == (2.0, 3.0)
        window.set_time_range(TimeRange(DAY.start, DAY.end + dt.timedelta(hours=6)))  # a reload, same parameter
        await window._tasks["reload"]
        assert canvas.axes.get_ylim() == (2.0, 3.0)

        window.set_y_range("auto")  # the Y range dialog's Auto
        assert canvas.view_ylimits is None and canvas.axes.get_ylim() == auto

        canvas.axes.set_ylim(2.0, 3.0)
        await window.plot_parameters(["TEMP_B"])  # other parameters: automatic, TEMP_B may lie outside it
        assert canvas.view_ylimits is None and canvas.axes.get_ylim() != (2.0, 3.0)

    _run(qt_app, test)


def test_the_y_range_dialog_sets_the_range_once_and_the_toolbar_works_as_usual(monkeypatch, qt_app):
    """User: no lock; set the Y range once, like the time range; Matplotlib's buttons work as they always do."""

    from must_tui.gui.dialogs import YRangeDialog

    _fake_must(monkeypatch)

    async def test(window):
        window.time_range = DAY
        canvas = window.plot_canvas
        window.y_range_button.click()  # nothing plotted: empty fields
        dialog = window.findChild(YRangeDialog)
        assert dialog.isVisible() and dialog.low_edit.text() == "" and dialog.high_edit.text() == ""
        dialog.reject()

        await window.plot_parameters(["TEMP_A"])
        auto = canvas.axes.get_ylim()
        window.open_y_range_dialog()  # prefilled with what is shown
        dialog = window._y_range_dialog
        assert (float(dialog.low_edit.text()), float(dialog.high_edit.text())) == pytest.approx(auto, rel=1e-5)

        dialog.high_edit.setText("-10")  # refused, the dialog stays
        dialog.apply_button.click()
        assert dialog.isVisible() and "less than" in dialog.error_label.text()

        dialog.low_edit.setText("-5")
        dialog.high_edit.setText("50")
        dialog.apply_button.click()
        assert not dialog.isVisible() and canvas.axes.get_ylim() == (-5.0, 50.0)
        window.points_box.setChecked(True)  # a redraw of the same parameter keeps it, as a zoom
        assert canvas.axes.get_ylim() == (-5.0, 50.0)

        canvas.axes.set_ylim(0.0, 9.0)  # zooming changes it again, as usual
        assert canvas.view_ylimits == (0.0, 9.0)

        window.set_y_range((-5.0, 50.0))
        canvas.toolbar.back()  # the toolbar's Back: the view before
        assert canvas.axes.get_ylim() == (0.0, 9.0)

        window.set_y_range("auto")  # Auto: fitted to the data, the time axis stays
        xlim = canvas.axes.get_xlim()
        assert canvas.axes.get_ylim() == pytest.approx(auto) and canvas.axes.get_xlim() == xlim
        await window.plot_parameters(["TEMP_B"])
        assert canvas.view_ylimits is None and window.plot_model.ylimits is None  # no lock anywhere

    _run(qt_app, test)


async def _drag(canvas, start, end):
    """Drag the mouse over the plot, from and to fractions of its size (the toolbar's pan or zoom mode)."""

    from PySide6.QtCore import QPoint, Qt
    from PySide6.QtTest import QTest

    widget = canvas.canvas
    a = QPoint(int(widget.width() * start[0]), int(widget.height() * start[1]))
    b = QPoint(int(widget.width() * end[0]), int(widget.height() * end[1]))
    QTest.mousePress(widget, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, a)
    for step in range(1, 6):
        QTest.mouseMove(widget, a + (b - a) * (step / 5))
        await asyncio.sleep(0.01)
    QTest.mouseRelease(widget, Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier, b)


async def _settle(window):
    """Wait for the debounced view change and the reload it may start."""

    await asyncio.sleep(0.45)
    for name in ("reload", "plot"):
        if name in window._tasks:
            await asyncio.wait([window._tasks[name]])


def test_home_goes_back_to_the_plot_as_loaded_after_zoom_redraws_pan_and_y_range(monkeypatch, qt_app):
    """User: after playing with ranges, Home didn't go back to the plot as it was after loading the parameters
    (every redraw started the toolbar's history again)."""

    _fake_must(monkeypatch)

    def view(canvas):
        """x-limits (days) and y-limits, flat (pytest.approx doesn't take nested tuples)."""

        return (*canvas.axes.get_xlim(), *canvas.axes.get_ylim())

    async def test(window):
        window.show()
        window.resize(1200, 800)
        window.set_time_range(DAY)
        await window.plot_parameters(["TEMP_A"])
        canvas, toolbar = window.plot_canvas, window.plot_canvas.toolbar
        original = view(canvas)

        toolbar.zoom()
        await _drag(canvas, (0.3, 0.3), (0.6, 0.6))
        await _settle(window)
        toolbar.zoom()
        zoomed = view(canvas)
        assert zoomed != original
        window.points_box.setChecked(True)  # a redraw (the time axis rounded to whole seconds: the time range)
        assert view(canvas) == pytest.approx(zoomed, abs=2 / 86400)
        toolbar.pan()
        await _drag(canvas, (0.5, 0.5), (0.3, 0.4))
        await _settle(window)  # a reload for the new time range, and a redraw
        toolbar.pan()
        window.set_y_range((-100.0, 100.0))
        toolbar.back()  # Back: the view before the typed Y range
        assert view(canvas)[2:] != (-100.0, 100.0)

        toolbar.home()
        await _settle(window)
        assert view(canvas) == pytest.approx(original)
        assert window.time_range == DAY  # the time range fields follow

        await window.plot_parameters(["TEMP_B"])  # other parameters: a new plot, Home goes to it
        loaded = view(canvas)
        toolbar.zoom()
        await _drag(canvas, (0.2, 0.2), (0.4, 0.4))
        await _settle(window)
        toolbar.zoom()
        toolbar.home()
        await _settle(window)
        assert view(canvas) == pytest.approx(loaded)

    _run(qt_app, test)


def test_save_csv_saves_the_fetched_samples_or_each_parameters_full_range(monkeypatch, qt_app, tmp_path):
    import csv

    import must_tui.csv_export as csv_export
    from must_tui.gui.dialogs import SaveDataDialog

    requests, _ = _fake_must(monkeypatch)
    answers = []

    async def fake_ask(_title, _question):
        return answers.pop(0)

    async def fake_metadata(_ctx, name):
        return [{"provider": "PLATO", "first-sample": "2025-09-01 00:00:00", "last-sample": "2025-09-03 00:00:00"}]

    monkeypatch.setattr(csv_export, "get_parameter_metadata", fake_metadata)

    def rows(path):
        with open(path, newline="") as file:
            return list(csv.reader(file))

    async def test(window):
        monkeypatch.setattr(window, "ask", fake_ask)
        window.time_range = DAY
        window.open_save_dialog()  # nothing plotted
        assert window.findChild(SaveDataDialog) is None and "Nothing is plotted" in window.statusBar().currentMessage()

        await window.plot_parameters(["TEMP_A", "TEMP_B"])
        window.open_save_dialog()
        dialog = window._save_dialog
        name = "TEMP_A_TEMP_B_2025-10-01T0000_2025-10-02T0000.csv"
        assert dialog.path_edit.text() == str(Path.cwd() / name)  # a fresh start: the current folder
        assert "the 20 samples of the 2 plotted" in dialog.findChildren(window_module.QLabel)[1].text()
        assert dialog.full_range_box.isEnabled() and not dialog.full_range_box.isChecked()
        dialog.full_range_box.setChecked(True)
        assert not dialog.warning_label.isHidden()  # the warning shows while ticked
        dialog.full_range_box.setChecked(False)

        path = tmp_path / "plot.csv"
        dialog.path_edit.setText(str(path))
        dialog.save_button.click()  # the default: the fetched samples, no request
        await window._tasks["save"]
        saved = rows(path)
        assert saved[0] == ["time_utc", "parameter", "value"] and len(saved) == 21
        assert saved[1] == ["2025-10-01T00:00:00.000", "TEMP_A", "0.0"]
        assert window.statusBar().currentMessage() == f"Saved 20 samples of 2 parameter(s) to {path}."
        window.open_save_dialog()  # next time: the folder of the last file saved, in this session
        assert window._save_dialog.path_edit.text() == str(tmp_path.resolve() / name)
        window._save_dialog.reject()

        assert await window.save_csv(str(tmp_path)) is None  # a directory
        answers.append(False)  # exists: not overwritten
        assert await window.save_csv(str(path)) is None and len(rows(path)) == 21

        before = len(requests)
        answers.append(True)
        summary = await window.save_csv(str(path), full_range=True)  # each parameter's whole range, fetched again
        assert sorted(requests[before:]) == [("TEMP_A", "2025-09-01 00:00:00", "2025-09-03 00:00:00"),
                                             ("TEMP_B", "2025-09-01 00:00:00", "2025-09-03 00:00:00")]
        assert summary.severity == "information" and rows(path)[1][0] == "2025-09-01T00:00:00.000"
        assert window.plot_model.names() == ["TEMP_A", "TEMP_B"]  # the plot didn't change
        assert len(window.plot_model.series[0].timestamps) == 10

    _run(qt_app, test)


def test_offline_the_full_range_can_not_be_chosen(monkeypatch, qt_app):
    _fake_must(monkeypatch, authenticated=False)

    async def test(window):
        window.plot_model.add("TEMP_A", [dt.datetime(2025, 10, 1)], [1.0], DAY)
        window.open_save_dialog()
        assert not window._save_dialog.full_range_box.isEnabled()
        assert Path(window._save_dialog.path_edit.text()).parent == Path.cwd()  # a new window: not remembered

    _run(qt_app, test)


MANY = {f"PAR_{i}": {"description": f"Par {i}"} for i in range(8)}


def test_the_marked_list_shows_every_mark_above_the_results(monkeypatch, qt_app):
    """User: the only way to see the marked parameters was hovering over "N marked"."""

    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest

    requests, _ = _fake_must(monkeypatch, catalog=MANY)
    answers = []

    async def fake_ask(_title, _question):
        return answers.pop(0)

    async def settle():
        await asyncio.sleep(0.01)  # the Marked list is refreshed right after a mark changes

    async def test(window):
        monkeypatch.setattr(window, "ask", fake_ask)
        window.resize(1200, 800)
        window.show()  # not _activate(): keys go to the lists directly, no window shortcut is used
        assert window.marked_panel.isHidden()

        # Marks from two searches and outside the group: all in the Marked list, in marking order.
        await _search(window, "par_3")
        QApplication.processEvents()

        def list_geometry():
            return window.list_view.mapTo(window, window.list_view.rect().topLeft()), window.list_view.height()

        (top, height) = list_geometry()
        window.set_marks(["PAR_3"], True)
        await settle()
        QApplication.processEvents()
        # The first mark doesn't shift the results down (user: confusing): they get shorter at the bottom.
        assert list_geometry()[0] == top and list_geometry()[1] < height
        await _search(window, "par_1")
        window.set_marks(["PAR_1"], True)
        window.catalog.set_groups({"low": frozenset({"PAR_0", "PAR_1"})})
        window._update_group_select()
        window.select_group("low")
        await _search(window, "")
        await settle()
        assert window.marked_panel.isVisible() and window.marked_title.text() == "Marked (2)"
        assert window.marked_model.labels == ["PAR_3 [Par 3]", "PAR_1 [Par 1]"]
        assert "PAR_3 [Par 3]" not in window.list_model.labels  # not in the group, still in the Marked list
        panel = window.marked_panel.mapTo(window, window.marked_panel.rect().topLeft()).y()
        results_bottom = window.match_label.mapTo(window, window.match_label.rect().bottomLeft()).y()
        assert panel > results_bottom  # below the results and their count
        rows = window.marked_view.viewport().height() // window.marked_view.sizeHintForRow(0)
        assert rows >= 2  # high enough for its rows

        # Selecting in the Marked list shows the info; Enter plots the selected ones.
        window.marked_view.setFocus()
        window.marked_view.setCurrentIndex(window.marked_model.index(0))
        assert window.info_name == "PAR_3"
        QTest.keyClick(window.marked_view, Qt.Key.Key_Return)
        await window._tasks["plot"]
        assert window.plot_model.names() == ["PAR_3"]

        # Unticking a checkbox in the Marked list unmarks: gone there, and unticked in the results.
        model = window.marked_model
        assert model.setData(model.index(1), Qt.CheckState.Unchecked.value, Qt.ItemDataRole.CheckStateRole)
        await settle()
        assert window.marked_model.labels == ["PAR_3 [Par 3]"] and list(window.catalog.marked) == ["PAR_3"]
        row = window.list_model.labels.index("PAR_1 [Par 1]")
        assert window.list_model.data(window.list_model.index(row), Qt.ItemDataRole.CheckStateRole) \
            == Qt.CheckState.Unchecked

        # Space in the Marked list unmarks the selected ones; the last one hides it.
        window.marked_view.selectAll()
        QTest.keyClick(window.marked_view, Qt.Key.Key_Space)
        await settle()
        assert window.catalog.marked == {} and window.marked_panel.isHidden()

        # Folding leaves the header line.
        window.set_marks(["PAR_0"], True)
        await settle()
        window.fold_button.setChecked(True)
        assert window.marked_view.isHidden() and window.marked_panel.height() <= window.marked_header.height() + 4
        window.fold_button.setChecked(False)
        assert window.marked_view.isVisible()

        # Clear: at most 5 at once without asking; more asks first.
        window.ask_clear_marks()
        assert window.catalog.marked == {}
        window.select_group(None)
        await _search(window, "")
        window.set_marks(window._shown_names(), True)  # 8
        answers.append(False)
        window.clear_marks_button.click()
        await window._tasks["clear-marks"]
        assert len(window.catalog.marked) == 8
        answers.append(True)
        window.clear_marks_button.click()
        await window._tasks["clear-marks"]
        assert window.catalog.marked == {}

        # A parameter that is gone after a rebuild (e.g. a previous plugin's derived one) leaves the Marked list.
        window.set_marks(["PAR_7"], True)
        del window.catalog.parameters["PAR_7"]
        await window._apply_catalog()
        await settle()
        assert window.catalog.marked == {} and window.marked_panel.isHidden()

    _run(qt_app, test)


def test_f9_and_the_status_bars_mib_show_the_mib_info(monkeypatch, qt_app):
    """The TUI's F9: the MIB's sources, versions, which source overrides which."""

    from PySide6.QtCore import Qt
    from PySide6.QtTest import QTest

    _fake_must(monkeypatch)

    async def test(window):
        await _activate(window)
        window.list_view.setFocus()
        QTest.keyClick(window.list_view, Qt.Key.Key_F9)
        dialog = window._mib_dialog
        assert dialog is not None and dialog.isVisible() and dialog.windowTitle() == "MIB info"
        shown = dialog.findChild(window_module.QTextBrowser).toPlainText()
        assert "Mission" in shown and "PCF entries" in shown
        assert "F5 to fetch" not in shown and "must-tui does (F5)" in shown  # the TUI's key isn't the GUI's
        assert '<a href="mib">MIB: 1 (local)</a>' in window.status_label.text()

        dialog.close()
        window.status_label.linkActivated.emit("mib")  # a click on the MIB in the status bar
        assert window._mib_dialog is not dialog and window._mib_dialog.isVisible()
        again = window._mib_dialog
        QTest.keyClick(window.list_view, Qt.Key.Key_F9)  # open already: the same window, to the front
        assert window._mib_dialog is again
        again.close()

    _run(qt_app, test)


def test_your_own_groups_from_marks_and_names(monkeypatch, qt_app):
    """User: create a group not only from matched parameters, but from a list of names (MIB name or mnemonic)."""

    import json

    from must_tui.user_groups import user_groups_path

    _fake_must(monkeypatch)
    answers = []

    async def fake_ask(_title, _question):
        return answers.pop(0)

    def groups_in_selector(window):
        return [window.group_select.itemText(i) for i in range(window.group_select.count())
                if window.group_select.itemText(i)]

    async def test(window):
        monkeypatch.setattr(window, "ask", fake_ask)
        assert not window.group_select.isVisible() and window.groups_button.isEnabled()

        # Mark by name: a MIB name and a mnemonic (the MIB's description), any case; unknown ones are reported.
        summary = window.mark_by_names("volt_c, icu_term_1\nNOPE")
        assert list(window.catalog.marked) == ["VOLT_C", "TEMP_A"]
        assert summary.severity == "warning" and "Not found: NOPE." in summary.message

        # Add marked to group, through the real dialog: a new group, first in the selector with ★.
        task = asyncio.ensure_future(window.add_marked_to_group())
        await asyncio.sleep(0.05)
        dialog = window._input_dialog
        assert dialog.isVisible() and "2 marked" in dialog.labelText()
        dialog.setTextValue("My temps")
        dialog.accept()
        await task
        assert json.loads(user_groups_path(None).read_text())["groups"] == [
            {"name": "My temps", "parameters": ["VOLT_C", "TEMP_A"]}
        ]
        assert groups_in_selector(window) == ["All parameters (3)", "★ My temps (2)"]

        # Select it: the list shows its parameters; remove one; rename; the selection follows.
        window.select_group("My temps")
        await window._tasks["search"]
        assert window.list_model.labels == ["TEMP_A [Temp A]", "VOLT_C [no description]"]
        window.list_view.setCurrentIndex(window.list_model.index(1))
        window.remove_selected_from_group()
        await window._tasks["search"]
        assert window.list_model.labels == ["TEMP_A [Temp A]"]
        assert window.user_groups.groups == {"My temps": ["TEMP_A"]}

        monkeypatch.setattr(window, "ask_text", lambda *_a, **_k: asyncio.sleep(0, result="Board temps"))
        await window.rename_group()
        assert window.catalog.group == "Board temps" and "★ Board temps (1)" in groups_in_selector(window)

        # A plugin group's name is refused.
        window.catalog.set_groups({"Plugin group": frozenset({"TEMP_B"})})
        await window.add_marked_to_group("Plugin group")
        assert "Plugin group" not in window.user_groups.groups
        window._update_group_select()
        assert groups_in_selector(window)[-1] == "Plugin group (1)"  # after yours (and a separator)

        # Delete asks first; then back to all parameters.
        answers.append(False)
        await window.delete_group()
        assert "Board temps" in window.user_groups.groups
        answers.append(True)
        await window.delete_group()
        assert window.user_groups.groups == {} and window.catalog.group is None

    _run(qt_app, test)


def test_a_new_window_shows_the_groups_of_the_file(monkeypatch, qt_app):
    from must_tui.user_groups import UserGroups, user_groups_path

    _fake_must(monkeypatch)
    UserGroups(user_groups_path(None)).add("Saved", ["TEMP_B", "NOT_IN_THE_CATALOG"])

    async def test(window):
        assert window.catalog.is_user_group("Saved")
        assert [window.group_select.itemText(i) for i in range(window.group_select.count())] == [
            "All parameters (3)", "★ Saved (1)"
        ]

    _run(qt_app, test)
