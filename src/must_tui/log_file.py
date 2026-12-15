"""must-tui's log file: `$XDG_CACHE_HOME/must-tui/must-tui.log` (default `~/.cache/must-tui/must-tui.log`).

While the TUI runs, log messages on the terminal can't be read: Textual draws the screen on stderr, where the
console log handlers write too, so a message is painted over at once. The log file keeps them (must-tui's own, the
`egse` ones and a plugin's `logging` messages), so warnings and errors can be read afterwards.

Only INFO and above go to the file, even with `LOG_LEVEL=debug` (a higher `LOG_LEVEL` leaves out more, as on the
console): some DEBUG messages contain the authorization header (`must.must_request()`), which must not end up in a
file. The file is readable by its owner only, and rotates at `MAX_BYTES` with `BACKUP_COUNT` older files.
"""

from __future__ import annotations

import logging
import logging.handlers
import os
from pathlib import Path

LOG_FILE_NAME = "must-tui.log"
MAX_BYTES = 1_000_000
BACKUP_COUNT = 3
HANDLER_NAME = "must_tui_log_file"
LOG_FORMAT = "%(asctime)s %(levelname)-8s %(name)s: %(message)s"


def default_log_file() -> Path:
    """`$XDG_CACHE_HOME/must-tui/must-tui.log`, default `~/.cache/must-tui/must-tui.log`."""

    return Path(os.getenv("XDG_CACHE_HOME") or Path.home() / ".cache") / "must-tui" / LOG_FILE_NAME


class _PrivateRotatingFileHandler(logging.handlers.RotatingFileHandler):
    """A rotating file handler whose files are readable by their owner only (also the one opened after a rollover)."""

    def _open(self):
        stream = super()._open()
        try:
            os.chmod(self.baseFilename, 0o600)
        except OSError:
            pass
        return stream


def setup_log_file(path: Path | None = None) -> Path | None:
    """Also log to `path` (default `default_log_file()`), from the root logger; returns the path, or `None` when the
    file can't be opened (must-tui then runs without it). Calling it again doesn't add a second handler."""

    path = path or default_log_file()
    root = logging.getLogger()
    for handler in root.handlers:
        if handler.get_name() == HANDLER_NAME:
            return Path(getattr(handler, "baseFilename", path))
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        handler = _PrivateRotatingFileHandler(path, maxBytes=MAX_BYTES, backupCount=BACKUP_COUNT, encoding="utf-8")
    except OSError:
        return None
    handler.set_name(HANDLER_NAME)
    handler.setLevel(logging.INFO)
    handler.setFormatter(logging.Formatter(LOG_FORMAT))
    root.addHandler(handler)
    return path
