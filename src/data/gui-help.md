# MUST GUI

Search the parameters MUST knows, look at their MIB fields and MUST metadata, and plot them over a time range.
All times are UTC.

## Finding a parameter

- Type in the **search field** (`Ctrl+F`). With **Regex** ticked, it is a regular expression, matched against the
  name and the descriptions (case-insensitive): `DCUA1823`, `T_CCD_VAL$`, `^FC1_.*_T_`. The list shows every match;
  below it, how many.
- With **Regex** unticked, the search is fuzzy: it ranks instead of filtering, and the list shows the best 100
  matches, best first ("best 100 of …" below the list). A pattern like `T_CCD_VAL$` needs Regex ticked.
- An invalid regular expression (often a half-typed one) is shown in red below the list; the list keeps the previous
  matches.
- With a plugin that defines **parameter groups**, the selector next to the plugin button limits the list (and the
  search) to one group. Your own groups (★) come first; see below.

## Parameter info

The panel below the list shows the selected parameter's fields from the MIB at once, and its metadata from MUST
(data type, first and last sample, …) once the selection stays on it for a moment. When it is plotted, also how
many samples are plotted.

**F9**, or a click on the MIB in the status bar (bottom right), shows the MIB itself: its sources, files and
versions, how many entries each has, and which source overrides which.

## Plotting

- **Enter** or **double-click** plots the selected parameters; Ctrl-click and Shift-click select several (or use
  **Plot selected**). A parameter already plotted isn't fetched again. More than 20 at once asks first; more than
  200 is refused.
- What was plotted, and what is missing (no data, no response, only partial data), is summed up in the status bar,
  in red when something is missing.
- **Stop** (or `Esc`) stops fetching; what arrived until then is plotted.
- **Points only** draws the samples without lines; **Clear plot** removes everything.
- **Save CSV…** (`Ctrl+S`) saves the plotted parameters' samples to a CSV file, one row per sample:
  `time_utc,parameter,value` (UTC, ISO 8601). By default all samples fetched for the plot, also those outside
  the time range shown. Tick "Fetch the full data range of each parameter from MUST instead" to fetch each
  parameter's whole data range (first to last sample) for the file: that can take long, `Esc` stops it (what
  arrived is saved). It asks before overwriting a file. It proposes the folder of the last file saved while
  must-gui runs, at first the current folder.

## Marks

To plot parameters found with different searches together, mark them: click the checkbox in front of a parameter,
press `Space` (marks the selected parameters, or unmarks them when all of them are marked), or use the list's
right-click menu (mark or unmark the selected or all shown parameters, clear all marks). Marks stay when the search
or the group changes, until you clear them or must-gui stops.

The **Marked** list below the parameter list shows every marked parameter, also those outside the current search
or group, in the order they were marked; it appears with the first mark. In it, as in the parameter list: select
one to see its info, `Enter` or double-click plots the selected ones, its checkbox or `Space` unmarks (right-click
for more). Its header has **Plot marked** (`Ctrl+M`, plots them all), **Clear** (unmarks all; asks first for more
than 5) and ▾ to fold the list to that line. Drag the line between the two lists to make it taller.

## Your own groups

Make groups of your own from the marked parameters: **Add to group…** in the Marked list's header (or *Groups →
Add marked to group…*) adds them to one of your groups, or to a new one. To make a group from a list of names,
*Groups → Mark by name…* marks the MIB names (`CNAA0970`) or mnemonics (`NC01_PRT1`) you paste; check them in the
Marked list, then add them. Your groups are first in the group selector, with a ★. With one of yours selected, the
*Groups* button can rename or delete it, and the list's right-click menu removes the selected parameters from it.
They are kept per mission, also for must-tui (it shows the same groups).

## Time range

- Type the **Start** and **End** and press Enter or **Apply**. Besides `2025-10-01 12:00` the fields accept
  `now`, `today`, `yesterday`, with an offset (`now-6h`, `yesterday+2h`, `-3d`), and `start`/`end` for the other
  field's time (`end-6h`).
- **Ranges** offers presets (the last hour, 6 hours, 24 hours, … up to now), the selected parameter's data (all
  of it, or the last hour, 6 hours, … up to its last sample), and the recent ranges (shared with must-tui).
- The plotted parameters are fetched again for the new range, unless the data already covers it.

## The plot

The toolbar above the plot is Matplotlib's: **pan** (the arrows-cross) and **zoom** (the magnifier) with the mouse,
**home**, **back** and **forward** through the views, and **save** the figure. After panning or zooming, the new
range goes into the time range fields, and what the fetched data doesn't cover is fetched. The Y range you zoomed
or panned to stays while the same parameters are plotted (Points only, a new time range); plotting other
parameters or clearing the plot fits it to the data again. **home** goes back to the plot as it was after the
parameters were loaded (or after you set a time range yourself); the time range fields follow.

**Y range…** sets the Y-axis to a range you type (prefilled with the range shown), once, as a zoom would: pan and
zoom change it again, and **back** returns to the view before. **Auto** in the same dialog fits the Y-axis to the
data.

## Plugins

The button in the top left corner shows the active plugin. *Use plugin* switches to another installed plugin (or
none) until must-gui stops; set `plugin` in the mission's configuration to use one by default. The active plugin's
commands are in the same menu.

<!-- PLUGIN_COMMANDS -->

## Keys

<!-- KEYS -->

must-gui logs to `~/.cache/must-tui/must-tui.log` (under `$XDG_CACHE_HOME` when that is set).
