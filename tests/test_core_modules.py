"""The modules other front-ends (a Qt GUI) build on import without Textual: the TUI is one front-end of several."""

import asyncio
import subprocess
import sys

import aiohttp
import pytest

UI_FREE_MODULES = [
    "catalog",
    "config_init",
    "csv_export",
    "user_groups",
    "datetimes",
    "fetching",
    "generic_plugin",
    "log_file",
    "matplotlib_bridge",
    "mib",
    "mib_source",
    "must",
    "parameter_cache",
    "parameter_metadata",
    "plot_model",
    "plotting",
    "plugin_context",
    "plugins",
    "profile",
    "search",
    "series",
    "startup_plot",
    "time_ranges",
]


@pytest.mark.parametrize("module", UI_FREE_MODULES)
def test_imports_without_a_ui_toolkit(module):
    """No Textual (the TUI's), and no Qt (the GUI's, an optional extra)."""

    code = (
        f"import sys, must_tui.{module}; "
        "loaded = sorted(name for name in sys.modules if name.split('.')[0] in "
        "('textual', 'textual_plotext', 'plotext', 'PySide6', 'qasync', 'PyQt5', 'PyQt6')); "
        "assert not loaded, loaded"
    )
    result = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, env={"CGSE_DOTENV_DISABLED": "1", "PATH": ""}
    )
    assert result.returncode == 0, result.stderr[-2000:]


def test_old_import_locations_still_work():
    """Plugins and older code import these from where they used to be."""

    from must_tui import datetimes, must_app, plotting, search, time_range_input
    from must_tui.matplotlib_bridge import legend_label, plot_title

    assert time_range_input.TimeRange is datetimes.TimeRange
    assert time_range_input.parse_datetime is datetimes.parse_datetime
    assert must_app.match_options is search.match_options
    assert must_app.downsample_min_max is plotting.downsample_min_max
    assert (plot_title, legend_label) == (plotting.plot_title, plotting.legend_label)


def test_a_real_http_request_fails_at_once_in_the_tests():
    """The conftest guard: a missed monkeypatch fails instead of hanging on a real (or fake `http://x`) host."""

    async def request():
        async with aiohttp.ClientSession() as session:
            await session.get("http://x/dataproviders")

    with pytest.raises(RuntimeError, match="real HTTP request: GET http://x/dataproviders"):
        asyncio.run(request())
