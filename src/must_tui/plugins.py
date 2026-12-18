"""Mission plugins: mission-specific behaviour that doesn't belong in must-tui itself.

A plugin is found by the name in the mission's `plugin` setting (config `missions.<name>.plugin`, or
`MUST_TUI_PLUGIN`), as an entry point in the `must_tui.plugins` group of an installed package, e.g. in its
`pyproject.toml`:

```toml
[project.entry-points."must_tui.plugins"]
plato = "must_tui_plato.plugin:create_plugin"
```

The entry point is a callable (a function or a class) that takes a `PluginContext` and returns the plugin object.
Only the configured plugin is loaded, never all installed ones.

The plugin object is duck-typed: must-tui calls a hook only when the object has it, so a plugin doesn't need to
import must-tui, and new hooks can be added without breaking existing plugins. `MustTuiPlugin` documents the hooks.
A hook that raises is logged and switched off for the rest of the session, never crashing must-tui; must-tui then
behaves as without that hook.
"""

from __future__ import annotations

import importlib.metadata
import re
from dataclasses import dataclass, field
from typing import Any, Callable, Iterable, Protocol, runtime_checkable

from egse.log import logger

from must_tui.profile import MissionProfile

PLUGIN_GROUP = "must_tui.plugins"
"""The entry-point group that plugins register in."""

PLUGIN_API_VERSION = 1
"""The version of the hooks below. A plugin may set `api_version`; one newer than this is not loaded."""


@dataclass(frozen=True)
class PluginContext:
    """What a plugin gets when it is created."""

    profile: MissionProfile
    """The mission it is loaded for (no credentials in its `repr()`)."""
    api_version: int = PLUGIN_API_VERSION
    """The `PLUGIN_API_VERSION` of this must-tui."""


@runtime_checkable
class MustTuiPlugin(Protocol):
    """The hooks a plugin can provide. Only for documentation and type checking: every hook is optional.

    - `name: str` — shown to the user (default: the entry point's name).
    - `api_version: int` — the `PLUGIN_API_VERSION` the plugin was written for (default 1).
    - `mib_fetchers() -> dict[str, MibFetcher]` — extra MIB source URL schemes, e.g. `{"sftp": fetch_sftp}`; see
      `must_tui.mib_source.MibFetcher`. Called once, when the plugin is loaded.
    - `parameter_description(mib_name, metadata, mib_info) -> str | None` — the description shown in brackets after
      a parameter's name in the parameter list (and searched), from its MUST metadata (`description`, ...) and its
      PCF fields (`mib_info`, empty when the MIB doesn't have it). `None` keeps must-tui's own choice (the MUST
      description, else the PCF description). Called for every parameter of the catalog, so keep it fast.
    - `parameter_groups(catalog, mib) -> dict[str, Iterable[str]]` — named groups of parameters (MIB names), offered
      in a selector above the parameter list, in this order. `catalog` maps the MIB names known to MUST to their
      metadata, `mib` the loaded PCF (MIB name → fields). Called on a worker thread (it may be slow) after every
      catalog or MIB (re)load. Names not in the catalog are ignored.
    - `commands() -> list[dict]` — commands for the command palette (`Ctrl+P`), each optionally on a key. A command
      is a dict (or an object with these attributes): `id` (letters, digits, `_.-`), `title`, `run` (a callable
      taking a `must_tui.plugin_context.CommandContext`; a plain function runs on a worker thread, an `async` one on
      the event loop), and optionally `help` and `key` (`"ctrl+<letter>"` or `"f<n>"`; refused when must-tui or
      Textual already uses it). Called when the plugin is loaded.
    - `derived_parameters(catalog, mib) -> list[dict]` — parameters computed from MUST parameters, shown in the
      parameter list like the others. Each is a dict (or an object with these attributes): `name` (not a MUST
      parameter), `inputs` (MUST parameter names), `compute(inputs) -> (times, values)` (called on a worker thread
      with `{input name: (times, values)}`, MUST's `value`s, already in engineering units), and optionally
      `description` and `unit`. Called on a worker thread after every catalog or MIB (re)load; see
      `must_tui.series`.
    """

    name: str


@dataclass
class LoadedPlugin:
    """A loaded plugin and the hooks that still work."""

    name: str
    """The plugin's `name`, else the entry point's name."""
    entry_point: str
    """The entry point's value (`module:callable`), for the user to see where the plugin comes from."""
    distribution: str | None
    """The installed package (`name version`) the entry point comes from, when known."""
    obj: Any = field(repr=False)
    """The plugin object."""
    disabled_hooks: set[str] = field(default_factory=set)
    """Hooks that raised once and are no longer called."""

    def has_hook(self, hook: str) -> bool:
        return hook not in self.disabled_hooks and callable(getattr(self.obj, hook, None))

    def call(self, hook: str, *args: Any, default: Any = None) -> Any:
        """Call `hook(*args)`; `default` when the plugin doesn't have it, or it raises (then it's switched off)."""

        if not self.has_hook(hook):
            return default
        try:
            return getattr(self.obj, hook)(*args)
        except Exception as exc:  # a plugin bug must not break must-tui
            self.disabled_hooks.add(hook)
            logger.error(f"Plugin {self.name}: hook {hook}() failed and is switched off: {exc!r}")
            return default


