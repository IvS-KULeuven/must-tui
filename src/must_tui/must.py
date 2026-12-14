from dataclasses import dataclass, field
import asyncio
from collections.abc import Callable, Coroutine
from concurrent.futures import ThreadPoolExecutor
import contextlib
import datetime
from pathlib import Path
import re
from typing import Any, TypeVar
from urllib.parse import urlencode

import aiohttp
from egse.log import logging, logger
from egse.env import bool_env
from navdict import NavigableDict
from must_tui.profile import ConfigError, MissionProfile, load_profile
from must_tui.parameter_cache import load_parameter_cache_rows, reset_parameter_cache_db, store_parameter_cache_rows

# from egse.system import title_to_kebab
VERBOSE_DEBUG = bool_env("VERBOSE_DEBUG", default=False)

REQUEST_TIMEOUT = aiohttp.ClientTimeout(total=None, sock_connect=30, sock_read=30)
"""Timeout for MUST link API requests: give up when connecting, or waiting for the next data, takes longer than 30 s.

There is no limit on the total duration, so large but healthy transfers still complete. aiohttp's default
(5 minutes total) made the TUI look hung when the server stalled.
"""

PAGE_SIZE = 5000
"""Samples requested per page from the paginated parameter data endpoint (its `limit` parameter).

MUST link's REST API doesn't document a maximum for `limit`, so this is a guess, not a confirmed safe value.
If the server caps it lower, pagination still works correctly (the cursor is followed regardless of how many
samples an actual page turns out to hold) -- it would just mean more, smaller pages than expected.
"""

MAX_PAGINATION_PAGES = 1000
"""Safety limit on the number of pages `get_parameter_data()` follows via the paginated endpoint, guarding only
against a runaway cursor (e.g. a server bug that never returns an empty one) -- not a limit MUST link documents
or imposes itself. Deliberately generous (PAGE_SIZE * MAX_PAGINATION_PAGES == 5,000,000 samples at the current
PAGE_SIZE): a flight telemetry series should never be silently truncated for a realistic query.
"""

_PARAMETER_CATALOG_CACHE: dict[str, dict[str, dict[str, str]]] = {}
_PCF_CACHE: dict[str, dict[str, dict]] = {}
"""PCF per mission name, see `_load_pcf_async()`."""
_T = TypeVar("_T")


def _run_async_blocking(coro_factory: Callable[[], Coroutine[Any, Any, _T]]) -> _T:
    """Run an async coroutine from sync code, including inside notebook event loops."""

    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro_factory())

    # Jupyter and other REPLs often run an event loop already.
    # Run the coroutine in an isolated loop on a worker thread.
    with ThreadPoolExecutor(max_workers=1) as executor:
        return executor.submit(lambda: asyncio.run(coro_factory())).result()


# FIXME: use the code from egse.system when the new version of cgse-common is released.
def title_to_kebab(title_str: str) -> str:
    """Convert Title Case (each word capitalized) to kebab-case"""
    return title_str.replace(" ", "-").lower()


@dataclass
class MustContext:
    base_url: str = ""
    token: str = ""
    authenticated: bool = False
    data_providers: list = field(default_factory=list)
    profile: MissionProfile | None = None
    """The mission this context logged in for (`None` for a context that never went through `login()`)."""


