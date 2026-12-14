"""Mission profiles: which mission (MUST data provider, credentials) a must-tui session works with.

The config file (`--config`, default `$XDG_CONFIG_HOME/must-tui/config.json`, i.e. `~/.config/must-tui/config.json`)
can describe any number of missions; no mission is special to must-tui:

```json
{
  "base_url": "https://must.example.org/mustlink",
  "username": "...",
  "password": "...",
  "default_mission": "plato",
  "missions": {
    "plato": {"data_provider": "PLATO"},
    "ariel": {"data_provider": "ARIEL", "base_url": "...", "username": "...", "password": "..."}
  }
}
```

Top-level credentials (`base_url`, `username`, `password`, and the optional `token`, `connect_timeout`) are shared
by all missions; a mission entry may override any of them. The environment variables `MUST_LINK_BASE_URL`,
`MUST_LINK_USERNAME` and `MUST_LINK_PASSWORD` override both.

The mission is selected by, in this order: the `mission` argument (`must-tui --mission NAME`), the environment
variable `MUST_TUI_MISSION`, the config's `default_mission`, and the only mission when exactly one is configured.
`MUST_TUI_DATA_PROVIDER` overrides the selected mission's data provider.

A mission (or, in a legacy config, the top level) can name where its MIB comes from: `"mib": "<path or URL>"`,
`"mib": {"source": "<path or URL>", "max_age_hours": 24}`, or a list of these, merged in order (for a parameter in
several, the last one wins). `MUST_TUI_MIB_SOURCE` (sources separated by `;`) replaces them. See
`must_tui.mib_source` for the supported sources.

A mission can name a plugin, `"plugin": "<name>"`, with mission-specific behaviour (see `must_tui.plugins`);
`MUST_TUI_PLUGIN` overrides it (empty: no plugin).

A config without a `missions` section (the format before mission profiles) still works for now: it gives one
mission whose data provider is the top-level `data_provider`, or `PLATO` (deprecated) when that is missing too.
"""

from __future__ import annotations

import datetime
import json
import os
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from egse.log import logger

CREDENTIAL_KEYS = ("base_url", "username", "password", "token", "connect_timeout")
"""Config keys that can be set at the top level (shared) and overridden per mission."""

CREDENTIAL_ENV_VARS = {
    "base_url": "MUST_LINK_BASE_URL",
    "username": "MUST_LINK_USERNAME",
    "password": "MUST_LINK_PASSWORD",
}
"""Environment variables that override a credential from the config file."""

LEGACY_DATA_PROVIDER = "PLATO"
"""Data provider used for a config without `missions` and without `data_provider` (deprecated)."""

DEFAULT_MIB_MAX_AGE = datetime.timedelta(days=1)
"""Default `mib.max_age_hours`: like the parameter catalog, a downloaded MIB is refreshed once a day."""

_MISSION_NAME_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]*$")
"""Allowed mission names: they are used as a directory name in the cache, so no path separators."""


def is_valid_mission_name(name: str) -> bool:
    """Whether `name` can be used as a mission name (it becomes a directory name in the cache)."""

    return bool(_MISSION_NAME_PATTERN.match(name))


class ConfigError(ValueError):
    """The config file or the mission selection is invalid; the message says what to fix."""


@dataclass(frozen=True)
class MibSourceSpec:
    """One configured MIB source."""

    source: str
    """A local path or a URL (see `must_tui.mib_source`)."""
    max_age: datetime.timedelta = DEFAULT_MIB_MAX_AGE
    """How long a downloaded copy is used before it is fetched again (remote sources only)."""