class PluginError(Exception):
    """The configured plugin can't be loaded; the message is meant for the user."""


def _entry_points() -> list[importlib.metadata.EntryPoint]:
    return list(importlib.metadata.entry_points(group=PLUGIN_GROUP))


def available_plugins() -> list[str]:
    """The names of the installed plugins."""

    return sorted({entry_point.name for entry_point in _entry_points()})


@dataclass(frozen=True)
class PluginInfo:
    """An installed plugin, as its entry point describes it (without importing it)."""

    name: str
    """The entry point's name: what a mission's `plugin` setting refers to."""
    entry_point: str
    """The entry point's value (`module:callable`)."""
    distribution: str | None
    """The installed package (`name version`) the entry point comes from, when known."""


def installed_plugins() -> list[PluginInfo]:
    """The installed plugins, sorted by name. Nothing is imported: listing them runs no plugin code."""

    plugins = []
    for entry_point in _entry_points():
        distribution = None
        if entry_point.dist is not None:
            distribution = f"{entry_point.dist.name} {entry_point.dist.version}"
        plugins.append(PluginInfo(entry_point.name, entry_point.value, distribution))
    return sorted(plugins, key=lambda info: (info.name, info.entry_point))


def format_plugin_list(plugins: list[PluginInfo], configured: str | None = None) -> str:
    """The plugin list as printed by `must-tui --list-plugins`; `configured` (a name) is marked."""

    if not plugins:
        return "No must-tui plugins are installed."
    width = max(len(info.name) for info in plugins)
    lines = []
    for info in plugins:
        source = info.entry_point + (f" ({info.distribution})" if info.distribution else "")
        marker = "  ← configured" if info.name == configured else ""
        lines.append(f"{info.name:<{width}}  {source}{marker}")
    return "\n".join(lines)


def load_plugin(profile: MissionProfile) -> LoadedPlugin | None:
    """Load `profile.plugin` (`None` when the mission has no plugin).

    Raises:
        PluginError: when it isn't installed, can't be imported or created, or needs a newer must-tui.
    """

    if not profile.plugin:
        return None
    matches = [entry_point for entry_point in _entry_points() if entry_point.name == profile.plugin]
    if not matches:
        installed = ", ".join(available_plugins()) or "none"
        raise PluginError(f"Plugin '{profile.plugin}' is not installed (installed plugins: {installed}).")
    entry_point = matches[0]
    if len(matches) > 1:
        logger.warning(f"Several plugins are named '{profile.plugin}'; using {entry_point.value}.")

    try:
        factory = entry_point.load()
        obj = factory(PluginContext(profile))
    except Exception as exc:
        raise PluginError(f"Plugin '{profile.plugin}' ({entry_point.value}) could not be loaded: {exc!r}") from exc

    api_version = getattr(obj, "api_version", 1)
    if not isinstance(api_version, int) or api_version > PLUGIN_API_VERSION:
        raise PluginError(
            f"Plugin '{profile.plugin}' needs plugin API version {api_version}; this must-tui has "
            f"{PLUGIN_API_VERSION}. Update must-tui."
        )

    distribution = None
    if entry_point.dist is not None:
        distribution = f"{entry_point.dist.name} {entry_point.dist.version}"
    name = getattr(obj, "name", None)
    plugin = LoadedPlugin(
        name=name if isinstance(name, str) and name else entry_point.name,
        entry_point=entry_point.value,
        distribution=distribution,
        obj=obj,
    )
    _register_mib_fetchers(plugin)
    logger.info(f"Loaded plugin {plugin.name} ({plugin.entry_point}).")
    return plugin


def _register_mib_fetchers(plugin: LoadedPlugin) -> None:
    from must_tui.mib_source import register_mib_fetcher

    fetchers = plugin.call("mib_fetchers", default={})
    if not isinstance(fetchers, dict):
        logger.error(f"Plugin {plugin.name}: mib_fetchers() must return a dict, not {type(fetchers).__name__}.")
        return
    for scheme, fetcher in fetchers.items():
        if isinstance(scheme, str) and callable(fetcher):
            register_mib_fetcher(scheme, fetcher)
        else:
            logger.error(f"Plugin {plugin.name}: ignoring MIB fetcher {scheme!r}: not a scheme and a callable.")


_ACTIVE: dict[str, tuple[LoadedPlugin | None, str | None]] = {}
"""Per mission name: the loaded plugin (or `None`) and the error message, see `activate_plugin()`."""


def activate_plugin(profile: MissionProfile) -> tuple[LoadedPlugin | None, str | None]:
    """Load the mission's plugin once per mission (also for the REPL helpers). Never raises.

    Returns:
        `(plugin, None)`, `(None, None)` without a plugin, or `(None, message)` when it can't be loaded.
    """

    key = f"{profile.name}:{profile.plugin}"
    if key not in _ACTIVE:
        try:
            _ACTIVE[key] = (load_plugin(profile), None)
        except PluginError as exc:
            logger.error(str(exc))
            _ACTIVE[key] = (None, str(exc))
    return _ACTIVE[key]