async def login(
    config_file: Path | None = None,
    mission: str | None = None,
    profile: MissionProfile | None = None,
):
    """
    Login to MUST link with the credentials of a mission.

    The mission profile is resolved from the config file (default `~/.config/must-tui/config.json`, see
    `must_tui.profile`) unless `profile` is given: `mission` selects one of its missions, otherwise
    `MUST_TUI_MISSION`, the config's `default_mission`, or its only mission is used. The environment variables
    MUST_LINK_BASE_URL, MUST_LINK_USERNAME and MUST_LINK_PASSWORD override the credentials from the config file.

    Never raises: on any failure (also an invalid config file) the returned context has `authenticated=False`
    and an error is logged.
    """
    context = MustContext()

    if profile is None:
        try:
            profile = load_profile(config_file, mission)
        except ConfigError as exc:
            logger.error(f"Cannot log in to MUST link: {exc}")
            return context
    context.profile = profile
    credentials = profile.credentials

    context.base_url = credentials.get("base_url", "")
    if not context.base_url:
        logger.error("Missing base URL. Set MUST_LINK_BASE_URL or provide base_url in the config file.")
        return context

    connect_timeout = credentials.get("connect_timeout", 30)
    username = credentials.get("username")
    password = credentials.get("password")
    if not username or not password:
        logger.error(
            "Missing credentials. Set MUST_LINK_USERNAME and MUST_LINK_PASSWORD "
            "or provide username/password in the config file."
        )
        return context

    payload = {"username": username, "password": password}
    header = {"content-type": "application/json"}

    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=60, connect=connect_timeout)) as session:
            async with session.post(context.base_url + "/auth/login", json=payload, headers=header) as response:
                if response.status == 200:
                    data = await response.json()
                    context.token = data["token"]
                    context.authenticated = True
                    logger.info("Logged in successfully to MUST link.")
                else:
                    if credentials.get("token"):
                        context.token = credentials["token"]
                        context.authenticated = True
                        logger.info("Retrieved token from config file.")
                    else:
                        logger.error("Login failed")
    except (ConnectionError, aiohttp.ClientError) as exc:
        logger.error(f"ConnectionError: {exc}")
        return context
    except TimeoutError:
        logger.error(f"Login to MUST link timed out (connect timeout {connect_timeout} s, total 60 s).")
        return context

    return context


async def must_request(
    ctx: MustContext,
    path: str,
    mode: str = "GET",
    payload: dict | None = None,
    session: aiohttp.ClientSession | None = None,
):
    """
    Do a get or post request to the must link API.

    Args:
        ctx (MustContext): The MUST link context.
        path (str): The API path to request, relative to the base url of must link.
        mode (str): The request mode, either 'GET' or 'POST'.
        payload (dict, optional): The payload for POST requests.
        session (aiohttp.ClientSession, optional): An existing session to reuse, e.g. across the pages of one
            paginated fetch -- each request otherwise pays for its own new TCP+TLS handshake. A temporary
            session is created and closed for this one call when not given.

    Returns:
        The response data as a dictionary, or None if the request failed.
    """
    url = ctx.base_url + path
    logger.debug(f"{url=}")
    if ctx.base_url == "" or ctx.token == "":
        logger.warning("Not logged in to MUST link. Call the `login()` function first.")
        return

    header = {"Authorization": ctx.token, "content-type": "application/json"}
    logger.debug(f"{header=}")

    session_cm = (
        contextlib.nullcontext(session) if session is not None else aiohttp.ClientSession(timeout=REQUEST_TIMEOUT)
    )
    try:
        async with session_cm as session:
            if mode == "GET":
                async with session.get(url, headers=header) as response:
                    if response.status == 401:
                        logger.error("Not authorized, attempt to log in again.")
                        return
                    elif response.status == 404:
                        logger.error(f"ERROR: Page not found, is the base_url correct? (base_url={ctx.base_url})")
                        return
                    else:
                        return await response.json()
            elif mode == "POST":
                async with session.post(url, json=payload, headers=header) as response:
                    if response.status == 401:
                        logger.error("Not authorized, attempt to log in again.")
                        return
                    elif response.status == 404:
                        logger.error(f"ERROR: Page not found, is the base_url correct? (base_url={ctx.base_url})")
                        return
                    else:
                        return await response.json()
            else:
                logger.error(f"Invalid mode: {mode}")
                return
    except aiohttp.ClientError as exc:
        logger.error(f"Request failed: {exc}")
        return
    except TimeoutError:
        logger.error(f"Request timed out (no data from the server for {REQUEST_TIMEOUT.sock_read} s): {url}")
        return


