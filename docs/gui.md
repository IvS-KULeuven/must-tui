# The GUI (`must-gui`)

`must-gui` opens a window to search the parameters and plot them: the same parameters, MIB, plugins, configuration
and recent time ranges as `must-tui`, in a Qt window instead of the terminal. It's new and doesn't do everything the
TUI does yet (see below).

## Installing

The GUI needs Qt (PySide6), which comes with the `gui` extra; `must-tui` without it stays as it is:

```bash
uv tool install 'must-tui[gui]'      # or: pip install 'must-tui[gui]'
```

In a checkout: `uv sync --extra gui` (or `uv sync --all-extras`: a plain `uv sync` removes the extras again).
Without the extra, `must-gui` says how to install it and exits.

On Linux, Qt needs a few system libraries the wheels don't include (e.g. `libEGL`, `libxkbcommon`); a desktop
installation has them.

## Starting

```bash
must-gui
must-gui --mission plato --config path/to/config.json
```

The configuration is the one of `must-tui` (see the [User Guide](user.md)). Warnings and errors are also logged to
`~/.cache/must-tui/must-tui.log`.

## Using it

- **Search**: type in the search field (`Ctrl+F`): a regular expression matched against the name and the
  descriptions, as in the TUI. Untick *Regex* for fuzzy matching. The list shows all matches (no 500 limit).
- **Groups**: with a plugin that defines parameter groups, the selector above the search field limits the list to one.
- **Info**: below the list, the selected parameter's MIB fields at once, and its metadata from MUST (data type,
  first and last sample, …) once the selection stays on it for a moment: moving through the list with the arrow
  keys doesn't send a request per row. With the parameter plotted, also how many samples are plotted.
- **Plot**: Enter or double-click plots the selected parameters (Ctrl/Shift-click selects several; also
  *Plot selected*). Parameters already plotted are not fetched again; more than 20 at once asks first, more than
  200 is refused. A summary of what was plotted shows in the status bar (red when something is missing).
- **Time range**: type the start and end (UTC) and press Enter or *Apply*. The fields accept what the TUI's do:
  `2025-10-01 12:00`, `now-6h`, `yesterday`, `end-2d`, … *Ranges* offers the presets, the selected parameter's
  data (all of it, or the last hour, 6 hours, … up to its last sample, from MUST's metadata) and the recent ranges.
- **Pan and zoom** with the plot's toolbar (the arrows-cross and the magnifier). The new range goes into the
  time range fields, and what the fetched data doesn't cover is fetched again.
- **Stop** (or Esc) stops fetching; what arrived until then is plotted.
- `Ctrl+Q` quits.

## Not in the GUI yet

Plugin commands, marks, switching plugins, refreshing the
MIB or the parameter catalog (both are refreshed by `must-tui`), a locked Y range, and `--plot` at startup.
