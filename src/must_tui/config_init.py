"""Create a must-tui config file by asking a few questions on the terminal (`must-tui --init-config`).

The file gets one mission (see `must_tui.profile`), which is also its `default_mission`; more missions can be added
to its `missions` section by hand afterwards. The password is optional: left empty, it isn't stored and
`MUST_LINK_PASSWORD` must provide it. The file is created with mode 0600 (owner read/write only), as it may hold a
password, and an existing file is never overwritten.
"""

from __future__ import annotations

import getpass
import json
import os
from collections.abc import Callable
from pathlib import Path
from typing import Any

from must_tui.profile import default_config_file, is_valid_mission_name

InputFn = Callable[[str], str]
PrintFn = Callable[[str], None]


def build_config(
    base_url: str,
    username: str,
    password: str,
    mission: str,
    data_provider: str,
    mib_source: str = "",
) -> dict[str, Any]:
    """Return the content of a config file with one mission; empty username/password/MIB source are left out."""

    config: dict[str, Any] = {"base_url": base_url}
    if username:
        config["username"] = username
    if password:
        config["password"] = password
    config["default_mission"] = mission
    config["missions"] = {mission: {"data_provider": data_provider}}
    if mib_source:
        config["missions"][mission]["mib"] = {"source": mib_source}
    return config


def write_new_config(path: Path, config: dict[str, Any]) -> None:
    """Write `config` to `path`, readable by the owner only. Creates the parent directories.

    Raises:
        FileExistsError: when `path` already exists (it is never overwritten).
    """

    path.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as config_fd:
        json.dump(config, config_fd, indent=2)
        config_fd.write("\n")


def _ask(input_fn: InputFn, prompt: str, default: str = "", required: bool = True) -> str:
    """Ask until a non-empty answer is given (or the default is accepted); optional questions may stay empty."""

    suffix = f" [{default}]" if default else ""
    while True:
        answer = input_fn(f"{prompt}{suffix}: ").strip() or default
        if answer or not required:
            return answer


def prompt_config(
    input_fn: InputFn = input,
    password_fn: InputFn = getpass.getpass,
    print_fn: PrintFn = print,
) -> dict[str, Any]:
    """Ask for the MUST link connection and the mission, and return the config content."""

    while True:
        base_url = _ask(input_fn, "MUST link base URL (e.g. https://mustlink.example.org)").rstrip("/")
        if base_url.startswith(("https://", "http://")):
            break
        print_fn("The base URL must start with https:// or http://.")

    username = _ask(input_fn, "Username (leave empty to use MUST_LINK_USERNAME)", required=False)
    password = password_fn("Password (not shown; leave empty to use MUST_LINK_PASSWORD instead of storing it): ")

    data_provider = _ask(input_fn, "MUST link data provider of the mission (e.g. PLATO)")
    while True:
        mission = _ask(input_fn, "Mission name", default=data_provider.lower())
        if is_valid_mission_name(mission):
            break
        print_fn("Use letters, digits, '_', '-' and '.', starting with a letter or digit.")

    mib_source = _ask(
        input_fn,
        "MIB source: path or http(s) URL of pcf.dat, its directory, or a .tar.gz/.zip (leave empty for none)",
        required=False,
    )

    return build_config(base_url, username, password.strip(), mission, data_provider, mib_source)


def run_init_config(
    path: Path | None = None,
    input_fn: InputFn = input,
    password_fn: InputFn = getpass.getpass,
    print_fn: PrintFn = print,
) -> int:
    """Create the config file interactively. Returns a process exit code (0 when the file was written)."""

    path = Path(path) if path is not None else default_config_file()
    if path.exists():
        print_fn(f"The config file {path} already exists; it is left unchanged. Edit it to add another mission.")
        return 1

    print_fn(f"Creating the must-tui config file {path}.")
    try:
        config = prompt_config(input_fn, password_fn, print_fn)
    except (EOFError, KeyboardInterrupt):
        print_fn("\nCancelled, no config file written.")
        return 1

    try:
        write_new_config(path, config)
    except FileExistsError:
        print_fn(f"The config file {path} was created meanwhile; it is left unchanged.")
        return 1
    except OSError as exc:
        print_fn(f"Could not write the config file {path}: {exc}")
        return 1

    print_fn(f"Wrote {path} (readable by you only), with mission '{config['default_mission']}'.")
    return 0


def offer_init_config(
    path: Path,
    input_fn: InputFn = input,
    password_fn: InputFn = getpass.getpass,
    print_fn: PrintFn = print,
) -> bool:
    """Offer to create the missing config file `path`. Returns `False` when creating it was accepted but failed."""

    try:
        answer = input_fn(f"No config file found at {path}. Create one now? [Y/n] ").strip().lower()
    except (EOFError, KeyboardInterrupt):
        print_fn("")
        return True
    if answer not in ("", "y", "yes"):
        print_fn("Continuing without a config file (create one later with: must-tui --init-config).")
        return True
    return run_init_config(path, input_fn, password_fn, print_fn) == 0
