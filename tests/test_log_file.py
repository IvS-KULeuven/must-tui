"""must-tui's log file: messages that the TUI hides on the terminal, readable afterwards."""

import logging
import stat

import pytest

from must_tui import log_file


@pytest.fixture
def root_logger():
    """Remove the handler a test adds (the root logger is global)."""

    root = logging.getLogger()
    before = list(root.handlers)
    yield root
    for handler in root.handlers[:]:
        if handler not in before:
            root.removeHandler(handler)
            handler.close()


def test_the_default_location_is_in_the_cache_directory(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path))
    assert log_file.default_log_file() == tmp_path / "must-tui" / "must-tui.log"


def test_info_and_up_from_any_logger_but_never_debug(root_logger, tmp_path, monkeypatch):
    path = tmp_path / "logs" / "must-tui.log"
    monkeypatch.setattr(root_logger, "level", logging.DEBUG)  # as with LOG_LEVEL=debug
    assert log_file.setup_log_file(path) == path

    logging.getLogger("must_tui_plato.plugin").error("PLATO parameter groups: bad.yaml: not valid YAML")
    logging.getLogger("egse").warning("an egse warning")
    logging.getLogger("must_tui.must").debug("header={'Authorization': 'secret-token'}")
    for handler in root_logger.handlers:
        handler.flush()

    text = path.read_text()
    assert "ERROR    must_tui_plato.plugin: PLATO parameter groups: bad.yaml" in text
    assert "WARNING  egse: an egse warning" in text
    assert "secret-token" not in text
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_set_up_once_and_no_failure_when_the_file_cannot_be_opened(root_logger, tmp_path):
    path = tmp_path / "must-tui.log"
    log_file.setup_log_file(path)
    log_file.setup_log_file(path)
    assert sum(handler.get_name() == log_file.HANDLER_NAME for handler in root_logger.handlers) == 1

    for handler in root_logger.handlers[:]:
        if handler.get_name() == log_file.HANDLER_NAME:
            root_logger.removeHandler(handler)
            handler.close()
    blocker = tmp_path / "not-a-directory"
    blocker.write_text("")
    assert log_file.setup_log_file(blocker / "must-tui.log") is None


def test_must_tui_logs_to_the_file_in_the_cache_directory(monkeypatch, tmp_path):
    from must_tui import __main__ as cli

    class FakeApp:
        def __init__(self, **_kwargs):
            self.log = type("Log", (), {"info": staticmethod(lambda *_args: None)})()

        def run(self):
            logging.getLogger("some_plugin").warning("a plugin warning while the TUI runs")

    monkeypatch.setattr(cli, "MUSTApp", FakeApp)
    monkeypatch.setenv("MUST_LINK_BASE_URL", "http://x")  # no offer to create a config
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path))
    monkeypatch.setattr("sys.argv", ["must-tui"])
    cli.main()
    for handler in logging.getLogger().handlers:
        handler.flush()
    assert "a plugin warning while the TUI runs" in (tmp_path / "must-tui" / "must-tui.log").read_text()
