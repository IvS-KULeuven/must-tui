# User Guide

This section describes how to install and run `must-tui`.

## Installation

```bash
uv tool install must-tui
```

## Run

```bash
must-tui
```

Pass `--config` to use a config file at a non-default location:

```bash
must-tui --config /path/to/my-config.json
```

Pass `--mission` to choose one of the missions in the config file (see [Missions](#missions)):

```bash
must-tui --mission ariel
```

`--list-plugins` prints the installed [plugins](plugins.md) and exits.

### Plotting from the command line

must-tui can plot parameters as soon as it has loaded the parameter list:

```bash
must-tui --plot 'FC2_._T_CCD_VAL' --start now-7d --backend matplotlib
must-tui --plot NC01_CCD1_TS --plot NC01_PRT1 --start '2025-12-01 06:00' --end start+6h
```

- `--plot PATTERN` plots every parameter that PATTERN matches. It is a regular expression, matched like the search
  box does: case-insensitive, against the parameter name and its descriptions. Give `--plot` more than once for
  several patterns. The patterns end up in the search box, so the list shows what was plotted. A pattern that
  matches nothing gives a warning. As with `Ctrl+T`, more than 20 parameters asks first and more than 200 is
  refused.
- `--start` and `--end` take what the time range fields take (`2025-12-01 06:00`, `now-7d`, `yesterday`, …);
  `--start` can be relative to the end (`end-6h`) and `--end` to the start (`start+2h`). Without `--end` the range
  ends now; without `--start` it is the day before `--end`; without both, the last time range used. Times are UTC.
- `--backend matplotlib` also opens the Matplotlib window (it needs a graphical session); the default is `tui`.

Invalid options (a pattern that isn't a valid regular expression, a start after the end) stop must-tui with a
message before it starts.

## Configuration

### Creating the config file

Create the config file by answering a few questions (the MUST link URL, your username and optionally password, and
the mission's data provider and name):

```bash
must-tui --init-config                            # the default location, ~/.config/must-tui/config.json
must-tui --init-config --config /path/to/my-config.json
```

When must-tui is started in a terminal without a config file and without `MUST_LINK_BASE_URL` set, it offers to
do this first. An existing file is never overwritten. The file is readable by you only (mode 0600), as it may
hold your password; leave the password empty to keep it out of the file and set `MUST_LINK_PASSWORD` instead.
The new file has one mission; add others to its `missions` section by hand (see [Missions](#missions)).

### Precedence

The application reads MUST link connection settings from environment variables
with precedence over the config file.

Configuration precedence:

1. Environment variables
2. The config file

Only one config file is read: the one given with `--config <path>`, or
`$XDG_CONFIG_HOME/must-tui/config.json` (by default `~/.config/must-tui/config.json`) when `--config` is not used. The default file
is not consulted as a further fallback when `--config` is given.

Supported environment variables:

- `MUST_LINK_BASE_URL`
- `MUST_LINK_USERNAME`
- `MUST_LINK_PASSWORD`

If any required value is missing from both sources, login fails with an error.

Example config file:

```json
{
	"base_url": "https://mustlink.example.org",
	"username": "your-username",
	"password": "your-password",
	"connect_timeout": 30,
	"token": "optional-fallback-token"
}
```

Example environment-based setup:

```bash
export MUST_LINK_BASE_URL="https://mustlink.example.org"
export MUST_LINK_USERNAME="your-username"
export MUST_LINK_PASSWORD="your-password"
must-tui
```

### Missions

must-tui is not tied to one mission. The config file can describe several missions in a `missions` section; each
one names the MUST link data provider to use, and can override any of the top-level `base_url`, `username`,
`password`, `token` and `connect_timeout` (e.g. when a mission uses another MUST link server or account):

```json
{
	"base_url": "https://mustlink.example.org",
	"username": "your-username",
	"password": "your-password",
	"default_mission": "plato",
	"missions": {
		"plato": {"data_provider": "PLATO"},
		"ariel": {
			"data_provider": "ARIEL",
			"base_url": "https://other-mustlink.example.org",
			"username": "your-ariel-username",
			"password": "your-ariel-password"
		}
	}
}
```

The mission is chosen by, in this order:

1. `--mission NAME`
2. the environment variable `MUST_TUI_MISSION`
3. `default_mission` in the config file
4. the only mission, when exactly one is configured

Otherwise must-tui stops with a message listing the configured missions. The `MUST_LINK_*` environment variables
still override the credentials of the selected mission, and `MUST_TUI_DATA_PROVIDER` its data provider. One
must-tui runs for one mission; start a second one in another terminal to look at two missions side by side. The
status bar shows the data provider in use, and each mission remembers its own recent time ranges.

### Plugin

A mission can name a plugin with mission-specific behaviour, e.g. `"plugin": "plato"`; see
[Mission plugins](plugins.md). When the plugin defines parameter groups, a selector to the right of the Regex checkbox
limits the parameter list (and the search) to one group. `F10` lists the installed plugins and switches to
another one for the rest of the session. A plugin's commands are in the command palette (`Ctrl+P`); the help (`F1`)
lists them and their keys. A plugin can also add derived parameters, computed from MUST parameters: they are in
the parameter list as `NAME [derived: description]`.

### MIB

The parameter info panel and the descriptions in the parameter list come from the mission's MIB (its PCF file,
`pcf.dat`). Tell must-tui where to find it with `mib` in the mission:

```json
"missions": {
	"ariel": {
		"data_provider": "ARIEL",
		"mib": {"source": "https://mib.example.org/ariel/mib.tar.gz", "max_age_hours": 24}
	}
}
```

`"mib": "<source>"` is short for `{"source": "<source>"}`. A source can be:

- **a local path** (or `file://` URL) of `pcf.dat`, of a directory containing it, or of a `.tar`, `.tar.gz`/`.tgz`
  or `.zip` archive with a `pcf.dat` inside. It is read at every start.
- **an `http://` or `https://` URL** of such a file or archive. The downloaded `pcf.dat` is kept in
  `~/.cache/must-tui/mib/<mission>/` and used until it is older than `max_age_hours` (default 24). must-tui then
  starts with that copy and fetches a new one in the background. When the download fails, it keeps using the
  copy it has, with a warning.

`mib` can also be a list of sources. They are merged in that order: for a parameter that is in several of them, the
last one wins. For example, a newer MIB that only covers part of the parameters, on top of a complete one:

```json
"plato": {
	"data_provider": "PLATO",
	"mib": ["~/data/MIB-5.2/PLATO_TMTCICD_AnnexD_MIB.zip", "~/data/partial-mib/pcf.dat"]
}
```

When one of several sources can't be loaded, must-tui uses the others and shows a warning.
`MUST_TUI_MIB_SOURCE` replaces the configured sources; separate several with `;`.

A unit written as `NULL` in the MIB is shown as no unit.

`F9` shows the MIB info: per source, in merge order, where it was read from (the file, the member of an archive,
or the cached copy of a download), when that file was modified or downloaded, its version (from the `vdf.dat` next
to the `pcf.dat`, when there is one), how many entries it has, how many of them it takes over from earlier sources
(and in which fields they differ), how many a later source replaces, and any warning.

`F5` (refresh the parameter cache) and `Ctrl+R` (reset it) also fetch the MIB again. The status bar shows how
many PCF entries are loaded and where they came from (`local`, `downloaded`, `cache` or `none`; e.g.
`cache+local` for two sources).

Without a MIB the app still works, but shows no parameter info and only MUST's own descriptions. must-tui doesn't
come with a MIB (it used to bundle an old PLATO PCF of unknown version); a `bundled` source is ignored with a
warning.

A config file without a `missions` section (the format of must-tui 0.6 and earlier) still works: it uses the
top-level `data_provider`, or `PLATO` when that is missing. That fallback is deprecated and logs a warning.

## Notes

- The tool requires network access to the MUST backend.
- Authentication must be configured in your runtime environment.

### Log file

While must-tui runs, the terminal can't show log messages: the TUI draws over them. must-tui therefore also logs to
`~/.cache/must-tui/must-tui.log` (`$XDG_CACHE_HOME/must-tui/must-tui.log`): its own messages, those of the CGSE
libraries and a plugin's (Python `logging`). Look there when something doesn't work and no notification explains
why, e.g. a plugin that gives no groups.

- INFO and above only, also with `LOG_LEVEL=debug` (some debug messages contain the login token);
  `LOG_LEVEL=warning` leaves out the INFO messages.
- Readable by you only; it rotates at 1 MB, keeping three older files (`must-tui.log.1` … `.3`).

## Python REPL Helpers

The `must_tui.must` module provides two helper functions that are
useful from a Python REPL or scripts.

In a notebook, prefer the async helpers with `await` when you can:

```python
from must_tui.must import get_parameter_names_async

matches = await get_parameter_names_async(
  name_pattern="nc12.*tsense",
  data_provider="PLATO",
  use_cache=True,
)
```

The synchronous wrappers, such as `get_parameter_names()` and
`get_parameter_series()`, are still available for plain scripts and will also
work in notebooks through an internal bridge.

### `get_parameter_names()`

Use this function to search parameter names and descriptions.

```python
from must_tui.must import get_parameter_names

matches = get_parameter_names(
    name_pattern="nc12.*tsense",
    data_provider="PLATO",
    use_cache=True,
)

for name, description in matches.items():
    print(name, "-", description)
```

Arguments:

- `name_pattern` (`str`): Case-insensitive regex pattern. If the regex is
  invalid, the value is treated as a literal string.
- `data_provider` (`str | None`): Optional provider name. If omitted, all
  available providers are searched.
- `use_cache` (`bool`): When `True` (default), searches the local parameter
  catalog cache for faster lookups.

Returns:

- `dict[str, str]`: Mapping of parameter name to description.

### `search_parameters()`

Use this function to search parameters and retrieve all available metadata in one call — richer than `get_parameter_names()` because it returns structured records instead of a plain name-to-description mapping.

```python
from must_tui.must import search_parameters
import pandas as pd

results = search_parameters(
    name_pattern="nc12.*tsense",
    data_provider="PLATO",
    use_cache=True,
)

# Each result is a NavigableDict — supports attribute access
for rec in results:
    print(rec.name, rec.first_sample, rec.pcf_unit)

# Compatible with pandas
df = pd.DataFrame(results)
print(df[["name", "description", "first_sample", "last_sample", "pcf_description_2"]])
```

Arguments:

- `name_pattern` (`str`): Case-insensitive regex pattern matched against parameter name, MUST description, and PCF `description_2`. If the regex is invalid, the value is treated as a literal string.
- `data_provider` (`str | None`): Optional provider name. If omitted, all available providers are searched.
- `use_cache` (`bool`): When `True` (default), searches the local parameter catalog cache for faster lookups.

Returns:

- `list[NavigableDict]`: List of records sorted by parameter name. Each record contains:
  - MUST server fields in snake_case (e.g. `name`, `description`, `data_type`, `first_sample`, `last_sample`, `unit`, `provider`)
  - PCF/MIB fields prefixed with `pcf_` (e.g. `pcf_description_2`, `pcf_unit`, `pcf_ptc`)

The async counterpart `search_parameters_async()` accepts the same arguments plus an optional `ctx` (`MustContext`).

### `get_parameter_series()`

Use this function to retrieve one or more parameter time series.

```python
from datetime import datetime
from must_tui.must import get_parameter_series

series = get_parameter_series(
    parameter_names=["CNLA1022", "CNLA1023"],
    data_provider="PLATO",
    start=datetime(2025, 1, 1, 0, 0, 0),
    end=datetime(2026, 1, 1, 1, 0, 0),
)

for par_name, samples in series.items():
    print(par_name, len(samples), "samples")
```

Arguments:

- `parameter_names` (`str | list[str]`): One parameter name or a list of names.
- `data_provider` (`str`): Provider name used for data retrieval.
- `start` (`str | datetime | None`): Optional start time, in UTC.
- `end` (`str | datetime | None`): Optional end time, in UTC.
- `ctx` (`MustContext | None`): Optional authenticated context.

If `start` and `end` are omitted, the helper uses metadata bounds
(`first-sample` and `last-sample`) per parameter.

Returns:

- `dict[str, list[tuple[datetime, float | int]]]`: Mapping of parameter name to
  `(timestamp, value)` samples. The timestamps are naive `datetime`s in UTC.
