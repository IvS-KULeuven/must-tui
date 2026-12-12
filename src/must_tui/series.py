"""Parameter data series: the result of fetching one parameter, and derived parameters computed by a plugin.

A derived parameter doesn't exist on MUST: a plugin's `derived_parameters(catalog, mib)` hook describes it as a name,
a description, the MUST parameters it is computed from (`inputs`) and a `compute` function. must-tui fetches the
inputs for the time range like any parameter, then calls `compute` (on a worker thread) with their samples.

The sample values a `compute` function gets are MUST's `value`s, which were seen to be in engineering units already
(see "Sample values from MUST" in docs/plugins.md): don't apply MIB calibration curves to them again.
"""

from __future__ import annotations

import asyncio
import datetime
import numbers
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable, Iterable

from egse.log import logger


@dataclass
class FetchResult:
    """The samples of one parameter fetched (or computed) for a time range."""

    timestamps: list[datetime.datetime] = field(default_factory=list)
    values: list[float] = field(default_factory=list)
    responded: bool = False
    """At least one page came back from MUST (for a derived parameter: for every input)."""
    truncated: bool = False
    """MUST had more samples than the pagination safety limit allowed (for a derived parameter: for an input)."""
    stopped: bool = False
    """The user stopped the fetch (Escape): the samples are those fetched until then."""
    error: str | None = None
    """Why a derived parameter couldn't be computed (its `compute` raised, or returned something invalid)."""

    @property
    def incomplete(self) -> bool:
        return self.truncated or self.stopped


@dataclass(frozen=True)
class DerivedParameter:
    """A parameter computed by a plugin from MUST parameters (`inputs`)."""

    name: str
    description: str
    inputs: tuple[str, ...]
    compute: Callable[[dict[str, tuple[list[datetime.datetime], list[float]]]], Any] = field(repr=False)
    unit: str = ""
    plugin: str = ""
    """The name of the plugin it comes from."""


def _field(item: Any, name: str) -> Any:
    return item.get(name) if isinstance(item, dict) else getattr(item, name, None)


def derived_parameters_from_plugin(
    plugin: Any, catalog: dict[str, dict], mib: dict[str, dict]
) -> tuple[dict[str, DerivedParameter], list[str]]:
    """Call the plugin's `derived_parameters` hook (`plugin` is a `LoadedPlugin`) and check its result.

    A derived parameter needs a name that isn't a MUST parameter (not in `catalog`) or used twice, a `compute`
    callable, and `inputs`: one or more parameters of the `catalog`. Others are left out.

    Returns:
        The derived parameters by name, in the plugin's order, and the problems found (one message per left-out one).
    """

    items = plugin.call("derived_parameters", catalog, mib, default=[])
    if not isinstance(items, (list, tuple)):
        message = f"Plugin {plugin.name}: derived_parameters() must return a list, not {type(items).__name__}."
        logger.error(message)
        return {}, [message]
    derived: dict[str, DerivedParameter] = {}
    problems: list[str] = []
    for item in items:
        name = _field(item, "name")
        inputs = _field(item, "inputs")
        compute = _field(item, "compute")
        if isinstance(inputs, Iterable) and not isinstance(inputs, (str, bytes)):
            inputs = list(inputs)  # once: it may be a generator
        problem = None
        if not isinstance(name, str) or not name.strip():
            problem = "it has no name"
        elif name in catalog:
            problem = "MUST has a parameter with that name"
        elif name in derived:
            problem = "the name is used twice"
        elif not callable(compute):
            problem = "it has no callable compute"
        elif not isinstance(inputs, list) or not inputs:
            problem = "it has no inputs (a list of MUST parameter names)"
        else:
            missing = [str(input_name) for input_name in inputs if input_name not in catalog]
            if missing:
                problem = f"input(s) not known to MUST: {', '.join(missing)}"
        if problem:
            problems.append(f"derived parameter {name!r} left out: {problem}")
            continue
        description, unit = _field(item, "description"), _field(item, "unit")
        derived[name] = DerivedParameter(
            name=name,
            description=description.strip() if isinstance(description, str) and description.strip() else name,
            inputs=tuple(inputs),
            compute=compute,
            unit=unit.strip() if isinstance(unit, str) else "",
            plugin=plugin.name,
        )
    for problem in problems:
        logger.warning(f"Plugin {plugin.name}: {problem}")
    return derived, problems


