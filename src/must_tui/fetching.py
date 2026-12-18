"""Fetching parameter data from MUST link for a time range: page by page, several parameters at once, stoppable.

`Fetcher` is what a front-end calls to get data; it knows nothing about widgets. It reports progress through
callbacks (a text per running fetch, e.g. "Loading ABC: 15,000 samples") and lets the user stop running fetches
(`stop_all()`; Escape in the TUI): what was fetched until then is kept and marked `stopped`. A derived parameter
(see `series`) is fetched as its inputs, then computed.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Callable, Iterator, Mapping

from egse.log import logger

from must_tui.catalog import ParameterCatalog
from must_tui.datetimes import TimeRange, format_datetime
from must_tui.must import MustContext, get_parameter_data, get_raw_data_with_timestamp
from must_tui.series import FetchResult, fetch_derived

MAX_PARALLEL_FETCHES = 3
"""How many parameters are fetched from MUST at the same time. MUST link documents no limit; kept small on purpose."""


class Fetcher:
    def __init__(
        self,
        data_provider: str,
        catalog: ParameterCatalog,
        on_progress: Callable[[], None] | None = None,
        on_busy: Callable[[], None] | None = None,
        stop_hint: str = "Esc: stop",
    ) -> None:
        """
        Args:
            data_provider: The MUST link data provider to fetch from.
            catalog: Where the derived parameters are (`catalog.derived`); the others are fetched from MUST.
            on_progress: Called when a running fetch's progress text changed (see `progress_text()`).
            on_busy: Called when a stoppable fetch started or ended (see `busy`), after `on_progress`.
            stop_hint: How the user stops a fetch, appended to `progress_text()` ("" for nothing).
        """

        self.ctx = MustContext()
        """The MUST link session (set after logging in); unauthenticated until then."""
        self.data_provider = data_provider
        self.catalog = catalog
        self.on_progress = on_progress
        self.on_busy = on_busy
        self.stop_hint = stop_hint
        self.stops: dict[asyncio.Event, str] = {}
        """The running stoppable fetches: their stop event and progress text (see `stoppable()`)."""
        self.slots = asyncio.Semaphore(MAX_PARALLEL_FETCHES)
        """Limits the MUST requests running at once (held per MUST parameter in `fetch_must_data()`, never per
        derived parameter: one holding a slot while its inputs wait for one could deadlock). Binds to the event
        loop it is first used in, so make a `Fetcher` per app (loop), not per module."""

    # --- fetching ---------------------------------------------------------------------------------------------

    async def fetch_many(
        self,
        names: list[str],
        time_range: TimeRange | Mapping[str, TimeRange],
        stop: asyncio.Event,
        set_progress: Callable[[str], None],
        verb: str,
    ) -> dict[str, FetchResult]:
        """Fetch several parameters at the same time (MUST requests limited by `slots`), all for `time_range`, or
        each for its own (a mapping name → range, e.g. each parameter's whole data range).

        A parameter whose fetch raises gets a `FetchResult` with `error` set; the others go on. Cancelling the
        caller cancels every fetch. Progress is one line for all, e.g. "Loading 4 parameters: 1/4 done · A: 5,000
        samples · B…" (`verb` is "Loading" or "Reloading"). The results are in `names` order, whatever order the
        fetches finished in.
        """

        details: dict[str, str] = {}  # name → progress detail, for the fetches that got a page (or input) so far
        done = 0

        def render() -> None:
            if len(names) == 1:
                detail = details.get(names[0])
                set_progress(f"{verb} {names[0]}: {detail}" if detail else f"{verb} {names[0]}…")
                return
            running = " · ".join(f"{name}: {detail}" for name, detail in details.items())
            summary = f"{verb} {len(names)} parameters: {done}/{len(names)} done"
            set_progress(f"{summary} · {running}" if running else summary)

        async def fetch_one(name: str) -> FetchResult:
            nonlocal done

            def on_progress(detail: str) -> None:
                details[name] = detail
                render()

            try:
                name_range = time_range if isinstance(time_range, TimeRange) else time_range[name]
                return await self.fetch_parameter_data(name, name_range, stop, on_progress)
            except Exception as exc:  # one parameter failing doesn't stop the others
                logger.error(f"Fetching {name} failed: {exc!r}")
                return FetchResult(error=f"Fetching {name} failed: {exc}")
            finally:
                details.pop(name, None)
                done += 1
                render()

        render()
        results = await asyncio.gather(*(fetch_one(name) for name in names))
        return dict(zip(names, results))

    async def fetch_parameter_data(
        self,
        par_name: str,
        time_range: TimeRange,
        stop: asyncio.Event | None = None,
        on_progress: Callable[[str], None] | None = None,
    ) -> FetchResult:
        """Fetch a parameter's data for a time range: from MUST, or for a derived one, its inputs, then compute it.

        `on_progress` gets a short text after each page, e.g. "15,000 samples" or "input 2/3 ABC: 5,000 samples".
        """

        parameter = self.catalog.derived.get(par_name)
        if parameter is None:
            return await self.fetch_must_data(
                par_name, time_range, stop, (lambda count: on_progress(f"{count:,} samples")) if on_progress else None
            )

        def input_progress(name: str, index: int) -> Callable[[int], None] | None:
            if on_progress is None:
                return None
            prefix = f"input {index}/{len(parameter.inputs)} {name}"
            on_progress(f"{prefix}…")
            return lambda count: on_progress(f"{prefix}: {count:,} samples")

        return await fetch_derived(
            parameter,
            lambda name, index: self.fetch_must_data(name, time_range, stop, input_progress(name, index)),
            stop,
        )

    async def fetch_must_data(
        self,
        par_name: str,
        time_range: TimeRange,
        stop: asyncio.Event | None = None,
        on_page: Callable[[int], None] | None = None,
    ) -> FetchResult:
        """Fetch the data of one parameter for a time range, page by page (empty when there is no data or response).

        Setting `stop` ends the fetch at once, also in the middle of a page request, keeping the pages fetched until
        then (`stopped`). `on_page` gets the number of samples so far after each page.
        """

        result = FetchResult()
        truncated: list[bool] = []

        # paginated=True: avoids one huge request for a parameter with many samples, and matches how MUST link's
        # REST API is documented -- the plain (non-paginated) endpoint has no limit/cursor of its own.
        async def collect() -> None:
            async with self.slots:  # at most MAX_PARALLEL_FETCHES parameters from MUST at once
                async for data in get_parameter_data(
                    self.ctx,
                    self.data_provider,
                    par_name,
                    format_datetime(time_range.start),
                    format_datetime(time_range.end),
                    paginated=True,
                    truncated=truncated,
                ):
                    result.responded = True
                    page_timestamps, page_values = get_raw_data_with_timestamp(data)
                    result.timestamps += page_timestamps
                    result.values += page_values
                    if on_page is not None:
                        on_page(len(result.timestamps))

        collecting = asyncio.ensure_future(collect())
        stopping = asyncio.ensure_future(stop.wait()) if stop is not None else None
        try:
            await asyncio.wait({collecting} | ({stopping} if stopping else set()), return_when=asyncio.FIRST_COMPLETED)
        finally:  # also when the caller is cancelled (e.g. another parameter was picked)
            if stopping is not None:
                stopping.cancel()
            if not collecting.done():
                collecting.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await collecting
                result.stopped = True
        if not collecting.cancelled():
            collecting.result()  # raise what the fetch raised
        # A page is added in one go (no await in between), so a stop never leaves half a page.
        result.truncated = bool(truncated)
        return result

    # --- stopping -----------------------------------------------------------------------------------------------

    @contextlib.contextmanager
    def stoppable(self, progress: str) -> Iterator[tuple[asyncio.Event, Callable[[str], None]]]:
        """While fetching: `stop_all()` can stop it, and `progress_text()` includes `progress`.

        Yields the `asyncio.Event` that `stop_all()` sets (pass it to the fetch methods), and a function to update
        the progress text.
        """

        stop = asyncio.Event()
        self.stops[stop] = progress
        self._progress_changed()

        def set_progress(text: str) -> None:
            if stop in self.stops:
                self.stops[stop] = text
                self._progress_changed()

        self._busy_changed()
        try:
            yield stop, set_progress
        finally:
            self.stops.pop(stop, None)
            self._progress_changed()
            self._busy_changed()

    @property
    def busy(self) -> bool:
        """Whether a stoppable fetch is running."""

        return bool(self.stops)

    def stop_all(self) -> None:
        """Stop the running fetches; what they fetched until then is kept, marked `stopped`."""

        for stop in self.stops:
            stop.set()
        self._progress_changed()

    def progress_text(self) -> str:
        """What the running fetches are doing, e.g. `"Loading ABC: 15,000 samples – Esc: stop"`; "" when idle."""

        texts = [text for event, text in self.stops.items() if not event.is_set()]
        if not texts:
            return ""
        return " · ".join(texts) + (f" – {self.stop_hint}" if self.stop_hint else "")

    def _progress_changed(self) -> None:
        if self.on_progress is not None:
            self.on_progress()

    def _busy_changed(self) -> None:
        if self.on_busy is not None:
            self.on_busy()