@dataclass(frozen=True)
class MissionProfile:
    """The resolved settings for one mission."""

    name: str
    """The mission's key in the config's `missions` section (lower case for a legacy config)."""
    data_provider: str
    """The MUST link data provider to read parameters from, e.g. `PLATO`."""
    credentials: dict[str, Any] = field(default_factory=dict, repr=False, compare=False)
    """Resolved `CREDENTIAL_KEYS` (env vars applied). Not in `repr()`, so a profile can be logged safely."""
    legacy: bool = False
    """The profile came from a config without a `missions` section."""
    mib_sources: tuple[MibSourceSpec, ...] = ()
    """Where the mission's MIB comes from (see `must_tui.mib_source`), merged in this order: for a parameter in
    several sources, the last one wins. Empty = not configured."""
    plugin: str | None = None
    """The name of the mission's plugin (an entry point in the `must_tui.plugins` group, see `must_tui.plugins`)."""


def default_config_file() -> Path:
    """Return `$XDG_CONFIG_HOME/must-tui/config.json`, by default `~/.config/must-tui/config.json`."""

    config_home = os.getenv("XDG_CONFIG_HOME") or str(Path.home() / ".config")
    return Path(config_home) / "must-tui" / "config.json"


def read_config(config_file: Path | None = None) -> dict[str, Any]:
    """Read the config file; return an empty dict when it doesn't exist.

    Raises:
        ConfigError: when the file is not valid JSON or doesn't contain a JSON object.
    """

    config_file = Path(config_file) if config_file is not None else default_config_file()
    if not config_file.exists():
        return {}
    try:
        with open(config_file) as config_fd:
            config = json.load(config_fd)
    except json.JSONDecodeError as exc:
        raise ConfigError(f"The config file {config_file} is not valid JSON: {exc}") from exc
    if not isinstance(config, dict):
        raise ConfigError(f"The config file {config_file} must contain a JSON object.")
    return config


def configured_missions(config: dict[str, Any]) -> list[str]:
    """Return the mission names of a config's `missions` section (empty for a legacy config)."""

    missions = config.get("missions")
    return list(missions) if isinstance(missions, dict) else []


def select_mission_name(config: dict[str, Any], mission: str | None = None) -> str:
    """Return the name of the mission to use from a config with a `missions` section.

    Raises:
        ConfigError: when the requested mission isn't configured, or none was requested and the config has
            several missions but no `default_mission`.
    """

    names = configured_missions(config)
    if not names:
        raise ConfigError("The config file has no missions in its 'missions' section.")
    available = ", ".join(sorted(names))

    requested = mission or os.getenv("MUST_TUI_MISSION") or config.get("default_mission")
    if requested:
        if requested not in names:
            raise ConfigError(f"Unknown mission '{requested}'. Configured missions: {available}.")
        return requested
    if len(names) == 1:
        return names[0]
    raise ConfigError(
        f"Several missions are configured ({available}): choose one with --mission, MUST_TUI_MISSION "
        "or 'default_mission' in the config file."
    )


def _resolve_credentials(*layers: dict[str, Any]) -> dict[str, Any]:
    """Merge `CREDENTIAL_KEYS` from the layers (later ones win), then apply the `MUST_LINK_*` env vars."""

    credentials: dict[str, Any] = {}
    for layer in layers:
        credentials.update({key: layer[key] for key in CREDENTIAL_KEYS if key in layer})
    for key, env_var in CREDENTIAL_ENV_VARS.items():
        value = os.getenv(env_var)
        if value:
            credentials[key] = value
    return credentials


def _resolve_mib_source(item: Any, where: str) -> MibSourceSpec:
    """Parse one MIB source: a string, or `{"source": ..., "max_age_hours": ...}`."""

    if isinstance(item, str):
        item = {"source": item}
    elif not isinstance(item, dict):
        raise ConfigError(f"Each MIB source of {where} must be a path/URL or an object with 'source'.")

    source = item.get("source")
    if not isinstance(source, str) or not source.strip():
        raise ConfigError(f"'source' of a MIB source of {where} must be a path or URL.")

    max_age_hours = item.get("max_age_hours", DEFAULT_MIB_MAX_AGE.total_seconds() / 3600)
    if isinstance(max_age_hours, bool) or not isinstance(max_age_hours, (int, float)) or max_age_hours < 0:
        raise ConfigError(f"'max_age_hours' of a MIB source of {where} must be a number of hours, 0 or more.")

    return MibSourceSpec(source.strip(), datetime.timedelta(hours=max_age_hours))


