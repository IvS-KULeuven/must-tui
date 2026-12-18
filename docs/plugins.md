# Mission plugins

must-tui itself knows nothing about a particular mission. Mission-specific behaviour lives in a **plugin**: a small
Python object in a package of its own (for PLATO, for example, in `plato-pcot-scripts`). A mission in the config file
names its plugin:

```json
"missions": {
	"plato": {"data_provider": "PLATO", "plugin": "plato"}
}
```

`MUST_TUI_PLUGIN` overrides it (set it to an empty value for no plugin). Only the configured plugin is loaded. When it
isn't installed or fails to load, must-tui shows a warning and works as without a plugin; the status bar shows
`plugin: <name>`, or `plugin: <name> (not loaded)`.

## Finding and switching plugins

`must-tui --list-plugins` prints the installed plugins (name, entry point and package), marks the one configured for
the mission (`--mission` and `--config` apply), and exits. Listing doesn't import the plugins.

In the app, `F10` shows the same list, with "No plugin" and the active plugin marked. Picking another one switches
to it until must-tui stops: the parameter descriptions and groups are rebuilt, and the group selector goes back to
all parameters. The config file is never changed; to keep the plugin, set `"plugin"` in the mission (or
`MUST_TUI_PLUGIN`). When the chosen plugin can't be loaded, the current one stays and the error is shown. A MIB
source type that the new plugin adds (`mib_fetchers`) is used from the next MIB refresh (`F5`) on; source types of
the previous plugin stay registered until must-tui stops.

## The generic plugin

must-tui comes with one optional plugin, `generic`, for any mission with a MIB. It groups the parameters by
generic SCOS-2000 PCF fields: "Not in the MIB" (parameters MUST knows but the MIB doesn't describe), "Numeric",
"Status" and "Text" (`PCF_CATEG`), "Synthetic" (`PCF_NATUR` D, H or S), and "Subsystem <id>" (`PCF_SUBSYS`).
It has two commands: "Show the subsystem group of the selected parameter" (`Ctrl+G`) and "Parameter group summary"
(command palette only). Try it with:

```bash
MUST_TUI_PLUGIN=generic must-tui
```

or `"plugin": "generic"` in a mission of the config file. A mission has one plugin; a mission plugin that wants
these groups too can subclass `must_tui.generic_plugin.GenericPlugin` (and add to its `parameter_groups()`). Its
source is also a starting point for a mission plugin.

## Writing a plugin

A plugin package registers a function (or class) in the `must_tui.plugins` entry-point group, in its
`pyproject.toml`:

```toml
[project.entry-points."must_tui.plugins"]
plato = "must_tui_plato.plugin:create_plugin"
```

The name on the left (`plato`) is what the config's `plugin` refers to. must-tui calls `create_plugin(context)` once,
when the mission starts; `context.profile` is the mission's profile (its name, data provider and MIB sources) and
`context.api_version` the plugin API version of this must-tui.

```python
class PlatoPlugin:
    name = "PLATO"  # shown in the status bar
    api_version = 1  # the plugin API version this plugin was written for

    def __init__(self, context):
        self.profile = context.profile

    def parameter_description(self, mib_name, metadata, mib_info):
        """The description shown after the parameter name in the list, or None for must-tui's own."""
        # e.g. prefer the MIB's long description over MUST's
        return mib_info.get("description_2") or None


def create_plugin(context):
    return PlatoPlugin(context)
```

The plugin doesn't need to import must-tui: every hook is optional, and must-tui only calls the ones the plugin has.
A hook that raises an exception is logged and not called again in that session.

## Hooks

| Hook | Called | Purpose |
|---|---|---|
| `name` | at load | The name shown to the user (default: the entry-point name). |
| `api_version` | at load | The plugin API version it needs (default 1). A newer one than must-tui's is not loaded. |
| `mib_fetchers()` | at load | Extra MIB source types: `{"sftp": fetch}`. `fetch(source, cached_meta)` is an `async` function returning an object with `content` (bytes, or `None` when the cached copy is still current), `etag`, `last_modified` and optionally `location` (where it found the MIB, e.g. the file it picked: shown by F9 as "Fetched from", also for the cached copy); see `must_tui.mib_source.MibFetcher`. The downloaded file is cached like an `https://` source; it may be a `pcf.dat` or an archive with one (zip or tar, recognised by its content, so the source needs no `.zip` suffix). |
| `parameter_description(mib_name, metadata, mib_info)` | per parameter, whenever the catalog or the MIB is (re)loaded | The description shown in brackets after the name in the parameter list (and searched). `metadata` is the parameter's MUST metadata, `mib_info` its PCF fields (empty when the MIB doesn't have it). Return `None` to keep must-tui's own choice. Called for every parameter, so keep it fast. |

