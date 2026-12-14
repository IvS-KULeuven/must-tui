import argparse
import os
import sys
from pathlib import Path

from .config_init import offer_init_config, run_init_config
from .must_app import MUSTApp
from .plugins import format_plugin_list, installed_plugins
from .profile import ConfigError, default_config_file, load_profile

from textual import log


def main():
    parser = argparse.ArgumentParser(description="MUST TUI — terminal interface for MUST link.")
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
    args = parser.parse_args()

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

    try:
        app = MUSTApp(config_file=args.config, mission=args.mission)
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