def _resolve_mib(mib: Any, where: str) -> dict[str, Any]:
    """Parse a `mib` setting: one source (see `_resolve_mib_source()`) or a list of them, merged in that order.

    `MUST_TUI_MIB_SOURCE` (one source, or several separated by `;`) replaces the configured sources. Returns the
    `MissionProfile` field `mib_sources`.
    """

    env_sources = os.getenv("MUST_TUI_MIB_SOURCE")
    if env_sources:
        mib = [item for item in env_sources.split(";") if item.strip()]
        where = "MUST_TUI_MIB_SOURCE"

    if mib is None:
        items = []
    elif isinstance(mib, list):
        items = mib
    else:
        items = [mib]

    return {"mib_sources": tuple(_resolve_mib_source(item, where) for item in items)}


def _resolve_plugin(plugin: Any, where: str) -> str | None:
    """The plugin name from the config (`MUST_TUI_PLUGIN` overrides it; set to an empty value it means none)."""

    env_plugin = os.getenv("MUST_TUI_PLUGIN")
    if env_plugin is not None:
        return env_plugin.strip() or None
    if plugin is None:
        return None
    if not isinstance(plugin, str):
        raise ConfigError(f"'plugin' of {where} must be the name of a plugin.")
    return plugin.strip() or None


def profile_from_config(config: dict[str, Any], mission: str | None = None) -> MissionProfile:
    """Resolve the mission profile from an already-read config (see the module docstring for the rules)."""

    if "missions" not in config:
        if mission:
            raise ConfigError(f"Mission '{mission}' requested, but the config file has no 'missions' section.")
        data_provider = os.getenv("MUST_TUI_DATA_PROVIDER") or config.get("data_provider")
        if not data_provider:
            logger.warning(
                f"No 'missions' in the config file: using data provider {LEGACY_DATA_PROVIDER}. This fallback is "
                "deprecated, configure your mission(s) in a 'missions' section of the config file."
            )
            data_provider = LEGACY_DATA_PROVIDER
        return MissionProfile(
            name=str(data_provider).lower(),
            data_provider=str(data_provider),
            credentials=_resolve_credentials(config),
            legacy=True,
            plugin=_resolve_plugin(config.get("plugin"), "the config file"),
            **_resolve_mib(config.get("mib"), "the config file"),
        )

    if not isinstance(config["missions"], dict):
        raise ConfigError("'missions' in the config file must be an object, mapping mission names to settings.")

    name = select_mission_name(config, mission)
    if not is_valid_mission_name(name):
        raise ConfigError(
            f"Invalid mission name '{name}': use letters, digits, '_', '-' and '.', starting with a letter or digit."
        )
    entry = config["missions"][name]
    if not isinstance(entry, dict):
        raise ConfigError(f"Mission '{name}' in the config file must be an object.")

    data_provider = os.getenv("MUST_TUI_DATA_PROVIDER") or entry.get("data_provider")
    if not data_provider:
        raise ConfigError(f"Mission '{name}' in the config file has no 'data_provider'.")

    return MissionProfile(
        name=name,
        data_provider=str(data_provider),
        credentials=_resolve_credentials(config, entry),
        plugin=_resolve_plugin(entry.get("plugin"), f"mission '{name}'"),
        **_resolve_mib(entry.get("mib"), f"mission '{name}'"),
    )


def load_profile(config_file: Path | None = None, mission: str | None = None) -> MissionProfile:
    """Read the config file and resolve the mission profile.

    Raises:
        ConfigError: see `read_config()` and `profile_from_config()`.
    """

    return profile_from_config(read_config(config_file), mission)
