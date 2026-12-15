import argparse
import os
import sys
from pathlib import Path

from .config_init import offer_init_config, run_init_config
from .log_file import default_log_file, setup_log_file
from .must_app import MUSTApp
from .plugins import format_plugin_list, installed_plugins
from .profile import ConfigError, default_config_file, load_profile
from .startup_plot import BACKENDS, startup_plot_from_args

from textual import log


def main():
    parser = argparse.ArgumentParser(
        description="MUST TUI — terminal interface for MUST link.",
        epilog=f"Warnings and errors (also a plugin's) are logged to {default_log_file()}.",
    )
    parser.add_argument(
        "--config",
        metavar="PATH",
        type=Path,
        default=None,
        help="Path to the config JSON file (default: ~/.config/must-tui/config.json).",
    )
    parser.add_argument(
        "--mission",
        metavar="NAME",
        default=None,
        help="The mission from the config file's 'missions' to use (default: MUST_TUI_MISSION, the config's "
        "'default_mission', or its only mission).",
    )
    parser.add_argument(
        "--init-config",
        action="store_true",
        help="Create the config file (at --config, or the default location) by answering a few questions, then exit.",
    )
    parser.add_argument(
        "--list-plugins",
        action="store_true",
        help="List the installed plugins (and mark the one configured for the mission), then exit.",
    )
    plotting = parser.add_argument_group(
        "plotting at startup",
        "Plot parameters as soon as the parameter list is loaded, e.g. "
        "must-tui --plot 'FC2_._T_CCD_VAL' --start now-7d --backend matplotlib",
    )
    plotting.add_argument(
        "--plot",
        metavar="PATTERN",
        action="append",
        help="Plot every parameter that PATTERN matches: a regular expression, matched like the search box does "
        "(case-insensitive; name, descriptions). Can be given more than once.",
    )
    plotting.add_argument(
        "--start",
        metavar="TIME",
        help="Start of the time range, as in the time range fields: '2025-12-01 06:00', 'now-7d', 'yesterday', "
        "'end-6h', ... (default: the day before --end).",
    )
    plotting.add_argument(
        "--end",
        metavar="TIME",
        help="End of the time range, e.g. 'now', '2025-12-02', 'start+6h' (default: now). Without --start and "
        "--end, the last time range used.",
    )
    plotting.add_argument(
        "--backend",
        choices=list(BACKENDS),
        default="tui",
        help="Plot in the terminal (tui, the default) or also in a Matplotlib window (matplotlib).",
    )
    args = parser.parse_args()
    try:
        startup_plot = startup_plot_from_args(args.plot, args.start, args.end, args.backend)
    except ValueError as exc:
        parser.error(str(exc))

    config_file = args.config or default_config_file()
    if args.init_config:
        sys.exit(run_init_config(config_file))
    if args.list_plugins:
        sys.exit(list_plugins(args.config, args.mission))

    # Without a config file (and without credentials in the environment) the app can only start offline:
    # offer to create one, but only when someone is at the terminal to answer.
    if not config_file.exists() and not os.getenv("MUST_LINK_BASE_URL"):
        if sys.stdin.isatty() and sys.stdout.isatty():
            if not offer_init_config(config_file):
                sys.exit(1)
        else:
            print(f"must-tui: no config file at {config_file}; create one with: must-tui --init-config", file=sys.stderr)

    # The terminal can't show log messages while the TUI runs (Textual draws on stderr): keep them in a file.
    setup_log_file()

    try:
        app = MUSTApp(config_file=args.config, mission=args.mission, startup_plot=startup_plot)
    except ConfigError as exc:
        sys.exit(f"must-tui: {exc}")

    app.log.info("Starting MUST TUI application...")
    app.run()
    app.log.info("MUST TUI application has stopped.")


def list_plugins(config_file: Path | None, mission: str | None, print_fn=print) -> int:
    """Print the installed plugins; mark the one configured for the mission (when the config can be read)."""

    configured = None
    mission_name = None
    try:
        profile = load_profile(config_file, mission)
        configured, mission_name = profile.plugin, profile.name
    except ConfigError:
        pass  # listing the plugins doesn't need a config
    plugins = installed_plugins()
    print_fn(format_plugin_list(plugins, configured))
    if configured and configured not in {info.name for info in plugins}:
        print_fn(f"The plugin '{configured}' of mission '{mission_name}' is not installed.")
    return 0


if __name__ == "__main__":
    main()
