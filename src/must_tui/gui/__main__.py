"""`must-gui`: start the Qt window. Needs the `gui` extra: `pip install 'must-tui[gui]'`."""

from __future__ import annotations

import argparse
import asyncio
import os
import sys
from pathlib import Path

from must_tui.log_file import default_log_file, setup_log_file
from must_tui.profile import ConfigError, load_profile

MISSING_GUI_EXTRA = (
    "must-gui needs PySide6 and qasync, which come with the 'gui' extra: pip install 'must-tui[gui]' "
    "(in a checkout: uv sync --extra gui)."
)


def import_qt():
    """Import PySide6 (and qasync) before anything else can import a Qt binding.

    Matplotlib uses the binding that is imported already; a plugin's package may bring in PyQt5 (plato-pcot-scripts
    does), and two Qt bindings in one process don't go together.
    """

    os.environ.setdefault("QT_API", "pyside6")
    import PySide6.QtWidgets  # noqa: F401
    import qasync  # noqa: F401


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        prog="must-gui",
        description="MUST GUI: a window to inspect MUST link telemetry and housekeeping parameters.",
        epilog=f"Warnings and errors (also a plugin's) are logged to {default_log_file()}.",
    )
    parser.add_argument("--config", metavar="PATH", type=Path, default=None,
                        help="Path to the config JSON file (default: ~/.config/must-tui/config.json).")
    parser.add_argument("--mission", metavar="NAME", default=None,
                        help="The mission from the config file's 'missions' to use (as must-tui).")
    args = parser.parse_args(argv)

    try:
        import_qt()
    except ImportError as exc:
        sys.exit(f"{MISSING_GUI_EXTRA}\n({exc})")
    try:
        profile = load_profile(args.config, args.mission)
    except ConfigError as exc:
        sys.exit(f"must-gui: {exc}")
    setup_log_file()

    import qasync
    from PySide6.QtWidgets import QApplication

    from .window import MainWindow

    app = QApplication.instance() or QApplication(sys.argv[:1])
    app.setApplicationName("must-gui")

    async def run() -> None:
        window = MainWindow(profile)
        closed = asyncio.Event()
        app.aboutToQuit.connect(closed.set)
        window.show()
        window._run("startup", window.start())
        await closed.wait()

    qasync.run(run())


if __name__ == "__main__":
    main()
