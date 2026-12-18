import time

import pytest


@pytest.fixture(autouse=True)
def _isolated_cache_dir(tmp_path, monkeypatch):
    """Point the cache directory to a per-test temporary one.

    The app reads and writes files there (the parameter cache, the recently used time ranges), and a test must
    neither depend on nor change the developer's real `~/.cache/must-tui/`.
    """

    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path / "cache"))
    monkeypatch.setenv("XDG_DATA_HOME", str(tmp_path / "data"))  # the user's parameter groups (`user_groups`)


@pytest.fixture(autouse=True)
def _isolated_config(tmp_path, monkeypatch):
    """Point the config directory to a per-test temporary one, and clear the env vars that select a mission.

    `MUSTApp()` and `login()` read the mission profile from the config file; a test must not depend on the
    developer's real `~/.config/must-tui/config.json` or their `MUST_TUI_*` / `MUST_LINK_*` environment.
    """

    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    for name in (
        "MUST_TUI_MISSION",
        "MUST_TUI_DATA_PROVIDER",
        "MUST_TUI_MIB_SOURCE",
        "MUST_TUI_PLUGIN",
        "MUST_LINK_BASE_URL",
        "MUST_LINK_USERNAME",
        "MUST_LINK_PASSWORD",
    ):
        monkeypatch.delenv(name, raising=False)


@pytest.fixture(autouse=True)
def _local_timezone_is_not_utc(monkeypatch):
    """Run every test with a local timezone that is not UTC (Brussels: +1 h in winter, +2 h in summer).

    must-tui works in UTC throughout; on a machine (or CI runner) whose local time is UTC, a stray local-time
    conversion would go unnoticed. Unix only (`time.tzset()`); elsewhere the machine's own timezone is used.
    """

    if not hasattr(time, "tzset"):
        yield
        return
    monkeypatch.setenv("TZ", "Europe/Brussels")
    time.tzset()
    yield
    monkeypatch.undo()
    time.tzset()


@pytest.fixture(autouse=True)
def _fresh_plugin_state(monkeypatch):
    """Forget loaded plugins and plugin-registered MIB fetchers between tests (both are module-level state)."""

    import must_tui.mib_source as mib_source
    import must_tui.plugins as plugins

    monkeypatch.setattr(plugins, "_ACTIVE", {})
    monkeypatch.setattr(mib_source, "_FETCHERS", dict(mib_source._FETCHERS))


@pytest.fixture(autouse=True)
def _no_leftover_log_file_handler():
    """`__main__.main()` adds a log file handler to the (global) root logger: remove it after the test, else later
    tests log to a file in a deleted temporary directory."""

    import logging

    from must_tui.log_file import HANDLER_NAME

    yield
    root = logging.getLogger()
    for handler in root.handlers[:]:
        if handler.get_name() == HANDLER_NAME:
            root.removeHandler(handler)
            handler.close()


LOCAL_HOSTS = {"127.0.0.1", "localhost", "::1"}
"""Hosts the tests may send HTTP requests to: their own local test servers (e.g. `tests/test_mib_source.py`)."""


@pytest.fixture(autouse=True)
def _no_requests_to_real_hosts(monkeypatch):
    """Fail at once on an HTTP request to anything but a local test server.

    A test that misses a monkeypatch (e.g. `get_parameter_data` patched in a module that no longer calls it, after
    code moved) would otherwise send a real request -- to MUST, or to the fake `http://x` base URL, where it hangs.
    """

    import aiohttp

    real_request = aiohttp.ClientSession._request

    async def guarded_request(self, method, str_or_url, *args, **kwargs):
        url = self._build_url(str_or_url)
        if url.host not in LOCAL_HOSTS:
            raise RuntimeError(f"A test sent a real HTTP request: {method} {url} (monkeypatch the MUST call)")
        return await real_request(self, method, str_or_url, *args, **kwargs)

    monkeypatch.setattr(aiohttp.ClientSession, "_request", guarded_request)
