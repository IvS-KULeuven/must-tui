"""A parameter's metadata from MUST: the fields must-tui shows, and the time range its samples cover."""

from __future__ import annotations

from must_tui.datetimes import TimeRange, parse_datetime

PARAMETER_METADATA_FIELDS = """
    description data-type first-sample last-sample subsystem id unit parameter-type name provider
""".split()
"""The names of the fields in the parameter metadata obtained from the MUST server."""


def parameter_data_range(metadata: dict) -> TimeRange:
    """The `TimeRange` spanning a parameter's `first-sample`/`last-sample`, as reported by MUST's metadata.

    Raises:
        ValueError: with a message that can be shown to the user, when the metadata has no (valid) sample range.
    """

    if metadata.get("data-type") == "derived":
        raise ValueError("A derived parameter has no data range on MUST.")
    first_sample, last_sample = metadata.get("first-sample"), metadata.get("last-sample")
    if not isinstance(first_sample, str) or not isinstance(last_sample, str):
        raise ValueError("Select a parameter with data on MUST first.")

    new_range = TimeRange(parse_datetime(first_sample), parse_datetime(last_sample))
    if not new_range.is_valid():
        raise ValueError(
            f"The parameter's first sample ({first_sample}) is not before its last sample ({last_sample})."
        )
    return new_range


def metadata_for_provider(records: list[dict], data_provider: str) -> dict:
    """The record of `data_provider` among `get_parameter_metadata()`'s (one per data provider that knows the
    parameter); the first record when none is the provider's own (e.g. no `provider` field), `{}` without any."""

    for record in records:
        if record.get("provider") == data_provider:
            return record
    return records[0] if records else {}