async def get_all_data_providers(ctx: MustContext) -> list[dict]:
    """Returns a list of all available data providers.

    Data providers are returned as a dictionary with the following keys:

    - name (str): The name of the data provider.
    - user (str): The user associated with the data provider.
    - description (str): A description of the data provider.
    - searchable (bool): Whether the data provider is searchable.

    Data providers are automatically added to the MustContext object.

    Args:
        ctx (MustContext): The MUST link context.
    Returns:
        A list of data providers as dictionaries.
    """
    response = await must_request(ctx, "/dataproviders")

    logger.debug(response)
    if response is not None:
        ctx.data_providers = response
        return ctx.data_providers
    else:
        return []


async def search_parameter_metadata(
    ctx: MustContext,
    data_provider: str,
    search_str: str,
    search_keys: str = "name",
) -> list[dict]:
    """Search in the given search keys for parameter metadata from a data provider.

    Args:
        ctx (MustContext): The MUST link context.
        data_provider (str): The name of the data provider to search in.
        search_str (str): The search string, can be a limited regex.
        search_keys (str): The fields to search in, separated by commas.

    Returns:
        A list of dictionaries containing parameter metadata for all matches.
    """
    start = ""
    end = ""
    path = f"/dataproviders/{data_provider}/parameters/?mode=SIMPLE&search=true&key={search_keys}&value={search_str}&start={start}&end={end}"

    response = await must_request(ctx, path)
    logger.debug(f"{response=}")

    if response is not None:
        return [{title_to_kebab(field): value for field, value in metadata.items()} for metadata in response]
    else:
        return []


async def get_parameter_metadata(ctx: MustContext, par_name: str) -> list[dict]:
    """Retrieve parameter metadata from all data providers in the context.

    The parameter metadata consists of:

    - Description: parameter mnemonic
    - Data Type: one of UNSIGNED_SMALL_INT, ...
    - First Sample: 'YYYY-MM-DD HH:MM:SS'
    - Last Sample: 'YYYY-MM-DD HH:MM:SS
    - Subsystem: one of TM, ...
    - Id:
    - Unit:
    - Parameter Type:
    - Name: mib name
    - Provider: name of the data provider

    Args:
        ctx (MustContext): The MUST link context.
        par_name (str): The name of the parameter to retrieve metadata for.

    Returns:
        A dictionary containing parameter metadata.
    """

    result = []

    if not ctx.data_providers:
        await get_all_data_providers(ctx)

    for data_provider in ctx.data_providers:
        logger.debug(f"Retrieving metadata for parameter {par_name} from data provider {data_provider}")
        path = f"/dataproviders/{data_provider['name']}/parameters?mode=SIMPLE&search=true&key=name&value={par_name}"

        response = await must_request(ctx, path)
        logger.debug(f"{response=}")

        if response is not None:
            result.extend(
                [{title_to_kebab(field): value for field, value in metadata.items()} for metadata in response]
            )

    return result


def _parameter_cache_key(data_provider: str | None) -> str:
    return data_provider or "__all__"


def _normalize_parameter_metadata(metadata: dict, provider_name: str) -> dict[str, str]:
    """Normalize metadata values for cache storage and UI use."""

    normalized = {str(key): str(value) for key, value in metadata.items() if value is not None}
    normalized.setdefault("provider", provider_name)
    normalized.setdefault("name", "")
    normalized.setdefault("description", normalized.get("name", ""))
    return normalized


def _rows_to_parameter_catalog(rows: list[dict]) -> dict[str, dict[str, str]]:
    catalog: dict[str, dict[str, str]] = {}
    for row in rows:
        provider_name = str(row.get("provider", ""))
        normalized = _normalize_parameter_metadata(row, provider_name)
        parameter_name = normalized.get("name")
        if parameter_name:
            catalog[parameter_name] = normalized
    return catalog


async def _load_parameter_catalog_for_provider(
    ctx: MustContext,
    data_provider: str,
) -> dict[str, dict[str, str]]:
    """Load all parameter metadata for a data provider into memory."""

    matches = await search_parameter_metadata(ctx, data_provider, "", "name,description")
    if not matches:
        matches = await search_parameter_metadata(ctx, data_provider, ".*", "name,description")

    parameters: dict[str, dict[str, str]] = {}
    for metadata in matches:
        normalized = _normalize_parameter_metadata(metadata, data_provider)
        parameter_name = normalized.get("name")
        if parameter_name:
            parameters.setdefault(parameter_name, normalized)

    return dict(sorted(parameters.items()))