def _naive_utc(moment: Any) -> datetime.datetime:
    if not isinstance(moment, datetime.datetime):
        raise ValueError(f"a sample time must be a datetime, not {type(moment).__name__}")
    if moment.tzinfo is None:
        return moment
    return moment.astimezone(datetime.timezone.utc).replace(tzinfo=None)


def check_computed(result: Any) -> tuple[list[datetime.datetime], list[float]]:
    """Check what a `compute` function returned: `(times, values)` of equal length, datetimes and numbers.

    Aware datetimes are converted to naive UTC (like every time in must-tui); values to `float`.

    Raises:
        ValueError: what is wrong with it.
    """

    try:
        times, values = result
        times, values = list(times), list(values)
    except (TypeError, ValueError):
        raise ValueError("compute must return (times, values): two sequences") from None
    if len(times) != len(values):
        raise ValueError(f"compute returned {len(times)} times but {len(values)} values")
    if not all(isinstance(value, numbers.Real) and not isinstance(value, bool) for value in values):
        raise ValueError("compute must return numbers as values")
    return [_naive_utc(moment) for moment in times], [float(value) for value in values]


def _sorted_by_time(
    timestamps: list[datetime.datetime], values: list[float]
) -> tuple[list[datetime.datetime], list[float]]:
    """The samples in time order (MUST link doesn't document the order it returns them in)."""

    if all(earlier <= later for earlier, later in zip(timestamps, timestamps[1:])):
        return timestamps, values
    pairs = sorted(zip(timestamps, values), key=lambda pair: pair[0])
    return [time for time, _ in pairs], [value for _, value in pairs]


async def fetch_derived(
    parameter: DerivedParameter,
    fetch_input: Callable[[str, int], Awaitable[FetchResult]],
    stop: asyncio.Event | None = None,
) -> FetchResult:
    """Fetch the inputs of `parameter` one by one with `fetch_input(name, index)`, then compute it (on a thread).

    It has no data when an input has none (or the fetch is stopped before every input has samples). A `compute`
    that raises, or returns something invalid, gives a result with `error` set instead of raising.
    """

    result = FetchResult(responded=True)
    inputs: dict[str, tuple[list[datetime.datetime], list[float]]] = {}
    for index, name in enumerate(parameter.inputs, 1):
        if stop is not None and stop.is_set():
            result.stopped = True
            break
        part = await fetch_input(name, index)
        result.responded = result.responded and part.responded
        result.truncated = result.truncated or part.truncated
        result.stopped = result.stopped or part.stopped
        if not part.timestamps:
            break
        inputs[name] = _sorted_by_time(part.timestamps, part.values)
    if len(inputs) < len(parameter.inputs):
        return result  # without data
    try:
        result.timestamps, result.values = check_computed(await asyncio.to_thread(parameter.compute, inputs))
    except Exception as exc:  # a plugin bug must not break must-tui
        logger.error(f"Plugin {parameter.plugin}: computing {parameter.name} failed: {exc!r}")
        result.error = f"Computing {parameter.name} failed: {exc}"
    return result


def derived_parameter_info(parameter: DerivedParameter) -> dict[str, str]:
    """The fields shown in the parameter info panel for a derived parameter (instead of its PCF fields)."""

    return {
        "description": parameter.description,
        "description_2": f"Derived by plugin {parameter.plugin} from: {', '.join(parameter.inputs)}",
        "unit": parameter.unit,
    }


def derived_parameter_metadata(parameter: DerivedParameter) -> dict[str, str]:
    """The metadata panel's fields for a derived parameter (instead of MUST's metadata): no MUST request."""

    return {
        "description": parameter.description,
        "data-type": "derived",
        "first-sample": "N/A",
        "last-sample": "N/A",
        "subsystem": "N/A",
        "id": "N/A",
        "unit": parameter.unit or "N/A",
        "parameter-type": "derived",
        "name": parameter.name,
        "provider": f"plugin {parameter.plugin}",
    }
