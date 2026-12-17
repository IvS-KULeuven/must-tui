# Caveats: working with the data

What to know before you use the numbers from must-tui or must-gui in an analysis, a report or a presentation:
where the values come from, what the plots leave out, and how to read the CSV files saved from the plot.

## Times are UTC

Every time in must-tui is UTC, whatever your computer's time zone: the time range fields, `now` and `today`,
the plot's time axis, and the times in a saved CSV file. MUST reads the requested range as UTC too.

The times carry no time zone marker (no `Z`, no `+00:00`). Tell your analysis tool that they are UTC (see
[below](#reading-a-csv-file)), or they may be taken as local time and shift by your UTC offset.

## What the values are

must-tui plots and saves the `value` field of each sample, as MUST returns it; it doesn't calibrate anything
itself. For one PLATO parameter (`DCUA1823`, ICU_TERM_1) this was checked against a real MUST response: its
`value` was already in engineering units (°C), and MUST's `calibratedValue` was "N/A". Other parameters, in
particular status parameters with text values, have not been checked: verify a parameter you rely on, e.g.
against its MIB calibration.

The unit is not part of the data: look it up in the MIB (the `unit` field in the parameter info panel).

## Incomplete data

A fetch can be incomplete; must-tui then says so in a warning:

- **Stopped**: you pressed `Escape` while the data was loading. What arrived until then is plotted (or saved).
- **MUST's page limit**: must-tui fetches up to 1,000 pages of 5,000 samples, 5,000,000 samples per parameter;
  a parameter with more samples in the time range is cut off there.

A gap in a plotted series is a gap in MUST's data, unless such a warning said otherwise.

## The TUI plot is downsampled

The terminal plot draws at most 1,000 points per parameter in view: for each of 1,000 time buckets, the lowest
and highest sample, so spikes and dips stay visible, but the shape between them is simplified. Zooming in draws
more detail. The Matplotlib window, the GUI's plot and the saved CSV files have every sample.

## The CSV files

`Ctrl+S` in the TUI (see [Saving the plotted data as CSV](usage.md#saving-the-plotted-data-as-csv)) and *Save
CSV…* in the GUI write the same file:

```text
time_utc,parameter,value
2026-12-14T08:00:00.000,DCUA1823,24.0
2026-12-14T08:00:16.000,DCUA1823,24.1
2026-12-14T08:00:32.000,DCUA1823,24.1
2026-12-14T08:00:05.000,CFBA1687,-65.5
2026-12-14T08:00:37.000,CFBA1687,-65.4
```

(made-up values, the real layout)

- **One header line, then one row per sample**, no comment lines or other metadata.
- **`time_utc`**: the sample time, ISO 8601 with milliseconds, UTC without a zone marker.
- **`parameter`**: the parameter's MIB name, as in the parameter list. A plugin's derived parameter has its own
  name.
- **`value`**: the sample value (see [What the values are](#what-the-values-are)), a number as MUST gave it, or
  text for a parameter with text values.
- **Order**: all rows of one parameter, then the next, in plot order; within a parameter, by time.
- **Each parameter has its own timestamps.** Parameters are rarely sampled at the same moments, which is why the
  file has a row per sample rather than a column per parameter: columns would be mostly empty.
- **Duplicates**: a sample that is in the plot twice (same time and value, e.g. from two overlapping fetches) is
  written once; two different values at the same time are both kept.
- **What isn't in the file**: a parameter without data, or whose fetch failed, is left out; an incomplete fetch is
  saved as far as it got. The message after saving lists both; the file itself doesn't mark them.

### Reading a CSV file

With [pandas](https://pandas.pydata.org/):

```python
import pandas as pd

df = pd.read_csv("plot.csv", parse_dates=["time_utc"])
df["time_utc"] = df["time_utc"].dt.tz_localize("UTC")  # the times are UTC: say so
```

`df` then has the columns `time_utc` (datetime, UTC), `parameter` (text) and `value` (float, when every value in
the file is a number).

One parameter as a time series:

```python
icu = df[df.parameter == "DCUA1823"].set_index("time_utc")["value"]
```

With [polars](https://pola.rs/): `pl.read_csv("plot.csv", try_parse_dates=True)` reads `time_utc` as a datetime
without a time zone; add it with `.with_columns(pl.col("time_utc").dt.replace_time_zone("UTC"))`.

### Comparing parameters

A column per parameter, as a direct pivot, is mostly empty (NaN), since the timestamps differ:

```python
wide = df.pivot_table(index="time_utc", columns="parameter", values="value")
```

To compare parameters, put them on a common time base first. Either average them in fixed time bins:

```python
per_minute = wide.resample("1min").mean()
```

```text
parameter                  CFBA1687  DCUA1823
time_utc
2026-12-14 08:00:00+00:00    -65.45    24.125
2026-12-14 08:01:00+00:00    -65.60    24.300
```

or pair each sample of one parameter with the nearest sample of another, within a tolerance:

```python
a = df[df.parameter == "DCUA1823"].sort_values("time_utc")
b = df[df.parameter == "CFBA1687"].sort_values("time_utc")
pairs = pd.merge_asof(a, b, on="time_utc", direction="nearest",
                      tolerance=pd.Timedelta("20s"), suffixes=("_icu", "_ccd"))
```

Choose the bin size or the tolerance from the parameters' sampling periods: too large, and samples far apart in
time are combined.

### Pitfalls

- **Local time**: without `tz_localize("UTC")`, pandas gives times without a zone; combined with data in local
  time, they are off by your UTC offset.
- **Text values**: if one parameter in the file has text values (e.g. a status), the whole `value` column is read
  as text. Convert per parameter with `pd.to_numeric(df.value, errors="coerce")`, or leave the text parameters
  out first.
- **Excel** may not recognise `2026-12-14T08:00:00.000` as a date, and with a comma as decimal separator (as in
  Belgium) it can misread `24.1`. Import with Data → From Text/CSV and "." as the decimal separator, or use
  pandas.
- **Missing parameters and gaps**: check the message shown after saving (see above).