async def load_parameter_catalog_async(
    data_provider: str | None = None,
    ctx: MustContext | None = None,
    force_refresh: bool = False,
) -> dict[str, dict[str, str]]:
    """Load parameter metadata from memory, persistent cache, or MUST."""

    cache_key = _parameter_cache_key(data_provider)
    if not force_refresh and cache_key in _PARAMETER_CATALOG_CACHE:
        return _PARAMETER_CATALOG_CACHE[cache_key]

    if not force_refresh:
        cached_rows = await asyncio.to_thread(load_parameter_cache_rows, data_provider=data_provider)
        if cached_rows:
            catalog = _rows_to_parameter_catalog(cached_rows)
            _PARAMETER_CATALOG_CACHE[cache_key] = catalog
            return catalog

    ctx = ctx or await login()
    if not ctx.authenticated:
        return {}

    if data_provider is not None:
        provider_names = [data_provider]
    else:
        if not ctx.data_providers:
            await get_all_data_providers(ctx)
        provider_names = [provider["name"] for provider in ctx.data_providers]

    catalog: dict[str, dict[str, str]] = {}
    for provider_name in provider_names:
        catalog.update(await _load_parameter_catalog_for_provider(ctx, provider_name))

    _PARAMETER_CATALOG_CACHE[cache_key] = dict(sorted(catalog.items()))
    if catalog:
        await asyncio.to_thread(store_parameter_cache_rows, list(catalog.values()))

    return _PARAMETER_CATALOG_CACHE[cache_key]


def load_parameter_catalog(
    data_provider: str | None = None,
    force_refresh: bool = False,
) -> dict[str, dict[str, str]]:
    """Blocking convenience wrapper for `load_parameter_catalog_async()`."""

    return _run_async_blocking(
        lambda: load_parameter_catalog_async(data_provider=data_provider, force_refresh=force_refresh)
    )


async def load_parameter_cache_async(
    data_provider: str | None = None,
    ctx: MustContext | None = None,
    force_refresh: bool = False,
) -> dict[str, str]:
    """Load MUST parameter names and descriptions into an in-memory cache."""

    catalog = await load_parameter_catalog_async(data_provider=data_provider, ctx=ctx, force_refresh=force_refresh)
    return {name: metadata.get("description", "") for name, metadata in catalog.items()}


def load_parameter_cache(
    data_provider: str | None = None,
    force_refresh: bool = False,
) -> dict[str, str]:
    """Blocking convenience wrapper for `load_parameter_cache_async()`."""

    return _run_async_blocking(
        lambda: load_parameter_cache_async(data_provider=data_provider, force_refresh=force_refresh)
    )


def reset_parameter_cache(data_provider: str | None = None) -> None:
    """Reset the in-memory parameter cache for one provider or for all providers."""

    if data_provider is None:
        _PARAMETER_CATALOG_CACHE.clear()
        reset_parameter_cache_db()
        return

    _PARAMETER_CATALOG_CACHE.pop(data_provider, None)
    _PARAMETER_CATALOG_CACHE.pop("__all__", None)
    reset_parameter_cache_db(data_provider=data_provider)


async def _load_pcf_async(profile: MissionProfile | None = None) -> dict[str, dict]:
    """Load the mission's PCF (see `must_tui.mib_source`), cached per mission at module level after the first read.

    Without a `profile` (e.g. a context that didn't come from `login()`), the default mission of the config file is
    used; when that can't be resolved, there is no PCF.
    """

    if profile is None:
        try:
            profile = load_profile()
        except ConfigError as exc:
            logger.warning(f"No MIB for the description_2 search: {exc}")
            return {}

    cached = _PCF_CACHE.get(profile.name)
    if cached is not None:
        return cached

    from must_tui.mib_source import load_mib_async
    from must_tui.plugins import activate_plugin

    activate_plugin(profile)  # it may add MIB source types; a plugin that fails to load is logged, not raised
    result = await load_mib_async(profile)
    _PCF_CACHE[profile.name] = result.pcf
    return result.pcf


