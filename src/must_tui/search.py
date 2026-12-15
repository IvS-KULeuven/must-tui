"""Searching the parameter list: regex, fuzzy and jump matching over each parameter's search fields.

Pure functions, no UI: `match_options()` can run on a worker thread, and serves any front-end.
"""

from __future__ import annotations

import re

# rapidfuzz is not a direct dependency: it is the scoring engine that `thefuzz` (a dependency) is built on.
from rapidfuzz import fuzz as rf_fuzz
from rapidfuzz import process

MAX_FUZZY_MATCHES = 100
"""At most this many fuzzy matches, best first."""
FUZZY_MIN_SCORE = 50
"""A fuzzy match scores above this (`partial_ratio`, 0-100)."""

SEARCH_CHUNK_SIZE = 4096
"""Number of options scored per rapidfuzz call; each call blocks the UI thread until it returns (a few ms)."""

SearchFields = tuple[str, str, str, str]
"""The option label, MIB name, the label's bracketed description, and PCF description_2 of one parameter.

The bracketed description is also a substring of the label (`"{mib_name} [{description}]"`), but as its own,
separately-anchorable field: an anchored regex like `^NC01_FRAME` can otherwise never match it, since `^` on
the label only ever matches at the mib_name's position (position 0), not at the bracket's.
"""


def match_options(search: str, fields: list[SearchFields], mode: str) -> list[int]:
    """Return the indices into `fields` that match `search`.

    Modes:

    - "regex": all options where the case-insensitive regex matches one of the fields, in list order.
      Raises re.error for an invalid pattern.
    - "fuzzy": at most MAX_FUZZY_MATCHES options scoring above FUZZY_MIN_SCORE, best first.
    - "jump": the single best-scoring option (the first one when scores tie), or nothing for an empty list.

    The fuzzy score of an option is the highest `partial_ratio` over its fields, rounded like `thefuzz` does.
    This is a pure function, so it can run on a worker thread.
    """

    if mode == "regex":
        pattern = re.compile(search, re.IGNORECASE).search
        return [
            idx
            for idx, (label, name, description, description_2) in enumerate(fields)
            if pattern(label) or pattern(name) or pattern(description) or pattern(description_2)
        ]

    # rapidfuzz scores many strings in one C call; `thefuzz.fuzz.partial_ratio` is the same scorer, one pair at a time.
    # A C call holds the GIL until it returns, so the options are scored in chunks to let the UI thread run in between.
    # Options that score too low to be selected are skipped: below FUZZY_MIN_SCORE in fuzzy mode, and below the best
    # score so far in jump mode, where the first option with the best score wins.
    best: dict[int, int] = {}
    jump_idx, jump_score = None, -1
    for offset in range(0, len(fields), SEARCH_CHUNK_SIZE):
        cutoff = FUZZY_MIN_SCORE if mode == "fuzzy" else max(jump_score - 0.5, 0)
        chunk_best: dict[int, int] = {}
        for column in zip(*fields[offset : offset + SEARCH_CHUNK_SIZE]):
            for _, score, idx in process.extract(
                search, column, scorer=rf_fuzz.partial_ratio, processor=None, limit=None, score_cutoff=cutoff
            ):
                chunk_best[offset + idx] = max(chunk_best.get(offset + idx, 0), int(round(score)))
        if mode == "jump":
            for idx in sorted(chunk_best):
                if chunk_best[idx] > jump_score:
                    jump_idx, jump_score = idx, chunk_best[idx]
        else:
            best.update(chunk_best)

    if mode == "jump":
        return [] if jump_idx is None else [jump_idx]

    scored = sorted((idx for idx, score in best.items() if score > FUZZY_MIN_SCORE), key=lambda idx: (-best[idx], idx))
    return scored[:MAX_FUZZY_MATCHES]
