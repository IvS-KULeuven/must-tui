"""Date-times in must-tui: naive UTC `datetime`s, `TimeRange`, and parsing/formatting what users type.

All date-times in must-tui are naive `datetime`s in UTC (see `utc_now()`). `parse_datetime()` accepts absolute times
and relative expressions (`now-6h`, `yesterday`, `end-6h`, ...). The `_step_*` helpers step one component (year,
month, ..., second) of a date-time, for the Up/Down keys of a time field. No UI code here: used by the TUI's
`TimeRangeInput` and by any other front-end.
"""

from __future__ import annotations

import calendar
import datetime
import re
from dataclasses import dataclass


def utc_now() -> datetime.datetime:
    """The current time in UTC, as a naive `datetime` like every other date-time in must-tui."""

    return datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)


def naive_utc(value: datetime.datetime) -> datetime.datetime:
    """`value` as must-tui keeps every time: naive UTC. A naive value is taken to be UTC already."""

    if value.tzinfo is None:
        return value
    return value.astimezone(datetime.timezone.utc).replace(tzinfo=None)


def utc_timestamp(value: datetime.datetime) -> float:
    """POSIX timestamp of a naive UTC `datetime` (unlike `value.timestamp()`, which would take it as local time)."""

    return value.replace(tzinfo=datetime.timezone.utc).timestamp()


DISPLAY_FORMAT = "%Y-%m-%d %H:%M:%S"
"""Format used to show a date-time in the fields."""

INPUT_FORMATS = ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d")
"""Accepted input formats; a missing time or missing seconds means 0."""

_WORD_OFFSETS = {
    "today": datetime.timedelta(0),
    "yesterday": datetime.timedelta(days=-1),
    "tomorrow": datetime.timedelta(days=1),
}
"""Anchor words that snap to midnight (UTC, like `now`). `now` is handled separately, to the second."""

_RANGE_ANCHORS = ("start", "end")
"""Anchor words for the current time range's own start and end, only valid when a range is given to resolve them."""

_OFFSET_UNITS = {"w": "weeks", "d": "days", "h": "hours", "m": "minutes", "s": "seconds"}
"""Units accepted in a relative offset. Months/years are excluded: a calendar month or year has no fixed duration."""

_OFFSET_TOKEN_RE = re.compile(r"(\d+)\s*([wdhms])", re.IGNORECASE)

_RELATIVE_RE = re.compile(
    r"^(?P<anchor>now|today|yesterday|tomorrow|start|end)?"
    r"(?:\s*(?P<sign>[+-])\s*(?P<offset>(?:\d+\s*[wdhms]\s*)+))?$",
    re.IGNORECASE,
)
"""An optional anchor word, optionally followed by a signed offset such as `-6h` or `+1w2d3h`.

`start`/`end` are the current time range's start and end; they don't snap to midnight.

A bare offset (no anchor word) is relative to `now`. The sign is mandatory on the offset, so e.g. `6h` alone
(ambiguous: before or after the anchor?) is not accepted, only `-6h` or `+6h`.
"""


def relative_anchor(text: str) -> str | None:
    """The anchor word of a relative expression (`now` for a bare offset), lowercase; `None` if `text` isn't one."""

    text = " ".join(text.strip().split())
    match = _RELATIVE_RE.match(text)
    if not match or not (match.group("anchor") or match.group("offset")):
        return None
    return (match.group("anchor") or "now").casefold()


def _parse_relative(
    text: str, now: datetime.datetime, time_range: TimeRange | None = None
) -> datetime.datetime | None:
    """Resolve a relative expression like `now-6h`, `-2h30m`, `yesterday` or `end-6h` to an absolute date-time.

    Returns `None` when `text` does not look like a relative expression at all, so the caller can try the
    absolute formats next.

    Raises:
        ValueError: when `text` is a syntactically valid relative expression that resolves out of range, or uses
            `start`/`end` without a `time_range` to resolve them.
    """

    match = _RELATIVE_RE.match(text)
    if not match or not (match.group("anchor") or match.group("offset")):
        return None

    anchor_word = (match.group("anchor") or "now").casefold()
    if anchor_word == "now":
        anchor = now.replace(microsecond=0)
    elif anchor_word in _RANGE_ANCHORS:
        if time_range is None:
            raise ValueError(f"'{anchor_word}' can only be used in the time range fields.")
        anchor = time_range.start if anchor_word == "start" else time_range.end
    else:
        midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)
        anchor = midnight + _WORD_OFFSETS[anchor_word]

    offset_text = match.group("offset")
    if offset_text:
        kwargs: dict[str, int] = {}
        for amount, unit in _OFFSET_TOKEN_RE.findall(offset_text):
            key = _OFFSET_UNITS[unit.lower()]
            kwargs[key] = kwargs.get(key, 0) + int(amount)
        try:
            delta = datetime.timedelta(**kwargs)
            anchor = anchor - delta if match.group("sign") == "-" else anchor + delta
        except OverflowError:
            raise ValueError(f"'{text}' is out of range.") from None

    if not (1000 <= anchor.year <= 9999):
        raise ValueError(f"'{text}' is out of range.") from None
    return anchor