async def get_parameter_names_async(
    name_pattern: str,
    data_provider: str | None = None,
    ctx: MustContext | None = None,
    use_cache: bool = True,
) -> dict[str, str]:
    """Return matched parameter names and descriptions from MUST.

    If a data provider is given, the search is limited to that provider.
    Otherwise the search spans all data providers available in the MUST context.

    The search covers the parameter name, description, and the PCF ``description_2`` field
    from the mission's MIB (see `must_tui.mib_source`).
    """

    if use_cache:
        parameters = await load_parameter_cache_async(data_provider=data_provider, ctx=ctx)
        pcf = await _load_pcf_async(ctx.profile if ctx is not None else None)
        try:
            pattern = re.compile(name_pattern, re.IGNORECASE)
        except re.error:
            pattern = re.compile(re.escape(name_pattern), re.IGNORECASE)

        result = {}
        for name, must_description in parameters.items():
            mib_info = pcf.get(name, {})
            description_2 = str(mib_info.get("description_2", ""))
            if not (pattern.search(name) or pattern.search(must_description) or pattern.search(description_2)):
                continue
            if must_description and must_description.casefold() != name.casefold():
                description = must_description
            else:
                description = str(mib_info.get("description", "")).strip() or description_2
            result[name] = description or must_description
        return result

    ctx = ctx or await login()
    if not ctx.authenticated:
        return {}

    if data_provider is not None:
        provider_names = [data_provider]
    else:
        if not ctx.data_providers:
            await get_all_data_providers(ctx)
        provider_names = [provider["name"] for provider in ctx.data_providers]

    parameter_names: dict[str, str] = {}
    for provider_name in provider_names:
        matches = await search_parameter_metadata(ctx, provider_name, name_pattern, "name,description")
        for metadata in matches:
            parameter_name = metadata.get("name")
            description = metadata.get("description")
            if isinstance(parameter_name, str) and parameter_name and isinstance(description, str):
                parameter_names.setdefault(parameter_name, description)

    return dict(sorted(parameter_names.items()))


def get_parameter_names(
    name_pattern: str,
    data_provider: str | None = None,
    use_cache: bool = True,
) -> dict[str, str]:
    """Return matching parameter names and descriptions for use from a Python REPL.

    This is a blocking convenience wrapper around `get_parameter_names_async()`.
    """

    return _run_async_blocking(
        lambda: get_parameter_names_async(name_pattern, data_provider=data_provider, use_cache=use_cache)
    )


def _make_parameter_record(must_metadata: dict[str, str], pcf_info: dict) -> NavigableDict:
    record: dict[str, Any] = {k.replace("-", "_"): v for k, v in must_metadata.items()}
    record.update({f"pcf_{k}": v for k, v in pcf_info.items()})
    return NavigableDict(record)


async def search_parameters_async(
    name_pattern: str,
    data_provider: str | None = None,
    ctx: MustContext | None = None,
    use_cache: bool = True,
) -> list[NavigableDict]:
    """Search for parameters matching a pattern, returning all available metadata.

    Returns a list of NavigableDict entries merging MUST server fields and PCF/MIB fields.
    MUST fields use snake_case keys (e.g. ``first_sample``, ``data_type``).
    PCF/MIB fields are all prefixed with ``pcf_`` (e.g. ``pcf_description_2``, ``pcf_unit``).

    The result is compatible with ``pd.DataFrame(result)`` and supports attribute access
    on individual items (e.g. ``result[0].first_sample``).
    """

    pcf = await _load_pcf_async(ctx.profile if ctx is not None else None)

    try:
        pattern = re.compile(name_pattern, re.IGNORECASE)
    except re.error:
        pattern = re.compile(re.escape(name_pattern), re.IGNORECASE)

    if use_cache:
        catalog = await load_parameter_catalog_async(data_provider=data_provider, ctx=ctx)

        result = []
        for name, must_metadata in catalog.items():
            description = must_metadata.get("description", "")
            mib_info = pcf.get(name, {})
            description_2 = str(mib_info.get("description_2", ""))
            if not (pattern.search(name) or pattern.search(description) or pattern.search(description_2)):
                continue
            result.append(_make_parameter_record(must_metadata, mib_info))
        return result

    ctx = ctx or await login()
    if not ctx.authenticated:
        return []

    if data_provider is not None:
        provider_names = [data_provider]
    else:
        if not ctx.data_providers:
            await get_all_data_providers(ctx)
        provider_names = [provider["name"] for provider in ctx.data_providers]

    seen: dict[str, NavigableDict] = {}
    for provider_name in provider_names:
        matches = await search_parameter_metadata(ctx, provider_name, name_pattern, "name,description")
        for metadata in matches:
            normalized = _normalize_parameter_metadata(metadata, provider_name)
            parameter_name = normalized.get("name")
            if isinstance(parameter_name, str) and parameter_name:
                seen.setdefault(
                    parameter_name,
                    _make_parameter_record(normalized, pcf.get(parameter_name, {})),
                )

    return [seen[k] for k in sorted(seen)]


