# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [0.8.1] - 2026-12-18

### Added

- F9 shows where a plugin's MIB source type found the MIB ("Fetched from", e.g. the zip that the PLATO plugin's
  `pcot-cal:` picked), also when the cached copy is used. A plugin's fetcher returns it as the optional `location`.

### Changed

- A MIB that a plugin's source type delivers may be a `.zip` or `.tar[.gz]` archive also when the source has no
  such suffix (e.g. `pcot-cal:`): an archive is recognised by its content.
- When a MIB source like `pcot_cal:` isn't found as a file, the warning names the known source types: it may be a
  mistyped one (a source type can't contain `_`).
- F9 labels the cached copy of a downloaded MIB "Cached copy" (was "File").

### Removed

- The `pcot` extra (plato-pcot-scripts): that package depends on must-tui, not the other way round. Install it next
  to must-tui for the PLATO plugin, e.g. `uv run --with-editable ../must-tui must-gui` in a plato-pcot-scripts
  checkout.

## [0.8.0] - 2026-12-18

### Added

- Your own parameter groups, in the TUI and the GUI: add the marked parameters to a new or existing group (`g` in
  the TUI's Marked list or "Add marked parameters to a group" in the command palette; *Add to group…* in the GUI).
  They come first in the group selector (★), next to a plugin's groups, and also work without a plugin. Remove
  parameters from them, rename or delete them (TUI: `Delete` in the list and the palette; GUI: the list's
  right-click menu and the *Groups* button). Kept per mission, by MIB name, in
  `~/.local/share/must-tui/<mission>/groups.json` (`$XDG_DATA_HOME`); must-tui and must-gui share them.
- "Mark parameters by name" (TUI: command palette; GUI: *Groups → Mark by name…*) marks a pasted list of MIB names
  or mnemonics (PCF_DESCR), e.g. to make a group of; it reports names not found and mnemonics of several parameters.
- A **Marked** list below the parameter list, in the TUI and the GUI, shows every marked parameter (also outside
  the current search or group), in marking order. Pick or plot from it, or unmark there (TUI: Enter, Space, `C`;
  GUI: as in the parameter list, with *Plot marked*, *Add to group…* and *Clear*, which asks first above 5 marks).
- Save the plotted data as CSV: `Ctrl+S` in the TUI (also in the command palette), *Save CSV…* (`Ctrl+S`) in the
  GUI. One row per sample (`time_utc,parameter,value`, UTC): by default all samples fetched for the plot, at full
  resolution; optionally each parameter's full data range on MUST, fetched again for the file (with a warning;
  `Escape` stops it). The next save proposes the same folder, until the app stops.
- GUI: `F9`, or a click on the MIB in the status bar, shows the MIB info, as `F9` does in the TUI: the sources,
  files and versions, and which source overrides which.
- A documentation page, "Working with the data", explains the CSV files and how to read them for analysis (pandas,
  polars), and what to know about the values: UTC, units, incomplete data, the downsampled TUI plot.

### Changed

- TUI: the Marked list replaces the "N marked" count on the parameter list's border; GUI: it replaces the "N marked"
  label below the list, whose tooltip was the only way to see the marked parameters.
- A plugin command can no longer use `Ctrl+S` (both front-ends) or `F9` (GUI; the TUI already reserved it).
- Plugins: `CommandContext.groups` now also holds the user's own groups, before the plugin's.

## [0.7.0] - 2026-12-16

### Added

- `must-gui`, a Qt window to search and plot the parameters (with the `gui` extra:
  `pip install 'must-tui[gui]'`). Same configuration, MIB, plugins and recent time ranges as the TUI; pan and zoom
  with the Matplotlib toolbar fetch what the plotted data doesn't cover. See the "Using the GUI" page, also for
  what it can't do yet.
  - It shows the selected parameter's MIB fields and its metadata from MUST (requested once the selection stays on
    it), and offers its data range (all of it, or the last hour, 6 hours, … up to its last sample) in the *Ranges*
    menu.
  - A plugin button (top left) switches to another installed plugin (or none) for the session, as `F10` in the TUI,
    and runs the active plugin's commands (also on their keys); the same commands as in the TUI.
  - Marks: a checkbox per parameter, `Space`, or the list's right-click menu; *Plot marked* (`Ctrl+M`) plots
    parameters found with different searches together.
  - *Y range…* sets the plot's Y-axis once to a typed range (pan and zoom change it again; *Auto* fits the data).
    A Y range zoomed to stays when the same parameters are redrawn (*Points only*, a new time range), and *Home*
    goes back to the plot as it was after loading the parameters.
  - `F1` (or *Help*) shows its help, with its keys and the active plugin's commands.
  - The search says which mode it is in: fuzzy matching (Regex unticked) ranks and shows the best 100 ("best 100
    of …"), it doesn't filter; an invalid regular expression is shown in red.
- Missions: must-tui is no longer tied to PLATO. The config file can describe several missions in a `missions`
  section, each with its own MUST link data provider and, optionally, its own `base_url`/`username`/`password`.
  - `--mission NAME` (or `MUST_TUI_MISSION`, or `default_mission` in the config) chooses the mission;
    `MUST_TUI_DATA_PROVIDER` overrides its data provider. The status bar shows the data provider in use.
  - Each mission remembers its own recent time ranges (`~/.cache/must-tui/<mission>/time_ranges.json`).
  - `must-tui --init-config` creates the config file by asking for the MUST link URL, credentials, the mission and
    its MIB source; started in a terminal without a config file (and without `MUST_LINK_BASE_URL`), must-tui offers
    to do this.
- Mission plugins: a mission can name a plugin (`"plugin": "<name>"` in the config, or `MUST_TUI_PLUGIN`), a package
  that registers in the `must_tui.plugins` entry-point group. See the new "Mission plugins" page. A plugin can:
  - add MIB source types, and set the parameter descriptions in the parameter list;
  - define parameter groups (`parameter_groups` hook): a selector next to the search field then limits the
    parameter list, and the search, to one group;
  - add derived parameters (`derived_parameters` hook), computed from MUST parameters: they are in the parameter
    list as `NAME [derived: …]`, and are fetched (their inputs), plotted, reloaded and stopped (`Escape`) like the
    others;
  - add commands (`commands` hook): in the command palette (`Ctrl+P`) and the help (`F1`), optionally on a key
    (Ctrl+letter or a function key that must-tui doesn't use).
- `must-tui --list-plugins` lists the installed plugins; `F10` shows them in the app and switches to another plugin
  (or none) for the rest of the session, without changing the config file. A plugin that isn't installed or fails
  shows a warning; must-tui then works as without it. The status bar shows the plugin.
- A built-in, optional plugin, `generic` (`MUST_TUI_PLUGIN=generic`), groups the parameters by PCF category,
  nature and subsystem, for any mission with a MIB. Its commands: `Ctrl+G` shows the subsystem group of the
  selected parameter, and "Parameter group summary" lists the groups.
- Each mission can name where its MIB comes from (`mib.source` in the config, or `MUST_TUI_MIB_SOURCE`): a local
  `pcf.dat`, its directory, or a `.tar.gz`/`.zip` with one, or an `http(s)://` URL of any of these.
  - A downloaded MIB is cached per mission and refreshed after `mib.max_age_hours` (default 24) in the background;
    if that fails, the cached copy stays in use with a warning.
  - `mib` can be a list of sources, merged in order (the last one wins for a parameter in several), e.g. a newer,
    partial MIB on top of an older one. `MUST_TUI_MIB_SOURCE` takes `;`-separated sources.
  - `F5` and `Ctrl+R` also fetch the MIB again. The status bar shows the number of PCF entries and where they came
    from.
  - `F9` shows the MIB info: per source its file, date, version (from `vdf.dat`), number of entries, and which
    entries it overrides or are overridden by a later source.
- Plot at startup: `must-tui --plot PATTERN` plots every parameter the regular expression matches (as the search
  box does; `--plot` can be repeated), `--start`/`--end` set the time range (as in the time range fields, e.g.
  `now-7d`, `end-6h`), and `--backend matplotlib` opens the Matplotlib window.
- Several parameters can be marked in the parameter list: `Space` marks or unmarks the highlighted one (✓, the
  list's border counts them), and the marks stay when the search or group changes. `Ctrl+Y` ("Plot marked
  parameters") plots them. In the list, `a` marks all parameters shown, `c` unmarks them, and `C` removes all
  marks ("Clear marks" in the command palette too).
- `Ctrl+T` ("Plot all matches", also in the command palette) plots every parameter in the parameter list at once:
  the search result, or the whole parameter group. Parameters already plotted are skipped; more than 20 asks
  first, more than 200 is refused. Not in jump mode. A plugin command can no longer use `Ctrl+T`.
- `Escape` stops loading plot data that takes long (e.g. a parameter over a long time range): the samples that
  arrived are plotted, with a warning that the data is incomplete. A line above the plot shows the progress
  (samples so far). When fetching the plotted parameters again for a new time range, `Escape` keeps the earlier
  data of the parameters not fetched yet.
- The Matplotlib legend shows each parameter's MIB description (PCF_DESCR) after its name, e.g.
  `CFBA1687 – FC2_1_T_CCD_VAL`; a derived parameter shows its own description.
- must-tui logs to `~/.cache/must-tui/must-tui.log` (`$XDG_CACHE_HOME`), INFO and above, owner-only, rotating at
  1 MB: log messages on the terminal are drawn over by the TUI, so a plugin's warnings and errors were not visible.

### Changed

- Several parameters are now fetched from MUST at the same time (up to 3), for "Plot all matches" and when the
  plotted parameters are fetched again for a new time range; the plot is redrawn once, at the end. One parameter
  failing no longer stops the others.
- The config file is now looked up in `$XDG_CONFIG_HOME/must-tui/` (default `~/.config/must-tui/`, as before).
- An invalid config file, or a mission that can't be chosen, stops must-tui with a message instead of a traceback.
- An empty `MUST_LINK_*` environment variable no longer overrides the value from the config file.
- The group selector is as wide as its widest group name with its count (at most 50 columns), so names no longer
  take two lines in its dropdown.

### Deprecated

- A config file without `missions` still uses data provider `PLATO` (or its top-level `data_provider`); this will
  go in a next release.

### Removed

- must-tui no longer bundles a PLATO `pcf.dat`: it was an old MIB of unknown origin and version, with wrong
  parameters. Without a configured `mib` there is no MIB (no parameter info, only MUST's descriptions); set `mib` to
  your mission's MIB. A `bundled` source in the config now gives a warning.

### Fixed

- The metadata panel showed the first record MUST returned, which could be another data provider's parameter of
  the same name; it now shows the mission's own.
- A unit given as `NULL` in the MIB (e.g. PLATO's MIB 5.2) is shown as no unit.

## [0.6.0] - 2026-12-03

### Added

- Pan and zoom the time range from the plot: with the plot focused (click it), `←`/`→` move the range by half its
  duration, `+`/`-` zoom in/out by a factor 2, `0` goes to the selected parameter's data range, and the mouse wheel
  zooms in smaller steps. The plot follows at once; the data is fetched once the keys pause, and not at all when it
  was already loaded (zooming in now shows the samples at full detail instead of the earlier downsampled view).
- `F8` mutes informational notifications (e.g. "Reloading…"/"Reloaded…"), for a live demo; warnings and errors
  still show. Muting also clears the notifications on screen; the header shows "notifications muted" while it's on.
- With the plot focused, `Ctrl` takes smaller steps: `Ctrl+←/→` pan by a quarter of the range, `Ctrl+↑/↓` zoom
  in/out by a quarter.
- A reload after a time range change (also pan/zoom) shows one notification with its result; "Reloading…" is only
  shown first when the fetch takes longer than a second.
- The plot has a border that lights up while it has focus (its pan/zoom keys work then), like the parameter list.
- `F7` switches the plot between lines connecting the samples and the samples only (points, no lines), in both the
  TUI and the Matplotlib plot. The header shows "points only" while it's on.
- The time range fields accept `start` and `end` (the current range's start and end) with an optional offset,
  e.g. `end-6h` in the start field for the 6 hours up to the current end, or `start+90m` in the end field. An
  expression on the other end keeps that end fixed, even with Lock on.
- A **Range…** button (also `F6`) opens a list of time ranges to pick from: the last hour, 6 hours, 24 hours,
  3, 7 and 30 days, today, yesterday, the selected parameter's data range on MUST, the last hour, 6 hours, …,
  30 days of that parameter's data (ending at its last sample instead of now), and the 10 most recently used
  ranges. It replaces the **Data Range** button, whose function is now the "Parameter data range" entry.

### Changed

- must-tui now works in UTC everywhere, whatever the computer's timezone: the time range fields, `now`, `today`,
  `yesterday`, `tomorrow`, the presets and the startup range, and the sample timestamps, also those returned by
  the Python helpers such as `get_parameter_series()` (previously local time).
- The app now starts with the time range used last, instead of a fixed 2 to 5 December 2025. The first time, it
  starts with the last day up to now. Recent ranges are saved in `time_ranges.json` in the cache directory.

### Fixed

- Fixed: after a failed login, answering the Abort/Ignore dialog with Ignore logged an error ("Task exception was
  never retrieved", `NoActiveWorker`) and skipped the rest of startup. Startup now completes normally.
- Fixed: the plot's time axis and the plotted samples were shifted by the computer's UTC offset (e.g. two hours
  in Belgian summer time). The TUI plot labelled a 12:00–13:00 range as 14:00–15:00, and the samples were drawn
  outside the selected range, so a short range could look empty.

## [0.5.0] - 2026-10-12

### Added

- `Ctrl+Z` maximizes the plot and its controls (Clear Plot, Plot: TUI/Matplotlib, Data Range, the time range fields), hiding the header, footer, search box, parameter list and info panels; press again to restore.
- A spinner now covers the plot while fetching data for a selection or a time range change, so it's clear the app is working rather than stuck — this can take a while for a parameter with many samples in the selected range.
- The Parameter Metadata panel shows `plotted-samples`, the number of data points fetched for the current plot.
- When the parameter list has more than 500 matches, its truncation hint is now selectable: pressing Enter on it (or clicking it) loads every match instead of only the first 500.
- A spinner now covers the parameter list while a search is in progress, so it's clear the app is working rather than stuck — without it, the debounce plus the regex/fuzzy match itself (small but not instant) could look like typing had no effect.
- A status line above the footer shows the data provider, connection state, the number of parameters currently loaded, and how long ago the parameter cache was last refreshed.
- `F1` opens an in-app Help screen (usage notes and the full keyboard shortcut reference), scrollable, closed with the Close button or Escape. The shortcut table is generated from the app's own key bindings, so it can't drift out of sync with them.
- A **Y Range** button next to **Data Range** opens a small dialog to set an explicit Y-axis minimum and maximum, or go back to auto-scaling. A locked range stays in effect across new parameter selections, time range reloads, and clearing the plot, for both the TUI and Matplotlib backends, until Auto is chosen again.

### Changed

- **All keyboard shortcuts are now a `Ctrl`-combo or a function key; none are bare letters any more.** Previously, `c`, `p`, `r`, `d` and `m` only worked while the search box did not have focus (a focused text field takes plain letters as typed input first) and would appear in or vanish from the footer depending on focus. `p` → `F2` (toggle plot backend), `r` → `F5` (soft-refresh the parameter cache), `d` → `F4` (toggle light/dark mode), `m` → `F3` (cycle marker style); `c` (Clear Plot) is replaced by `Ctrl+L` with no bare-letter alias. `Ctrl+Q`, `Ctrl+Z`, `Ctrl+J` and `Ctrl+R` are unchanged. The footer shows only `F1`, `Ctrl+Q`, `Ctrl+L` and `Ctrl+Z`; the rest work the same as before but are left off the footer to keep it short — press `F1` for the complete list.
- Fetching parameter data for the TUI (both selecting a parameter and reloading on a time range change) now uses MUST link's paginated endpoint (5000 samples per request) instead of one unpaginated request for the whole range, matching how the REPL helper (`get_parameter_series_async`) already worked. The paginated endpoint is the one MUST link's REST API documents `limit`/`cursor` on; the plain endpoint has no such parameter, so it no longer receives a (previously meaningless) `limit=1000`.
- The internal safety limit on how many pages a paginated fetch follows is raised from 20 (20,000 samples) to 1000 (5,000,000 samples at the new page size), and reaching it now shows a warning naming the affected parameter(s) and the sample count actually loaded, instead of silently returning incomplete data.

### Fixed

- Fetching paginated parameter data reuses one connection for every page of a fetch, instead of opening a new one (a fresh TCP+TLS handshake) per page. This had made a multi-page fetch considerably slower than the single unpaginated request it replaced.
- The Matplotlib plot's title no longer shows raw ANSI color codes (e.g. after switching to that backend, or after a time range change). It was picking up the TUI plot's title as-is, which is colored per parameter to make up for not having a real legend there — the Matplotlib window has a real legend and now gets the plain title.
- The plot title now lists every currently plotted parameter (`Parameter: X` for one, `Parameters: X, Y, …` for several) instead of only the most recently selected one. This applies to both the TUI and Matplotlib plots. In the TUI plot, each name in the title is colored to match its trace — a real legend there can crash plotext (the terminal plotting library) in some situations, so this is used instead.
- An anchored regex search (e.g. `^NC01_FRAME`) now matches the description shown in brackets in the parameter list. It previously could never match there: the label is `"MIBNAME [description]"`, so `^` on the combined label only ever matched at the MIB name's position, not the bracket's — the description is now its own, separately-anchorable search field.
- Plotting a second parameter with a very different value range no longer clips the first one out of view in the Matplotlib backend. Each new selection used to set the Y-axis to just that one parameter's range (±1); the TUI plot never actually showed this (it was silently reset on every redraw), but Matplotlib applied it as-is. Auto mode now behaves the same, correctly, on both backends: the Y-axis fits everything currently plotted.

## [0.4.0] - 2026-10-12

### Changed

- The parameter list shows at most 500 entries, with a final entry saying how many more matches were left out. Refilling the list with all ~70,000 parameters took seconds on startup, on clearing the search, and on broad searches such as a single letter.
- Jump mode (`Ctrl+J`) shows a window of up to 500 parameters around the best match instead of the full list.
- At startup, the parameter catalog is only re-downloaded from the server when the local cache is missing or older than one day (previously on every launch). Press `r` to refresh it manually.
- Loading the parameter catalog from the SQLite cache and storing a refreshed catalog in it now run in a worker thread instead of on the UI event loop.
- The terminal plot draws at most 1000 points per trace, keeping the minimum and maximum of each time bucket so spikes remain visible. Redrawing previously cost about 100 ms per plotted trace (3 days of data), which made the app slower with every selected parameter. The Matplotlib backend still receives the full data.
- Selecting a parameter fetches its metadata and data in background workers, so keyboard input no longer waits for the MUST server. A new selection cancels a fetch that is still running.
- With the Matplotlib backend, each selection sends the plot state to the Matplotlib process once instead of four times.
- Searching the parameter list waits until typing pauses for 0.15 s and then runs on a worker thread, so keystrokes show up immediately instead of waiting for the previous key's search (previously 0.5 s in regex mode and 1.2–1.7 s in fuzzy and jump mode on the ~70,000-parameter catalog). Results are the same as before. Toggling jump mode (`Ctrl+J`) now re-runs the search for the current text.
- An invalid regular expression in the search box now keeps the current list instead of emptying it.
- The date-time range picker (`textual-timepiece`) is replaced by two plain start/end fields and a **Lock** checkbox. Type `YYYY-MM-DD`, `YYYY-MM-DD HH:MM`, `YYYY-MM-DD HH:MM:SS` or `now`; a field is applied when you press Enter or leave it. Invalid dates and a start that is not before the end are marked in red, explained in a notification, and leave the range unchanged. **Lock** keeps the duration fixed when one end is changed. This removes the old picker's problems: months 03–09 could not be typed, Backspace on the month edited the year, impossible dates such as 2025-11-31 were silently ignored, and every keystroke that formed a valid date already changed the range.
- Changing the time range now fetches the plotted parameters again for the new range (previously only the x-axis moved, leaving parts of the range without data). Notifications report the reload and any parameter without data in the new range, which is removed from the plot.
- `Escape` leaves a focused time range field, committing a pending valid edit first, like pressing `Tab` does.
- A **Data Range** button sets the time range to the selected parameter's first and last sample, as reported by MUST.
- The time range fields accept relative date-times: `now`, `today`, `yesterday`, `tomorrow`, and any of those with a signed offset such as `now-6h`, `tomorrow+1d` or a bare `-2h30m` (relative to `now`), using `w`/`d`/`h`/`m`/`s` units.
- `↑`/`↓` step the date-time component (year, month, day, hour, minute, second) under the cursor in a time range field, up or down by one, without applying the field. A relative expression is resolved to an absolute date-time first. Day/month stepping clamps to the last valid day of the month; stepping past year 1000 or 9999 does nothing.

### Fixed

- The terminal plot keeps showing the selected time range on its x-axis. Every redraw (a new trace, a marker change) used to reset the axis to the span of the data.
- Plotting the first parameter of a session no longer fails with `Date Form should be: %d/%m/%Y`. plotext's date format was only set when redrawing an existing plot, so the very first `set_xlimits()` call crashed (caught and shown as a warning dialog).
- MUST link requests now time out when connecting or waiting for data takes longer than 30 seconds (previously aiohttp's default of 5 minutes in total, during which the TUI appeared to hang). There is no limit on the total duration, so large transfers still complete. This applies to the REPL helpers too. In the TUI, a request that gets no response is reported in a warning dialog instead of failing silently.
- A login or request timeout is now handled and logged instead of raising an uncaught `TimeoutError`.
- The Parameter Format Code from the PCF is now stored under the key `pfc` (was `pcf`), so the TUI's ParameterInfo panel shows its value instead of `N/A`. In `search_parameters()` results the field is now `pcf_pfc` (was `pcf_pcf`).
- The Clear Plot, Plot: TUI/Matplotlib and Data Range buttons no longer reverse-highlight their label text when focused (Textual's default style). The whole button now gets the already-present subtle background tint instead.
- Closing the Matplotlib plot window now reverts the app to the TUI plot and updates the button label, instead of leaving the app thinking the Matplotlib backend is still active. Checked twice a second while that backend is selected.

## [0.3.7] - 2026-06-30

### Added

- `search_parameters()` and `search_parameters_async()` REPL helpers that search parameters by name, MUST description, or PCF `description_2` and return a list of `NavigableDict` records. Each record merges all MUST server metadata fields (snake_case keys, e.g. `first_sample`) with PCF/MIB fields (prefixed with `pcf_`, e.g. `pcf_description_2`). Results are directly compatible with `pd.DataFrame(result)`.
- `viz` optional dependency group (`uv sync --extra viz`) adding Plotly for richer visualisation workflows.

### Fixed

- `DateTimeRangePicker` changes in the TUI now correctly persist to `MUSTApp.time_range`, so downstream code and the Matplotlib backend both see the updated time range.

## [0.3.6] - 2026-06-10

### Changed

- `get_parameter_names` (and its async counterpart) now also searches the PCF `description_2` field from the bundled MIB, matching the search behaviour of the TUI.
- `get_parameter_names` now returns the MIB description instead of an empty string when the MUST description is absent or merely repeats the parameter name.

## [0.3.5] - 2026-06-10

### Added

- Optional `--config` command-line argument to specify a custom configuration file path.

### Fixed

- `ErrorDialog` enhanced with a `quit_on_ok` option to allow quitting the app on fatal errors.
- Added `clear_plot` action to `MUSTApp` for explicitly clearing the plot view.
- Improved descriptions for telemetry parameter metadata fields (`categ`, `natur`) in documentation.
- Clarified calibration category and nature-of-parameter descriptions in the usage guide.

### Documentation

- Enhanced documentation with environment variable configuration and a comprehensive usage guide.

## [0.3.4] - 2026-06-08

### Changed

- Refactored search functionality: improved description handling and fuzzy/regex matching in `MUSTApp`.

### Documentation

- Updated user guide to include async helper usage in Jupyter notebooks.

## [0.3.3] - 2026-06-05

### Fixed

- Corrected async handling in `must.py` to ensure sync wrappers behave correctly when called from both notebooks and scripts.

### Tests

- Added tests for async wrapper behavior in `must.py`.

## [0.3.2] - 2026-06-05

### Added

- Python REPL helper functions for parameter retrieval (e.g. for use in Jupyter notebooks).
- Documentation for REPL helpers and parameter access patterns.

## [0.3.1] - 2026-06-05

### Added

- `LoadingScreen` displayed during application initialization.
- Status update messages during the login and bootstrap process.

[Unreleased]: https://github.com/IvS-KULeuven/must-tui/compare/v0.8.1...HEAD
[0.8.1]: https://github.com/IvS-KULeuven/must-tui/compare/v0.8.0...v0.8.1
[0.8.0]: https://github.com/IvS-KULeuven/must-tui/compare/v0.7.0...v0.8.0
[0.7.0]: https://github.com/IvS-KULeuven/must-tui/compare/v0.6.0...v0.7.0
[0.6.0]: https://github.com/IvS-KULeuven/must-tui/compare/v0.5.0...v0.6.0
[0.5.0]: https://github.com/IvS-KULeuven/must-tui/compare/v0.4.0...v0.5.0
[0.4.0]: https://github.com/IvS-KULeuven/must-tui/compare/3132275ad4de346ff4b6a4928087a732cd1ac4e4...v0.4.0
[0.3.7]: https://github.com/IvS-KULeuven/must-tui/compare/v0.3.6...3132275ad4de346ff4b6a4928087a732cd1ac4e4
[0.3.6]: https://github.com/IvS-KULeuven/must-tui/compare/v0.3.5...v0.3.6
[0.3.5]: https://github.com/IvS-KULeuven/must-tui/compare/v0.3.4...v0.3.5
[0.3.4]: https://github.com/IvS-KULeuven/must-tui/compare/v0.3.3...v0.3.4
[0.3.3]: https://github.com/IvS-KULeuven/must-tui/compare/v0.3.2...v0.3.3
[0.3.2]: https://github.com/IvS-KULeuven/must-tui/compare/v0.3.1...v0.3.2
[0.3.1]: https://github.com/IvS-KULeuven/must-tui/compare/v0.3.0...v0.3.1
