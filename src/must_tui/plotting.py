"""Plot helpers shared by every plot front-end: titles, legend entries, and reducing a series to fewer points.

No UI code here; the TUI plot (`must_app.TimeRangePlotter`) and the Matplotlib window use these, and so can others.
"""

from __future__ import annotations

import datetime
import math

MAX_PLOT_POINTS = 1000
"""Maximum number of points per series drawn in the terminal plot. Rendering cost grows with the number of points."""


def plot_title(labels: list[str]) -> str:
    """The plot title for the given plotted parameter labels (in plot order, possibly with repeats)."""

    unique = list(dict.fromkeys(labels))
    if not unique:
        return "Parameter Data Plot"
    if len(unique) == 1:
        return f"Parameter: {unique[0]}"
    return "Parameters: " + ", ".join(unique)


def legend_label(name: str, description: str) -> str:
    """A series' legend entry: `"NAME – description"`, or just the name without a (distinct) description."""

    description = description.strip()
    return f"{name} – {description}" if description and description != name else name


def downsample_min_max(
    timestamps: list[datetime.datetime], values: list[float], max_points: int = MAX_PLOT_POINTS
) -> tuple[list[datetime.datetime], list[float]]:
    """Reduce a series to at most `max_points` points, keeping the minimum and maximum of each bucket.

    Unlike taking every n-th sample, this keeps spikes and dips visible in the plot.
    """

    count = len(values)
    if count <= max_points:
        return timestamps, values

    buckets = max_points // 2
    out_time: list[datetime.datetime] = []
    out_values: list[float] = []
    for bucket in range(buckets):
        lo = bucket * count // buckets
        hi = (bucket + 1) * count // buckets
        if lo >= hi:
            continue
        i_min = min(range(lo, hi), key=values.__getitem__)
        i_max = max(range(lo, hi), key=values.__getitem__)
        for idx in sorted({i_min, i_max}):
            out_time.append(timestamps[idx])
            out_values.append(values[idx])

    return out_time, out_values


def y_limits_from_text(low_text: str, high_text: str) -> tuple[float, float]:
    """The Y range typed in a dialog: two finite numbers, the first below the second.

    Raises `ValueError` with a message for the user otherwise (`float()` alone takes "nan" and "inf" too).
    """

    try:
        low, high = float(low_text.strip()), float(high_text.strip())
    except ValueError:
        raise ValueError("Enter a number for both Min and Max.") from None
    if not (math.isfinite(low) and math.isfinite(high)):
        raise ValueError("Min and Max must be finite numbers.")
    if low >= high:
        raise ValueError("Min must be less than Max.")
    return low, high
