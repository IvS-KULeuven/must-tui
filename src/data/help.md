# MUST TUI Help

A terminal UI for inspecting MUST link telemetry and housekeeping parameters.

## Searching

- **Filter mode** (default): narrows the parameter list to matches. The search text is a regular
  expression by default; untick **Regex** to switch to fuzzy matching instead.
- **Jump mode**: highlights the single best fuzzy match in the full, alphabetically sorted list
  instead of filtering it.
- When more than 500 parameters match, the list's last entry can be selected (Enter or click) to
  load all of them instead of just the first 500.

## Parameter List and Plot

- All times are **UTC**: the time range fields, `now`/`today`, the presets and the plot's time axis.

- Select a parameter (Enter or click) to load its MIB info, server metadata, and plot its data for
  the current time range.
- Multiple parameters can be plotted together; each new selection adds a trace without clearing
  previous ones.
- `Ctrl+T` plots every parameter in the list at once (the search result, or the whole group),
  except those already plotted, fetching up to 3 at the same time. Not in jump mode; more than 20
  asks first, more than 200 is refused.
- `Space` in the parameter list marks (✓) or unmarks the highlighted parameter; marks stay when the
  search or group changes. `Ctrl+Y` plots the marked parameters, in the order they were marked.
  In the list, `a` marks all parameters shown, `c` unmarks them, and `C` (Shift+C) removes all marks,
  also those not shown ("Clear marks" in the command palette, `Ctrl+P`, does the same).
- The **Marked** list below the parameter list shows every marked parameter, also those outside the
  current search or group, in the order they were marked; it appears with the first mark. In it,
  `Enter` picks the highlighted parameter as in the parameter list, `Space` unmarks it, and `C`
  removes all marks.
- **Your own groups**: `g` in the Marked list adds the marked parameters to one of your groups, or
  to a new one. They are first in the group selector, with a ★. With one of yours selected, `Delete`
  in the parameter list removes the highlighted parameter from it. "Mark parameters by name" in the
  command palette (`Ctrl+P`) marks the MIB names or mnemonics you paste, e.g. a list to make a
  group of; the palette also has "Add marked parameters to a group", and rename or delete for the
  selected group. Your groups are kept per mission (see the user guide).
- A parameter with many samples (e.g. over a long time range) takes a while to load; the line
  above the plot shows how many samples have arrived. `Escape` stops loading: what has arrived is
  plotted, with a warning that the data is incomplete. When the plotted parameters are fetched
  again for a new time range, `Escape` keeps the earlier data of those not yet fetched.
- The **Range…** button (or `F6`) picks a time range from a list: the last hour, 6 hours, 24 hours,
  3/7/30 days, today, yesterday, the selected parameter's first-to-last sample on MUST, the last
  hour/6 hours/…/30 days of that parameter's data (up to its last sample), or one of the 10 most
  recently used ranges. The app starts with the range you used last (the last day up to now
  the very first time).
- `Ctrl+S` (or "Save plotted data as CSV" in the command palette) saves the plotted parameters'
  samples to a CSV file, one row per sample: `time_utc,parameter,value` (UTC, ISO 8601). By default
  all samples fetched for the plot, also those outside the time range shown, at full resolution (the
  plot itself draws fewer points). Tick "Fetch the full data range from MUST instead" to fetch each
  parameter's whole data range (first to last sample) again for the file: that can take long,
  `Escape` stops it (what arrived is saved). It asks before overwriting a file. It proposes the
  folder of the last file saved while the app runs, at first the current folder.
- The Y-axis auto-scales by default. The **Y Range** button sets an explicit Min/Max, or goes back
  to auto-scaling; a locked range stays in effect until you choose Auto again.
- The plot marker style can be cycled through four options (Braille, Standard Definition, High
  Definition, Dot).
- Switch between the built-in terminal plot and an external Matplotlib window with the
  **Plot: TUI / Plot: Matplotlib** button (or its shortcut).

## Status Line

The line above the footer shows the data provider, connection state, the number of parameters
currently loaded, and how long ago the parameter cache was last refreshed.

## Log File

Warnings and errors, also those of a plugin, can't be shown in the terminal while must-tui runs.
They are kept in `~/.cache/must-tui/must-tui.log` (`$XDG_CACHE_HOME/must-tui/must-tui.log`).

## Keyboard Shortcuts

<!-- KEYBINDINGS -->

### In the plot

Click the plot (or Tab to it) first. The mouse wheel over the plot zooms too, in smaller steps.
Every pan/zoom shows at once; about 0.3 s after the last one, the plotted parameters are fetched
for the new range, unless their data for it was already loaded (e.g. when zooming in).

<!-- PLOT_KEYBINDINGS -->

<!-- PLUGIN_COMMANDS -->