def search_parameters(
    name_pattern: str,
    data_provider: str | None = None,
    use_cache: bool = True,
) -> list[NavigableDict]:
    """Search for parameters matching a pattern, returning all available metadata.

    This is a blocking convenience wrapper around `search_parameters_async()`.
    """

    return _run_async_blocking(
        lambda: search_parameters_async(name_pattern, data_provider=data_provider, use_cache=use_cache)
    )


def _to_parameter_name_list(parameter_names: str | list[str]) -> list[str]:
    if isinstance(parameter_names, str):
        return [parameter_names]
    return [name for name in parameter_names if isinstance(name, str) and name]


def _normalize_time_range_arg(value: str | datetime.datetime | None) -> str:
    if value is None:
        return ""
    if isinstance(value, datetime.datetime):
        return value.strftime("%Y-%m-%d %H:%M:%S")
    return value


async def get_parameter_series_async(
    parameter_names: str | list[str],
    data_provider: str,
    start: str | datetime.datetime | None = None,
    end: str | datetime.datetime | None = None,
    ctx: MustContext | None = None,
) -> dict[str, list[tuple[datetime.datetime, float | int]]]:
    """Retrieve `(timestamp, value)` samples for one or more parameters.

    This is a REPL-friendly helper around `get_parameter_data()`. If `start`
    and `end` are omitted, the full available range is requested.

    Args:
        parameter_names (str | list[str]): One parameter name or a list of
            parameter names.
        data_provider (str): The MUST data provider name.
        start (str | datetime.datetime | None): Optional start time.
        end (str | datetime.datetime | None): Optional end time.
        ctx (MustContext | None): Optional authenticated MUST context.

    Returns:
        A dictionary keyed by parameter name with a list of `(timestamp, value)`
        tuples.
    """

    async def resolve_time_bounds(par_name: str) -> tuple[str, str]:
        metadata_matches = await search_parameter_metadata(must_ctx, data_provider, par_name, "name")
        metadata = next((item for item in metadata_matches if item.get("name") == par_name), {})

        first_sample = metadata.get("first-sample")
        last_sample = metadata.get("last-sample")

        resolved_start = start_str if start_str else (first_sample if isinstance(first_sample, str) else "")
        resolved_end = end_str if end_str else (last_sample if isinstance(last_sample, str) else "")
        return resolved_start, resolved_end

    ctx = ctx or await login()
    if not ctx.authenticated:
        return {}
    must_ctx: MustContext = ctx

    names = _to_parameter_name_list(parameter_names)
    if not names:
        return {}

    start_str = _normalize_time_range_arg(start)
    end_str = _normalize_time_range_arg(end)

    result: dict[str, list[tuple[datetime.datetime, float | int]]] = {}

    for par_name in names:
        resolved_start, resolved_end = await resolve_time_bounds(par_name)
        samples: list[tuple[datetime.datetime, float | int]] = []
        async for chunk in get_parameter_data(
            must_ctx,
            data_provider,
            par_name,
            resolved_start,
            resolved_end,
            paginated=True,
        ):
            timestamps, values = get_raw_data_with_timestamp(chunk)
            samples.extend(zip(timestamps, values))

        result[par_name] = samples

    return result