| `parameter_groups(catalog, mib)` | after every catalog or MIB (re)load, on a worker thread | Named groups of parameters, offered in a selector next to the search field: `{"Camera N1": ["NC01A001", …], …}`, shown in this order. `catalog` maps the MIB names known to MUST to their metadata, `mib` the loaded PCF (MIB name → fields). Members are MIB names; names that aren't in the catalog are ignored, and the selector shows per group how many are. An invalid group is logged and left out. |
| `derived_parameters(catalog, mib)` | after every catalog or MIB (re)load, on a worker thread | Parameters computed from MUST parameters; see [Derived parameters](#derived-parameters). |
| `commands()` | at load (and after an `F10` switch) | Commands for the command palette (`Ctrl+P`), each optionally on a key; see [Commands](#commands). |

### Parameter groups

When the plugin returns groups, a selector appears to the right of the Regex checkbox. Choosing a group limits the
parameter list, and the search, to that group; "All parameters" shows everything again, and the status bar shows
`<n> of <total> parameters in <group>`. When the groups are recomputed (after `F5`/`Ctrl+R`, or a background
MIB refresh) and the selected group no longer exists, the list goes back to all parameters.

The user's own groups (see the user guide) are listed before the plugin's. A user group with the same name as one of
the plugin's wins; the user can't create one with a plugin group's name.

```python
import collections

class PlatoPlugin:
    def parameter_groups(self, catalog, mib):
        groups = collections.defaultdict(list)
        for name in catalog:
            subsystem = mib.get(name, {}).get("subsys")
            if subsystem:
                groups[f"Subsystem {subsystem}"].append(name)
        return dict(sorted(groups.items()))
```

### Sample values from MUST

What must-tui plots, and what a plugin gets to work with, is the `value` of each sample in MUST link's response.
One real response was checked (2026-12-09, PLATO parameter `DCUA1823`, `ICU_TERM_1`, the first page of 5,000
samples):

- `value` was a float in engineering units: 24.0–29.1 °C, not raw ADC counts, although the MIB gives this
  parameter a calibration curve (`PCF_CURTX` `DCUFP00020`).
- `calibratedValue` was `"N/A"` for every sample.
- MUST's own metadata for it said `dataType: DOUBLE` and `unit: "none"`, while the MIB says `degC`: take units from
  the MIB.

So don't apply the MIB's calibration curves to `value`: that would calibrate twice. Whether MUST calibrates the
values itself or receives them calibrated, and whether status or text parameters look the same, was not checked.

### Commands

`commands()` returns a list of commands; each is a dict (or an object with these attributes):

| Field | |
|---|---|
| `id` | Unique within the plugin; letters, digits, `_`, `.` and `-`. |
| `title` | Shown in the command palette and the help (`F1`). |
| `run` | Called with a `CommandContext` (below) when the command is chosen. |
| `help` | Optional: one line, shown under the title in the palette. |
| `key` | Optional: `"ctrl+<letter>"` or `"f<n>"`. A key must-tui, its widgets or Textual already use (e.g. `Ctrl+T`, "Plot all matches") is refused with a warning; the command is then only in the palette. Mind the terminal (Ctrl+S, Ctrl+B in tmux) and that F11 is often its full-screen key. |

Every command is in the command palette (`Ctrl+P`, while the main screen shows), and the help (`F1`) lists the active
plugin's commands with their keys. A plain function runs on a worker thread, so a slow one doesn't freeze the UI; an
`async def` one runs on the event loop and must not block. An exception is shown as an error; the command stays
available. A thread can't be stopped: when must-tui quits while a plain-function command still runs, the window
closes at once but the process only ends when the command returns.

The `CommandContext` (`must_tui.plugin_context`) is the command's view of the app:

| Attribute / method | |
|---|---|
| `profile`, `plugin_name` | The mission profile and the plugin's name. |
| `catalog`, `mib` | The parameters MUST knows (MIB name → MUST metadata) and the loaded PCF (MIB name → fields). Read only. |
| `groups`, `group` | The parameter groups (name → MIB names): the user's own first, then the plugin's; and the selected group (`None`: all). |
| `selected_parameter` | The MIB name of the parameter last picked, or `None`. |
| `plotted_parameters` | The MIB names of the plotted parameters. |
| `time_range` | The plot's time range (`start`, `end`: naive `datetime`s in UTC). |
| `notify(message, severity="information")` | A notification (`information`, `warning` or `error`). |
| `show_markdown(title, markdown)` | A dialog with Markdown text. |
| `select_parameter(mib_name)` | Pick a parameter as in the list: its MIB info, metadata and plot. |
| `select_group(name)` | Select a parameter group (`None`: all); `ValueError` for an unknown group. |
| `set_time_range(start, end)` | Set the plot's time range (an aware `datetime` is converted to UTC) and fetch the plotted parameters again; `ValueError` unless `start < end`. |

The methods can be called from either kind of command. `select_parameter()`, `select_group()` and
`set_time_range()` change the main screen, so they raise `RuntimeError` while a dialog is open (also the one of
`show_markdown()`: call that last). Use only what is listed here, not the app behind it.

The same commands work in the GUI (`must-gui`), in the menu of its plugin button, top left (with the help as tooltip). There:

- a key is refused when it is the GUI's own (`F1`, `F9`, `Ctrl+Q`, `Ctrl+F`, `Ctrl+M`, `Ctrl+S`) or a text field's
  editing key (`Ctrl+A`, `Ctrl+C`, `Ctrl+V`, `Ctrl+X`, `Ctrl+Y`, `Ctrl+Z`); a key the TUI refuses but the GUI
  doesn't (e.g. `Ctrl+T`) works there;
- `selected_parameter` is the parameter in the info panel (the list's current one), not only one picked with Enter;
- `show_markdown()` opens a window of its own, so the other methods don't raise `RuntimeError` meanwhile;
- `select_parameter()` raises `ValueError` for a name that isn't a parameter.

```python
class PlatoPlugin:
    def commands(self):
        return [{"id": "camera", "title": "Show the camera of the selected parameter", "key": "ctrl+g",
                 "run": self.show_camera}]

    def show_camera(self, context):
        name = context.selected_parameter
        if name is None:
            context.notify("Pick a parameter first.", severity="warning")
            return
        context.show_markdown(name, f"Camera: {camera_of(name)}")  # camera_of(): the plugin's own lookup
```

### Derived parameters

`derived_parameters(catalog, mib)` returns parameters that MUST doesn't have, computed from ones it has. Each is a
dict (or an object with these attributes):

| Field | |
|---|---|
| `name` | Shown in the parameter list; must not be the name of a MUST parameter. |
| `inputs` | The MUST parameters (MIB names, in `catalog`) it is computed from. |
| `compute` | `compute(inputs) -> (times, values)`; `inputs` maps each input's name to its `(times, values)`. |
| `description` | Optional: shown after the name in the list, as `[derived: <description>]`, and searched. |
| `unit` | Optional: shown in the parameter info. |

`catalog` and `mib` are the same as for `parameter_groups()`, so the list can depend on which parameters exist. A
derived parameter with a name MUST has, without a callable `compute`, or with an input MUST doesn't know is left
out, with a warning.

When a derived parameter is picked (or plotted again for a new time range), must-tui fetches its inputs for the
time range, one after the other, and calls `compute` on a worker thread. The times are naive `datetime`s in UTC,
sorted; the values are MUST's `value`s, in engineering units already (see [Sample values from
MUST](#sample-values-from-must)): don't apply MIB calibration curves to them. Inputs are sampled independently, so
their times usually differ: `compute` decides how to combine them. It returns two sequences of equal length: the
times (`datetime`s; aware ones are converted to UTC) and the values (numbers).

- An input without samples in the time range gives the derived parameter no data; `compute` isn't called.
- `Escape` stops the fetch as for any parameter; when the inputs fetched until then have samples, `compute` gets
  those and the result is marked incomplete.
- When `compute` raises or returns something else, the error is shown and nothing is plotted; the other derived
  parameters keep working.
- No MUST request is made for a derived parameter's own metadata: the info panels show its description, unit and
  inputs. It has no data range on MUST, so the Range… dialog can't offer one.
- After a plugin switch (`F10`), the previous plugin's derived parameters are removed from the plot.
- The REPL helpers (`get_parameter_series()` etc.) don't know derived parameters (yet).
- Like a command, a `compute` that still runs when must-tui quits keeps the process alive until it returns.

```python
import bisect


class PlatoPlugin:
    def derived_parameters(self, catalog, mib):
        if not {"DCUA1823", "DCUA1824"} <= set(catalog):
            return []
        return [{
            "name": "ICU_TERM_DIFF",
            "description": "ICU_TERM_1 - ICU_TERM_2",
            "unit": "degC",
            "inputs": ["DCUA1823", "DCUA1824"],
            "compute": self.difference,
        }]

    @staticmethod
    def difference(inputs):
        (times, first), (times_2, second) = inputs["DCUA1823"], inputs["DCUA1824"]
        result_times, result_values = [], []
        for time, value in zip(times, first):
            index = bisect.bisect_right(times_2, time) - 1  # the latest sample of the second at or before `time`
            if index >= 0:
                result_times.append(time)
                result_values.append(value - second[index])
        return result_times, result_values
```

More hooks may follow; the API version goes up when a plugin using one would misbehave on an older must-tui.
