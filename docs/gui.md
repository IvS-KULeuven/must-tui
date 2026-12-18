# The GUI (`must-gui`)

`must-gui` opens a window to search the parameters and plot them: the same parameters, MIB, plugins, configuration
and recent time ranges as `must-tui`, in a Qt window instead of the terminal. It's new and doesn't do everything the
TUI does yet (see below). Press `F1` (or *Help*) in the window for the in-app help.

![must-gui screenshot](images/mustapp-gui.png)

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

The configuration is the one of `must-tui` (see the [User Guide](user.md)). `must-gui` logs to
`~/.cache/must-tui/must-tui.log` (under `$XDG_CACHE_HOME` when that is set), as `must-tui` does.

## Using it

- **Search**: type in the search field (`Ctrl+F`): a regular expression matched against the name and the
  descriptions (case-insensitive), as in the TUI; the list shows all matches (no 500 limit). Untick *Regex* for
  fuzzy matching: it ranks instead of filtering, so the list always shows the best 100 matches, best first (below
  the list: "best 100 of …"). A pattern like `T_CCD_VAL$` therefore needs *Regex* ticked. An invalid regular
  expression (often a half-typed one) is shown in red below the list, which keeps the previous matches.
- **Groups**: with a plugin that defines parameter groups, the selector above the search field limits the list to one.
  Your own groups (★, first in the selector) are made with the *Groups* button next to it: *Mark by name…* (paste
  MIB names or mnemonics), *Add marked to group…* (also in the Marked list's header), and, with one of yours
  selected, rename, delete, and *Remove selected* in the list's right-click menu. See
  [Your own parameter groups](usage.md#your-own-parameter-groups).
- **Info**: below the list, the selected parameter's MIB fields at once, and its metadata from MUST (data type,
  first and last sample, …) once the selection stays on it for a moment: moving through the list with the arrow
  keys doesn't send a request per row. With the parameter plotted, also how many samples are plotted.
- **MIB info**: `F9`, or a click on the MIB in the status bar: the MIB's sources, files and versions, and which
  source overrides which (as `F9` in the TUI). Fetching remote sources again is not in the GUI yet.
- **Plot**: Enter or double-click plots the selected parameters (Ctrl/Shift-click selects several; also
  *Plot selected*). Parameters already plotted are not fetched again; more than 20 at once asks first, more than
  200 is refused. A summary of what was plotted shows in the status bar (red when something is missing).
- **Marks**: to plot parameters found with different searches together, mark them: the checkbox in front of a
  parameter, `Space` (marks the selected ones, or unmarks them when all are marked), or the list's right-click
  menu (mark or unmark the selected or all shown, clear all marks). Marks stay when the search or the group
  changes; as in the TUI, they last until `must-gui` stops. The **Marked** list below the parameter list shows
  them all, also those outside the current search or group, in marking order (up to 6 rows, then it scrolls; drag
  the line above it for more, or fold it with ▾). Select one there to see its info; `Enter` or double-click plots
  the selected ones; its checkbox or `Space` unmarks. Its header has *Plot marked* (`Ctrl+M`) and *Clear* (asks
  first for more than 5 marks).
- **Time range**: type the start and end (UTC) and press Enter or *Apply*. The fields accept what the TUI's do:
  `2025-10-01 12:00`, `now-6h`, `yesterday`, `end-2d`, … *Ranges* offers the presets, the selected parameter's
  data (all of it, or the last hour, 6 hours, … up to its last sample, from MUST's metadata) and the recent ranges.
- **Pan and zoom** with the plot's toolbar (the arrows-cross and the magnifier). The new range goes into the
  time range fields, and what the fetched data doesn't cover is fetched again. The Y range you zoomed or panned to
  stays while the same parameters are plotted (*Points only*, a new time range); plotting other parameters or
  clearing the plot fits it to the data again. *Home* goes back to the plot as it was after the parameters were
  loaded (or after you set a time range yourself), whatever you zoomed, panned or typed since; the time range
  fields follow.
- **Y range**: *Y range…* sets the Y-axis to a range you type (prefilled with the range shown), once, as a zoom
  would: pan and zoom change it again, and the toolbar's *Back* returns to the view before. *Auto* in the same
  dialog fits the Y-axis to the data. Unlike the TUI's Y lock, it isn't kept for other parameters.
- **Stop** (or Esc) stops fetching; what arrived until then is plotted.
- **Plugins**: the button in the top left corner shows the active plugin (*No plugin* without one); its *Use
  plugin* switches to another installed plugin (or none) until `must-gui` stops, as
  `F10` does in the TUI; to use one by default, set `"plugin"` in the mission's configuration (see
  [Mission plugins](plugins.md)). The active plugin's commands are in the button's menu too, on their keys (see
  [Commands](plugins.md#commands)).
- **Save CSV…** (`Ctrl+S`): saves the plotted parameters' samples to a CSV file, as in the TUI (see
  [Working with the data](caveats.md#the-csv-files) for the file and how to read it): by default all
  samples fetched for the plot; ticked, each parameter's full data range, fetched from MUST again for the file
  (with a warning: it can take long; `Esc` stops it). *Browse…* picks the file; it asks before overwriting. It
  proposes the folder of the last file saved while `must-gui` runs, at first the current folder.
- **Help**: `F1` or the *Help* button: what this page says, the keys, and the active plugin's commands.
- `Ctrl+Q` quits.

## Not in the GUI yet

Refreshing the
MIB or the parameter catalog (both are refreshed by `must-tui`), and `--plot` at startup.