@dataclass(frozen=True)
class TimeRange:
    start: datetime.datetime
    end: datetime.datetime

    def is_valid(self) -> bool:
        return self.start < self.end


def format_datetime(value: datetime.datetime) -> str:
    return value.strftime(DISPLAY_FORMAT)


def parse_datetime(
    text: str, now: datetime.datetime | None = None, time_range: TimeRange | None = None
) -> datetime.datetime:
    """Parse a date-time typed by the user.

    Accepts `YYYY-MM-DD HH:MM:SS`, `YYYY-MM-DD HH:MM`, `YYYY-MM-DD` (also with a `T` between date and time),
    `now`, `today`, `yesterday`, `tomorrow`, and any of those with a signed offset such as `now-6h`, `-2h30m`
    or `tomorrow+1d` (units: `w`eeks, `d`ays, `h`ours, `m`inutes, `s`econds; a bare offset is relative to `now`).
    `now` defaults to the current UTC time, so `today` etc. snap to UTC midnight. With a `time_range`, `start` and `end` (its start and end) are accepted as anchors as well, e.g. `end-6h`.

    Raises:
        ValueError: with a message that can be shown to the user.
    """

    # Only an ISO "T" between digits (e.g. "2025-10-01T13:45:07") is a separator; "TODAY"/"TOMORROW" must survive.
    text = " ".join(re.sub(r"(?<=\d)T(?=\d)", " ", text.strip()).split())
    now = now or utc_now()

    relative = _parse_relative(text, now, time_range)
    if relative is not None:
        return relative

    for fmt in INPUT_FORMATS:
        try:
            value = datetime.datetime.strptime(text, fmt)
        except ValueError:
            continue
        # strftime() does not zero-pad years below 1000, so such dates can't be shown, plotted or sent to the server.
        if value.year >= 1000:
            return value

    raise ValueError(
        f"'{text}' is not a valid date-time; use YYYY-MM-DD [HH:MM[:SS]], 'now'/'today'/'yesterday'/'tomorrow', "
        "or one of those with an offset such as 'now-6h' or '-2h30m'; in the time range fields also 'start'/'end', "
        "e.g. 'end-6h'."
    )


# Cursor-position ranges (inclusive) mapped to the date-time component they fall in or next to, for the fixed-width
# "YYYY-MM-DD HH:MM:SS" display format. E.g. a cursor at the trailing separator falls back to the component before it.
_SEGMENT_SPANS: tuple[tuple[int, int, str], ...] = (
    (0, 4, "year"),
    (5, 7, "month"),
    (8, 10, "day"),
    (11, 13, "hour"),
    (14, 16, "minute"),
    (17, 19, "second"),
)

_UNIT_DELTAS = {
    "day": datetime.timedelta(days=1),
    "hour": datetime.timedelta(hours=1),
    "minute": datetime.timedelta(minutes=1),
    "second": datetime.timedelta(seconds=1),
}


def _segment_at(cursor: int) -> str:
    for start, end, unit in _SEGMENT_SPANS:
        if start <= cursor <= end:
            return unit
    return "second"


def _step_month(value: datetime.datetime, delta: int) -> datetime.datetime:
    month_index = value.year * 12 + (value.month - 1) + delta
    year, month = divmod(month_index, 12)
    month += 1
    day = min(value.day, calendar.monthrange(year, month)[1])
    return value.replace(year=year, month=month, day=day)


def _step_year(value: datetime.datetime, delta: int) -> datetime.datetime:
    year = value.year + delta
    day = min(value.day, calendar.monthrange(year, value.month)[1])
    return value.replace(year=year, day=day)


def _step_value(value: datetime.datetime, unit: str, delta: int) -> datetime.datetime | None:
    """Step one date-time component by `delta` units, or `None` if that would go out of the accepted range."""

    try:
        if unit == "year":
            stepped = _step_year(value, delta)
        elif unit == "month":
            stepped = _step_month(value, delta)
        else:
            stepped = value + delta * _UNIT_DELTAS[unit]
    except (OverflowError, ValueError):
        return None
    return stepped if 1000 <= stepped.year <= 9999 else None