def get_parameter_series(
    parameter_names: str | list[str],
    data_provider: str,
    start: str | datetime.datetime | None = None,
    end: str | datetime.datetime | None = None,
    ctx: MustContext | None = None,
) -> dict[str, list[tuple[datetime.datetime, float | int]]]:
    """Blocking convenience wrapper for `get_parameter_series_async()`."""

    return _run_async_blocking(
        lambda: get_parameter_series_async(
            parameter_names=parameter_names,
            data_provider=data_provider,
            start=start,
            end=end,
            ctx=ctx,
        )
    )


async def get_parameter_data(
    ctx: MustContext,
    data_provider: str,
    par_name: str,
    start: str,
    end: str,
    paginated: bool = False,
    truncated: list[bool] | None = None,
):
    """Retrieve parameter data for a parameter from a data provider within a specified time range.

    Each yielded page has the following structure (a page of the paginated endpoint was seen to be the `content`
    list itself, without the surrounding dictionary; `get_raw_data_with_timestamp()` accepts both):

    - content: A list of dictionaries with the following keys:

        - monitoringChecks: None or a dictionary of monitoring checks
        - metadata: A list of `{"key": ..., "value": ...}` items: id, name, description, subsystem, dataType, type,
          complete, unit
        - data: A list of dictionaries with the following keys:

            - date (str): Timestamp in milliseconds since epoch
            - value: The sample value. Checked on 2026-12-09 for one PLATO parameter (DCUA1823, ICU_TERM_1, which
              has a calibration curve in the MIB): floats in engineering units (degC), *not* raw counts.
            - calibratedValue: 'N/A' for every sample of that same response; possibly filled for other parameters
              (not seen yet).

    - cursor: The cursor for pagination, empty string if no more data is available.

    The plain (non-paginated) endpoint has no `limit` parameter of its own -- MUST link's REST API only
    accepts `limit`/`cursor` on `.../data/paginated` -- so `limit` is only sent when `paginated` is True.

    Args:
        ctx (MustContext): The MUST link context.
        data_provider (str): The name of the data provider to retrieve data from.
        par_name (str): The name of the parameter to retrieve data for.
        start (str): The start time in 'YYYY-MM-DD HH:MM:SS' format.
        end (str): The end time in 'YYYY-MM-DD HH:MM:SS' format.
        paginated (bool): Whether to retrieve data in a paginated manner.
        truncated (list[bool] | None): If given (only meaningful when `paginated` is True), `True` is appended
            to it when the MAX_PAGINATION_PAGES safety limit was reached while more data was still available
            (the cursor was non-empty), so the caller knows the returned data is incomplete.

    Returns:
        A dictionary containing the parameter data.

    Example:

        {
            "content": [
                {
                    "monitoringChecks": {
                        "requiredSamples": 0,
                        "useCalibrated": true,
                        "checkInterpretation": "REAL",
                        "checkDefinitions": [
                            {
                                "position": 0,
                                "type": "SOFT",
                                "lowValue": "string",
                                "highValue": "string",
                                "checkParameter": "string",
                                "checkValue": 0
                            }
                        ]
                    },
                    "metadata": [
                        {
                            "key": "string",
                            "value": "string"
                        }
                    ],
                    "data": [
                        {
                            "date": "string",
                            "value": 0,
                            "calibratedValue": "string"
                        }
                    ]
                }
            ],
            "cursor": "string"
        }
    """
    cursor = ""
    count = 0

    # One session for every page of this fetch: must_request() otherwise opens a new TCP+TLS connection per
    # call, which made pagination far slower than the single request it replaced.
    async with aiohttp.ClientSession(timeout=REQUEST_TIMEOUT) as session:
        while True:
            count += 1
            if count > MAX_PAGINATION_PAGES:
                logger.warning(
                    f"Reached the {MAX_PAGINATION_PAGES}-page safety limit while fetching {par_name!r} "
                    f"({MAX_PAGINATION_PAGES * PAGE_SIZE:,} samples); more data was available. Data is incomplete."
                )
                if truncated is not None:
                    truncated.append(True)
                break

            query_params: dict[str, str | int] = {
                "key": "name",
                "values": par_name,
            }
            if paginated:
                query_params["limit"] = PAGE_SIZE
            if start:
                query_params["from"] = start
            if end:
                query_params["to"] = end
            if paginated and cursor:
                query_params["cursor"] = cursor

            path = (
                f"/dataproviders/{data_provider}/parameters/data{'/paginated' if paginated else ''}"
                f"?{urlencode(query_params)}"
            )

            response = await must_request(ctx, path, session=session)
            if VERBOSE_DEBUG:
                logger.debug(f"{response=}")

            if response is not None:
                data = response
                if paginated:
                    cursor = data.get("cursor")
                    logger.debug(f"{count=}, {cursor=}")
                    yield data.get("content", [])
                    if cursor in (None, ""):
                        break
                else:
                    yield data
                    break
            else:
                break


