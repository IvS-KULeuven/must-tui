"""A minimal start/end date-time input for MUST TUI.

Two plain text fields and a "Lock" checkbox. A field is only applied when the user presses Enter or leaves it, and
only when the resulting range is valid; then one `TimeRangeInput.Changed` message is posted. Typing does not send
anything, so the app never sees half-edited or start-after-end ranges. The Up/Down arrow keys step the date-time
component under the cursor (year, month, ..., second) in the focused field's text, without applying it.
All date-times in must-tui are naive `datetime`s in UTC (see `must_tui.datetimes`), as are the times typed in the
fields; the parsing and `TimeRange` live there, so other front-ends can use them without Textual.
In the fields, `start` and `end` can be used as anchors too (e.g. `end-6h` in the start field): they refer to the
range as it was before the edit.
"""

from __future__ import annotations

import datetime
from typing import ClassVar

from textual import on
from textual.app import ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal
from textual.message import Message
from textual.widgets import Checkbox, Input, Label

from must_tui.datetimes import _SEGMENT_SPANS, _segment_at, _step_value
from must_tui.datetimes import (  # noqa: F401 -- also imported from here by plugins, tests and older code
    DISPLAY_FORMAT,
    INPUT_FORMATS,
    TimeRange,
    format_datetime,
    parse_datetime,
    relative_anchor,
    utc_now,
    utc_timestamp,
)


class TimeRangeInput(Horizontal):
    """Start and end date-time fields, with an option to keep the duration fixed.

    Posts `TimeRangeInput.Changed` once per accepted change (Enter or leaving a field). Invalid input is marked in
    red, explained in a notification, and leaves the current range unchanged. The Up/Down arrow keys step the
    component under the cursor (year, month, ..., second) in the focused field's text only; Enter/blur/Escape
    still apply it, the same as any other edit. `start`/`end` in a field refer to the range before the edit; an
    expression anchored on the other end (e.g. `end-6h` in the start field) keeps that end fixed, even with Lock.
    """

    BINDINGS: ClassVar[list[Binding]] = [
        Binding("escape", "defocus", "Defocus", show=False),
        Binding("up", "step_field(1)", "Increment", show=False),
        Binding("down", "step_field(-1)", "Decrement", show=False),
    ]

    DEFAULT_CSS: ClassVar[str] = """
    TimeRangeInput {
        height: 3;
        width: auto;

        Label {
            height: 3;
            content-align: center middle;
            padding: 0 1;
        }
        Input {
            width: 24;
            padding: 0 1;
        }
        Input.-invalid {
            border: tall $error;
        }
        Checkbox {
            height: 3;
        }
    }
    """

    class Changed(Message):
        """Posted when the user changed the time range to a new, valid range."""

        def __init__(self, time_range_input: TimeRangeInput, time_range: TimeRange) -> None:
            super().__init__()
            self.time_range_input = time_range_input
            self.time_range = time_range

        @property
        def control(self) -> TimeRangeInput:
            return self.time_range_input

    def __init__(
        self,
        start: datetime.datetime,
        end: datetime.datetime,
        *,
        name: str | None = None,
        id: str | None = None,
        classes: str | None = None,
    ) -> None:
        super().__init__(name=name, id=id, classes=classes)
        self.time_range = TimeRange(start, end)

    def compose(self) -> ComposeResult:
        yield Input(
            format_datetime(self.time_range.start), id="time-range-start", select_on_focus=False, tooltip="Start (UTC)"
        )
        yield Label("→")
        yield Input(format_datetime(self.time_range.end), id="time-range-end", select_on_focus=False, tooltip="End (UTC)")
        yield Checkbox("Lock", id="time-range-lock", tooltip="Keep the duration fixed when changing one end.")

    @property
    def locked(self) -> bool:
        return self.query_one("#time-range-lock", Checkbox).value

    def action_defocus(self) -> None:
        """Leave the focused field (Escape), committing it like Tabbing away would."""

        if self.screen.focused in self.query("Input, Checkbox"):
            self.screen.set_focus(None)

    def action_step_field(self, delta: int) -> None:
        """Step the date-time component under the cursor in the focused field (Up/Down), without applying it."""

        field = self.screen.focused
        if not isinstance(field, Input) or field not in self.query(Input):
            return

        try:
            value = parse_datetime(field.value, time_range=self.time_range)
        except ValueError:
            return  # don't guess at invalid or incomplete text

        cursor = min(field.cursor_position, _SEGMENT_SPANS[-1][1])
        stepped = _step_value(value, _segment_at(cursor), delta)
        if stepped is None:
            return

        with field.prevent(Input.Changed):
            field.value = format_datetime(stepped)
            field.remove_class("-invalid")
            field.cursor_position = cursor

    @on(Input.Changed)
    def _editing(self, event: Input.Changed) -> None:
        event.stop()
        event.input.remove_class("-invalid")

    @on(Input.Submitted)
    @on(Input.Blurred)
    def _commit(self, event: Input.Submitted | Input.Blurred) -> None:
        event.stop()
        if isinstance(event, Input.Blurred) and event.input.has_class("-invalid"):
            return  # already rejected on Enter and not edited since; don't notify twice
        self.apply_input(event.input)

    def apply_input(self, field: Input) -> None:
        """Validate the text of one field and, when it gives a new valid range, apply it and post `Changed`."""

        current = self.time_range
        try:
            value = parse_datetime(field.value, time_range=current)
        except ValueError as exc:
            self._reject(field, str(exc))
            return

        # An expression on the other end (`end-6h` in the start field, `start+90m` in the end field) says exactly
        # where this end goes relative to that one, so the other end stays put, even when the duration is locked.
        is_start = field.id == "time-range-start"
        other_end_anchored = relative_anchor(field.value) == ("end" if is_start else "start")
        keep_duration = self.locked and not other_end_anchored

        duration = current.end - current.start
        try:
            if is_start:
                new = TimeRange(value, value + duration if keep_duration else current.end)
            else:
                new = TimeRange(value - duration if keep_duration else current.start, value)
        except OverflowError:
            self._reject(field, "Keeping the locked duration would move the other end out of range.")
            return

        if not new.is_valid():
            self._reject(
                field, f"The start ({format_datetime(new.start)}) must be before the end ({format_datetime(new.end)})."
            )
            return

        self._show(new)
        if new != current:
            self.time_range = new
            self.post_message(self.Changed(self, new))

    def set_time_range(self, time_range: TimeRange) -> None:
        """Set the range from code. Does not post `Changed`."""

        self.time_range = time_range
        self._show(time_range)

    def _show(self, time_range: TimeRange) -> None:
        for field_id, value in (("#time-range-start", time_range.start), ("#time-range-end", time_range.end)):
            field = self.query_one(field_id, Input)
            field.remove_class("-invalid")
            text = format_datetime(value)
            if field.value != text:
                with field.prevent(Input.Changed):
                    field.value = text

    def _reject(self, field: Input, message: str) -> None:
        field.add_class("-invalid")
        self.notify(message, title="Time range not changed", severity="warning")