def parameter_groups_from_plugin(
    plugin: LoadedPlugin,
    catalog: dict[str, dict],
    mib: dict[str, dict],
) -> dict[str, frozenset[str]]:
    """Call the plugin's `parameter_groups` hook and check its result: `{name: frozenset(MIB names)}`, in its order.

    Invalid entries (a non-string name, members that aren't a collection of strings) are logged and left out; an
    invalid result as a whole, or a hook that raises, gives no groups.
    """

    groups = plugin.call("parameter_groups", catalog, mib, default={})
    if not isinstance(groups, dict):
        logger.error(f"Plugin {plugin.name}: parameter_groups() must return a dict, not {type(groups).__name__}.")
        return {}
    result: dict[str, frozenset[str]] = {}
    for name, members in groups.items():
        if not isinstance(name, str) or not name or isinstance(members, (str, bytes)):
            logger.error(f"Plugin {plugin.name}: ignoring parameter group {name!r}: not a name and a collection.")
            continue
        try:
            names = frozenset(members)
        except TypeError:
            logger.error(f"Plugin {plugin.name}: ignoring parameter group {name!r}: its members aren't a collection.")
            continue
        result[name] = frozenset(member for member in names if isinstance(member, str))
    return result


COMMAND_ID_PATTERN = re.compile(r"[A-Za-z0-9_.-]+")
"""What a command id may contain: it ends up inside a Textual action string (`plugin_command('<id>')`)."""

PLUGIN_KEY_PATTERN = re.compile(r"ctrl\+[a-z]|f([1-9]|1[0-9]|2[0-4])")
"""The keys a plugin command may use: Ctrl+letter or a function key. Plain letters would be typed into the focused
search field instead."""

TERMINAL_KEYS = frozenset({"ctrl+h", "ctrl+i", "ctrl+m"})
"""Keys that terminals send as backspace, tab and enter."""


@dataclass(frozen=True)
class PluginCommand:
    """A command from a plugin's `commands()` hook."""

    id: str
    title: str
    run: Callable[[Any], Any] = field(repr=False)
    help: str = ""
    key: str | None = None
    """The key (Textual key id, e.g. `ctrl+g`), or `None` for the command palette only."""


def _command_field(item: Any, name: str) -> Any:
    return item.get(name) if isinstance(item, dict) else getattr(item, name, None)


def commands_from_plugin(plugin: LoadedPlugin) -> list[PluginCommand]:
    """Call the plugin's `commands` hook and check its result. Invalid commands are logged and left out."""

    items = plugin.call("commands", default=[])
    if not isinstance(items, (list, tuple)):
        logger.error(f"Plugin {plugin.name}: commands() must return a list, not {type(items).__name__}.")
        return []
    commands: list[PluginCommand] = []
    seen: set[str] = set()
    for item in items:
        command_id, title, run = (_command_field(item, name) for name in ("id", "title", "run"))
        help_text, key = _command_field(item, "help"), _command_field(item, "key")
        if not isinstance(command_id, str) or not COMMAND_ID_PATTERN.fullmatch(command_id) or command_id in seen:
            logger.error(
                f"Plugin {plugin.name}: ignoring command {command_id!r}: its id is missing, invalid or used twice."
            )
            continue
        if not isinstance(title, str) or not title.strip() or not callable(run):
            logger.error(f"Plugin {plugin.name}: ignoring command {command_id!r}: it needs a title and a callable run.")
            continue
        seen.add(command_id)
        commands.append(
            PluginCommand(
                id=command_id,
                title=title.strip(),
                run=run,
                help=help_text.strip() if isinstance(help_text, str) else "",
                key=key.strip().lower() if isinstance(key, str) and key.strip() else None,
            )
        )
    return commands


def check_command_keys(
    commands: Iterable[PluginCommand],
    reserved: Iterable[str],
    plugin_name: str = "plugin",
    where: str = "the command palette (Ctrl+P)",
) -> tuple[list[PluginCommand], list[str]]:
    """Drop the keys that a plugin command can't have (the command stays, in the command palette).

    A key must match `PLUGIN_KEY_PATTERN`, not be in `reserved` (keys must-tui and Textual use) or `TERMINAL_KEYS`,
    and not be taken by an earlier command. `where`: where the command still is, for the message.

    Returns:
        The commands (with `key=None` where it was dropped), and a message per dropped key.
    """

    taken = set(reserved) | TERMINAL_KEYS
    result: list[PluginCommand] = []
    warnings: list[str] = []
    for command in commands:
        key = command.key
        if key is not None:
            problem = None
            if not PLUGIN_KEY_PATTERN.fullmatch(key):
                problem = "only Ctrl+letter and function keys can be used"
            elif key in taken:
                problem = "it is already in use"
            if problem:
                warnings.append(
                    f"Plugin {plugin_name}: command '{command.title}' gets no key {key!r} ({problem}); "
                    f"it is in {where}."
                )
                command = PluginCommand(command.id, command.title, command.run, command.help, None)
            else:
                taken.add(key)
        result.append(command)
    return result, warnings