def get_raw_data_with_timestamp(data: dict) -> tuple[list[datetime.datetime], list[float]]:
    """Extract the sample times and `value`s from a page of parameter data.

    Despite the name, the values are MUST's `value` field as is, which was seen to be in engineering units
    (calibrated), not raw counts; see `get_parameter_data()`. `calibratedValue` is not used.

    Args:
        data (dict): A page as yielded by get_parameter_data() (a dictionary with `content`, or that list itself).

    Returns:
        The sample times (datetime objects, naive, in UTC) and the sample values.
    """
    timestamps = []
    values = []

    if isinstance(data, list):
        # If data is a list, assume it's the content list
        data = {"content": data}

    for content in data.get("content", []):
        for entry in content.get("data", []):
            # MUST's sample time is epoch milliseconds; keep it as naive UTC, like every date-time in must-tui
            # (the time ranges sent to MUST are UTC too). A plain fromtimestamp() would give local time, which
            # put the samples outside the plotted range by the local UTC offset.
            timestamp = datetime.datetime.fromtimestamp(int(entry["date"]) / 1000, tz=datetime.timezone.utc).replace(
                tzinfo=None
            )
            value = entry["value"]
            timestamps.append(timestamp)
            values.append(value)

    return timestamps, values


async def _main():
    ctx = await login()
    if ctx.authenticated:
        # start = "2023-01-01 00:00:00"
        start = "2025-12-02 00:00:00"
        end = "2025-12-31 23:59:59"

        providers = await get_all_data_providers(ctx)
        logger.debug(providers)
        if providers:
            for provider in providers:
                logger.info(
                    f"Provider: {provider['name']} (user: {provider['user']}, description: {provider.get('description', 'N/A')})"
                )
        else:
            logger.error("Failed to retrieve data providers.")

        metadata = await get_parameter_metadata(ctx, r"CNAA0965")
        logger.info(f"Parameter metadata: {metadata}")

        metadata = await search_parameter_metadata(ctx, "PLATO", r"CNAA095.*", "name,description")
        logger.info(f"Search results: {metadata}")

        async for data in get_parameter_data(ctx, "PLATO", r"CNAA0965", start, end, paginated=True):
            # logger.debug(f"Data response: {data['content'][0]['data']}")
            # rich.print(data)
            # data = data["content"][0]["data"]  # this is a list of dictionaries with (date, value, calibratedValue) keys
            # logger.info(
            #     f"Parameter data: \n{
            #         '\n'.join(
            #             [
            #                 f'{datetime.datetime.fromtimestamp(int(entry["date"]) / 1000)}, {entry["value"]}'
            #                 for entry in data
            #             ]
            #         )
            #     }"
            # )
            raw_data = get_raw_data_with_timestamp(data)
            # logger.info(f"Raw data with timestamps: {raw_data}")
            logger.info(f"Data length: {len(raw_data[0])} timestamps, {len(raw_data[1])} values")
    else:
        logger.error("Authentication failed. Please check your credentials.")


if __name__ == "__main__":
    logging.basicConfig(level=logging.DEBUG)
    asyncio.run(_main())
