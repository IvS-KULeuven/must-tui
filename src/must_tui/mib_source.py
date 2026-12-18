"""Loading a mission's MIB (for now its PCF, `pcf.dat`) from where the mission profile says it comes from.

The profile's `mib_sources` (config `missions.<name>.mib`: one source or a list, or `MUST_TUI_MIB_SOURCE`) are loaded
one by one and merged in order: for a parameter in several sources, the last one wins. A source is:

- **A local path** (or a `file://` URL): a `pcf.dat` file, a directory containing one, or a `.tar`, `.tar.gz`/`.tgz`
  or `.zip` archive with a `pcf.dat` somewhere inside (the first member named `pcf.dat`, case-insensitive). It is
  read directly every time, nothing is cached.
- **An `http://` or `https://` URL** of such a file or archive. A downloaded copy is kept in
  `$XDG_CACHE_HOME/must-tui/mib/<mission>/<hash of the source>/pcf.dat` (with `meta.json`) and used until it is
  older than the source's `max_age`; then it is fetched again (conditionally, with the ETag / Last-Modified of the
  copy). When that fails, the cached copy keeps being used, with a warning.
- **Other schemes** can be added with `register_mib_fetcher()` (e.g. by a mission plugin, or later `sftp://`).

Without sources, or when none of them can be loaded, there is no MIB, which only means the parameter info panel and
the descriptions stay empty. must-tui no longer bundles a PCF: the one it used to bundle was an old PLATO MIB of
unknown origin and version.
"""

from __future__ import annotations

import asyncio
import collections
import datetime
import hashlib
import io
import json
import os
import tarfile
import zipfile
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Any
from urllib.parse import unquote, urlparse

import aiohttp
from egse.log import logger

from must_tui.mib import parse_pcf_lines, parse_vdf_lines, read_pcf
from must_tui.profile import MibSourceSpec, MissionProfile

PCF_FILE_NAME = "pcf.dat"
VDF_FILE_NAME = "vdf.dat"

MIB_FETCH_TIMEOUT = aiohttp.ClientTimeout(total=300, sock_connect=30, sock_read=60)
"""Timeout for downloading the MIB: a PCF is a few MB, an archive of the whole MIB can be larger."""

ARCHIVE_SUFFIXES = (".tar", ".tar.gz", ".tgz", ".zip")


@dataclass
class FetchResult:
    """What a fetcher got: the source's bytes, or `content=None` when the cached copy is still current (HTTP 304)."""

    content: bytes | None
    etag: str | None = None
    last_modified: str | None = None
    location: str | None = None
    """Optional: where the fetcher found the MIB, for the user (e.g. the file a plugin picked for its source);
    shown by F9 as "Fetched from". Read with `getattr`, so a plugin's own result class may leave it out."""


MibFetcher = Callable[[str, dict[str, Any]], Awaitable[FetchResult]]
"""`fetcher(source, cached_meta) -> FetchResult`. `cached_meta` is the cached copy's `meta.json` content (empty when
there is none) for a conditional request. Raises on failure (any `Exception`; the cached copy is then used)."""


@dataclass
class MibLoadResult:
    """The loaded PCF and where it came from: for one source, or merged from several (see `parts`)."""

    pcf: dict[str, dict] = field(default_factory=dict)
    """`read_pcf()`'s `"pcf"` part: MIB name → PCF fields. Empty when there is no MIB."""
    origin: str = "none"
    """`"local"` (read from a local source), `"downloaded"`, `"cache"` or `"none"`; for a merged result the origins
    of the parts that loaded, joined with `+` (e.g. `"cache+local"`)."""
    source: str | None = None
    """The configured source (one source only), or `None`."""
    fetched_at: datetime.datetime | None = None
    """For `"downloaded"`/`"cache"`: when the copy was downloaded (or last confirmed current), timezone-aware UTC."""
    stale: bool = False
    """A cached copy older than its `max_age` was returned without trying to fetch (see `allow_stale`); merged:
    any part."""
    warning: str | None = None
    """Why a configured source wasn't (fully) used (shown to the user), or `None`; merged: all parts' warnings."""
    parts: list[MibLoadResult] = field(default_factory=list)
    """For a merged result: the result per source, in the configured order."""
    location: str | None = None
    """The file the PCF was read from: a path, `<archive> → <member>`, or the cached copy of a remote source."""
    fetched_from: str | None = None
    """For a remote source: where the fetcher found the MIB (`FetchResult.location`, `→ <member>` for an archive),
    kept with the cached copy; `None` when the fetcher didn't say."""
    modified_at: datetime.datetime | None = None
    """For a local source: the modification time of the file read (the archive for an archive), UTC."""
    version: dict[str, str] | None = None
    """The MIB's `vdf.dat` version record (see `mib.parse_vdf_lines()`), when the source has one."""
    loaded_at: datetime.datetime | None = None
    """When `load_mib_async()` produced this result, UTC."""


_FETCHERS: dict[str, MibFetcher] = {}


def register_mib_fetcher(scheme: str, fetcher: MibFetcher) -> None:
    """Make `fetcher` handle MIB sources with URL scheme `scheme` (e.g. `"sftp"`), downloaded into the cache."""

    _FETCHERS[scheme.lower()] = fetcher


def get_mib_cache_dir(mission: str, source: str) -> Path:
    """Return `$XDG_CACHE_HOME/must-tui/mib/<mission>/<hash>/` (default `~/.cache/...`) for a remote source."""

    cache_root = Path(os.getenv("XDG_CACHE_HOME", Path.home() / ".cache")) / "must-tui"
    return cache_root / "mib" / mission / hashlib.sha256(source.encode("utf-8")).hexdigest()[:16]


def _utc_now() -> datetime.datetime:
    return datetime.datetime.now(datetime.timezone.utc)


def _scheme(source: str) -> str:
    """The URL scheme of `source`, or `""` for a local path (also for a Windows drive letter like `C:`)."""

    scheme = urlparse(source).scheme.lower()
    return "" if len(scheme) <= 1 else scheme


def _local_path(source: str) -> Path:
    if _scheme(source) == "file":
        return Path(unquote(urlparse(source).path))
    return Path(source).expanduser()


def _source_type_hint(source: str, exc: Exception) -> str:
    """For a missing local file that looks like a mistyped source type (`pcot_cal:`, `htps:/…`): the known types."""

    if not isinstance(exc, FileNotFoundError) or ":" not in source.split("/", 1)[0] or _scheme(source):
        return ""
    known = ", ".join(f"{scheme}:" for scheme in sorted(_FETCHERS))
    return (f". If {source.split(':', 1)[0]}: was meant as a source type: the known ones are {known} (a plugin "
            "adds its own; letters, digits, + - . only, no _)")


def _is_archive(name: str) -> bool:
    return name.lower().endswith(ARCHIVE_SUFFIXES)


def _archive_kind(content: bytes, name: str) -> str | None:
    """`"zip"` or `"tar"` (also compressed) when `content` is an archive, else `None` (a plain PCF). By `name`'s
    suffix, else by the content's first bytes: a fetcher's source need not end in `.zip` (e.g. a plugin's
    `pcot-cal:`), and a PCF is text, which never starts like a zip, gzip, bzip2 or xz file."""

    lower = name.lower()
    if lower.endswith(".zip"):
        return "zip"
    if _is_archive(lower):
        return "tar"
    if content.startswith((b"PK\x03\x04", b"PK\x05\x06")):
        return "zip"
    if content.startswith((b"\x1f\x8b", b"BZh", b"\xfd7zXZ\x00")) or content[257:262] == b"ustar":
        return "tar"
    return None


def _archive_members(content: bytes, name: str) -> list[tuple[str, Callable[[], bytes]]]:
    """The files in archive `content` as `(member name, reader)`, in archive order. Raises `ValueError`."""

    try:
        if _archive_kind(content, name) == "zip":
            archive = zipfile.ZipFile(io.BytesIO(content))
            return [
                (info.filename, lambda info=info: archive.read(info))
                for info in archive.infolist()
                if not info.is_dir()
            ]
        archive = tarfile.open(fileobj=io.BytesIO(content), mode="r:*")

        def read(member):
            extracted = archive.extractfile(member)
            if extracted is None:
                raise ValueError(f"Cannot read {member.name} from the MIB archive {name}.")
            return extracted.read()

        return [(member.name, lambda member=member: read(member)) for member in archive.getmembers() if member.isfile()]
    except (zipfile.BadZipFile, tarfile.TarError, OSError, EOFError) as exc:
        raise ValueError(f"Cannot read the MIB archive {name}: {exc}") from exc


def extract_mib_files(content: bytes, name: str) -> tuple[bytes, str | None, bytes | None]:
    """Return `(pcf bytes, pcf member name, vdf bytes)` from `content`: an archive when `name` says so, else the PCF.

    In an archive, the PCF is the first member named `pcf.dat` (case-insensitive), and the `vdf.dat` is the one next
    to it (`None` when there is none). Members are only read in memory, never extracted to disk, so archive paths
    can't write outside the cache. For a plain PCF, the member name and vdf are `None`.

    Raises:
        ValueError: when an archive has no `pcf.dat`, or can't be read.
    """

    if _archive_kind(content, name) is None:
        return content, None, None
    try:
        members = _archive_members(content, name)
        for member_name, read in members:
            if PurePosixPath(member_name).name.lower() == PCF_FILE_NAME:
                parent = PurePosixPath(member_name).parent
                vdf = next(
                    (
                        read_vdf()
                        for other, read_vdf in members
                        if PurePosixPath(other).parent == parent and PurePosixPath(other).name.lower() == VDF_FILE_NAME
                    ),
                    None,
                )
                return read(), member_name, vdf
    except (zipfile.BadZipFile, tarfile.TarError, OSError, EOFError) as exc:
        raise ValueError(f"Cannot read the MIB archive {name}: {exc}") from exc
    raise ValueError(f"The MIB archive {name} contains no {PCF_FILE_NAME}.")


def extract_pcf(content: bytes, name: str) -> bytes:
    """Return the `pcf.dat` bytes from `content`: the file itself, or its member when `name` is an archive.

    Raises:
        ValueError: when an archive has no `pcf.dat`, or can't be read.
    """

    return extract_mib_files(content, name)[0]


def parse_vdf_bytes(content: bytes | None) -> dict[str, str] | None:
    """Parse `vdf.dat` bytes (see `mib.parse_vdf_lines()`); `None` when there are none or they can't be decoded."""

    if content is None:
        return None
    try:
        return parse_vdf_lines(content.decode("utf-8").splitlines())
    except UnicodeDecodeError:
        return None


def parse_pcf_bytes(content: bytes) -> dict[str, dict]:
    """Parse PCF bytes (UTF-8) into `read_pcf()`'s `"pcf"` part. Raises `ValueError` when it isn't a valid PCF."""

    pcf = parse_pcf_lines(content.decode("utf-8").splitlines(keepends=True))["pcf"]
    if not pcf:
        raise ValueError("The PCF is empty.")
    return pcf


def _mtime(path: Path) -> datetime.datetime:
    return datetime.datetime.fromtimestamp(path.stat().st_mtime, tz=datetime.timezone.utc)


async def _read_local(source: str) -> MibLoadResult:
    """Read the PCF (and the version, when there is a `vdf.dat`) from a local file, directory or archive."""

    path = _local_path(source)
    if path.is_dir():
        path = path / PCF_FILE_NAME
    if _is_archive(path.name):
        content = await asyncio.to_thread(path.read_bytes)
        pcf_content, member, vdf_content = await asyncio.to_thread(extract_mib_files, content, path.name)
        pcf = await asyncio.to_thread(parse_pcf_bytes, pcf_content)
        return MibLoadResult(
            pcf=pcf,
            origin="local",
            source=source,
            location=f"{path.resolve()} → {member}",
            modified_at=_mtime(path),
            version=parse_vdf_bytes(vdf_content),
        )
    pcf = (await read_pcf(path))["pcf"]
    if not pcf:
        raise ValueError(f"The PCF {path} is empty.")
    vdf_path = path.with_name(VDF_FILE_NAME)
    vdf_content = await asyncio.to_thread(vdf_path.read_bytes) if vdf_path.is_file() else None
    return MibLoadResult(
        pcf=pcf,
        origin="local",
        source=source,
        location=str(path.resolve()),
        modified_at=_mtime(path),
        version=parse_vdf_bytes(vdf_content),
    )


async def fetch_http(source: str, cached_meta: dict[str, Any]) -> FetchResult:
    """Download `source` over HTTP(S), conditionally when the cached copy has an ETag or Last-Modified."""

    headers = {}
    if cached_meta.get("etag"):
        headers["If-None-Match"] = cached_meta["etag"]
    if cached_meta.get("last_modified"):
        headers["If-Modified-Since"] = cached_meta["last_modified"]

    async with aiohttp.ClientSession(timeout=MIB_FETCH_TIMEOUT) as session:
        async with session.get(source, headers=headers) as response:
            if response.status == 304 and cached_meta:
                return FetchResult(None, cached_meta.get("etag"), cached_meta.get("last_modified"))
            response.raise_for_status()
            content = await response.read()
            return FetchResult(content, response.headers.get("ETag"), response.headers.get("Last-Modified"))


register_mib_fetcher("http", fetch_http)
register_mib_fetcher("https", fetch_http)


def _read_cache_meta(cache_dir: Path) -> dict[str, Any]:
    try:
        meta = json.loads((cache_dir / "meta.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return meta if isinstance(meta, dict) else {}


def _cache_fetched_at(meta: dict[str, Any]) -> datetime.datetime | None:
    try:
        fetched_at = datetime.datetime.fromisoformat(meta["fetched_at"])
    except (KeyError, TypeError, ValueError):
        return None
    return fetched_at if fetched_at.tzinfo is not None else fetched_at.replace(tzinfo=datetime.timezone.utc)


def _write_cache(cache_dir: Path, pcf_content: bytes | None, meta: dict[str, Any]) -> None:
    """Write the PCF (unless `None`: only `meta.json` is updated) and `meta.json`, each via a temp file + rename."""

    cache_dir.mkdir(parents=True, exist_ok=True)
    if pcf_content is not None:
        tmp_pcf = cache_dir / (PCF_FILE_NAME + ".tmp")
        tmp_pcf.write_bytes(pcf_content)
        tmp_pcf.replace(cache_dir / PCF_FILE_NAME)
    tmp_meta = cache_dir / "meta.json.tmp"
    tmp_meta.write_text(json.dumps(meta, indent=2) + "\n", encoding="utf-8")
    tmp_meta.replace(cache_dir / "meta.json")


async def _load_cached(cache_dir: Path) -> dict[str, dict]:
    return await asyncio.to_thread(parse_pcf_bytes, (cache_dir / PCF_FILE_NAME).read_bytes())


REMOVED_BUNDLED_SOURCE = "bundled"
"""The source name of the PCF that must-tui used to bundle; it now gives a warning saying it was removed."""


def _failed(source: str, warning: str) -> MibLoadResult:
    logger.warning(warning)
    return MibLoadResult(source=source, warning=warning)


def _remote_result(
    pcf: dict[str, dict],
    origin: str,
    source: str,
    fetched_at: datetime.datetime,
    cache_dir: Path,
    meta: dict[str, Any],
    stale: bool = False,
    warning: str | None = None,
) -> MibLoadResult:
    """A result for a remote source, read from (or just written to) its cached copy in `cache_dir`."""

    location = str(cache_dir / PCF_FILE_NAME)
    member = meta.get("member")
    fetched_from = meta.get("location") if isinstance(meta.get("location"), str) else None
    if member:
        fetched_from = f"{fetched_from} → {member}" if fetched_from else None
        if fetched_from is None:
            location += f" (from {member})"
    version = meta.get("vdf") if isinstance(meta.get("vdf"), dict) else None
    return MibLoadResult(
        pcf,
        origin,
        source,
        fetched_at,
        stale=stale,
        warning=warning,
        location=location,
        version=version,
        fetched_from=fetched_from,
    )


async def _load_source(
    mission: str,
    spec: MibSourceSpec,
    force_refresh: bool,
    allow_stale: bool,
) -> MibLoadResult:
    """Load one source (see the module docstring). On failure: an empty result with a `warning`, never raises."""

    source = spec.source
    if source.lower() == REMOVED_BUNDLED_SOURCE:
        return _failed(
            source,
            f"MIB source '{source}': must-tui no longer bundles a PCF (it was an old MIB of unknown version). "
            "Remove it from mib in the config file and point mib at your mission's MIB.",
        )

    scheme = _scheme(source)
    if scheme in ("", "file"):
        try:
            return await _read_local(source)
        except (OSError, ValueError) as exc:
            return _failed(source, f"Could not read the MIB from {source}: {exc}{_source_type_hint(source, exc)}")

    fetcher = _FETCHERS.get(scheme)
    if fetcher is None:
        return _failed(source, f"Unsupported MIB source {source}: no support for '{scheme}://'.")

    cache_dir = get_mib_cache_dir(mission, source)
    meta = _read_cache_meta(cache_dir)
    if meta.get("source") != source:
        meta = {}  # not a copy of this source (a hash collision, or an unusable meta.json): ignore it
    fetched_at = _cache_fetched_at(meta)
    has_cache = fetched_at is not None and (cache_dir / PCF_FILE_NAME).is_file()

    if has_cache and not force_refresh:
        fresh = _utc_now() - fetched_at <= spec.max_age
        if fresh or allow_stale:
            try:
                pcf = await _load_cached(cache_dir)
            except (OSError, ValueError, UnicodeDecodeError) as exc:
                logger.warning(f"The cached MIB in {cache_dir} is unusable, fetching it again: {exc}")
                has_cache = False
            else:
                return _remote_result(pcf, "cache", source, fetched_at, cache_dir, meta, stale=not fresh)

    try:
        result = await fetcher(source, meta if has_cache else {})
        now = _utc_now()
        if result.content is None:  # not modified: the cached copy is current
            pcf = await _load_cached(cache_dir)
            pcf_content = None
            member, version = meta.get("member"), meta.get("vdf")
        else:
            pcf_content, member, vdf_content = await asyncio.to_thread(
                extract_mib_files, result.content, urlparse(source).path
            )
            pcf = await asyncio.to_thread(parse_pcf_bytes, pcf_content)
            version = parse_vdf_bytes(vdf_content)
        new_meta = {
            "source": source,
            "fetched_at": now.isoformat(),
            "etag": result.etag,
            "last_modified": result.last_modified,
            "sha256": hashlib.sha256(pcf_content).hexdigest() if pcf_content is not None else meta.get("sha256"),
            "member": member,
            "vdf": version,
            "location": getattr(result, "location", None) or (meta.get("location") if result.content is None else None),
        }
        try:
            await asyncio.to_thread(_write_cache, cache_dir, pcf_content, new_meta)
        except OSError as exc:
            logger.warning(f"Could not cache the MIB in {cache_dir}: {exc}")
        logger.info(f"Loaded the MIB ({len(pcf)} PCF entries) from {source}.")
        return _remote_result(pcf, "downloaded", source, now, cache_dir, new_meta)
    except Exception as exc:  # any fetcher failure (network, HTTP status, bad content): fall back
        reason = f"Could not fetch the MIB from {source}: {exc}"

    if has_cache:
        try:
            pcf = await _load_cached(cache_dir)
        except (OSError, ValueError, UnicodeDecodeError) as exc:
            reason += f"; the cached copy is unusable too: {exc}"
        else:
            warning = f"{reason}. Using the copy from {fetched_at:%Y-%m-%d %H:%M} UTC."
            logger.warning(warning)
            return _remote_result(pcf, "cache", source, fetched_at, cache_dir, meta, warning=warning)

    return _failed(source, reason)


async def load_mib_async(
    profile: MissionProfile,
    force_refresh: bool = False,
    allow_stale: bool = False,
) -> MibLoadResult:
    """Load and merge the PCFs of `profile`'s MIB sources (see the module docstring). Never raises for a source.

    Args:
        profile: The mission profile, with its `mib_sources`.
        force_refresh: Fetch remote sources even when their cached copy is fresh.
        allow_stale: Return a cached copy that is older than its `max_age` (marked `stale=True`) instead of fetching
            it first, so the caller can start with it and refresh in the background. Ignored with `force_refresh`.

    Returns:
        With one source, that source's result; with several, the merged result with the per-source results in
        `parts`. When no source loads (or none is configured), a result with an empty `pcf` and origin `"none"`.
    """

    parts = [
        await _load_source(profile.name, spec, force_refresh, allow_stale) for spec in profile.mib_sources
    ]
    warnings = [part.warning for part in parts if part.warning]
    loaded = [part for part in parts if part.pcf]

    now = _utc_now()
    if not loaded:
        return MibLoadResult(
            origin="none",
            source=parts[0].source if len(parts) == 1 else None,
            warning="\n".join(warnings) or None,
            parts=parts if len(parts) > 1 else [],
            loaded_at=now,
        )
    if len(parts) == 1:
        parts[0].loaded_at = now
        return parts[0]

    merged: dict[str, dict] = {}
    for part in loaded:
        merged.update(part.pcf)
    fetch_times = [part.fetched_at for part in loaded if part.fetched_at is not None]
    return MibLoadResult(
        pcf=merged,
        origin="+".join(part.origin for part in loaded),
        fetched_at=min(fetch_times) if fetch_times else None,
        stale=any(part.stale for part in loaded),
        warning="\n".join(warnings) or None,
        parts=parts,
        loaded_at=now,
    )


def format_mib_status(result: MibLoadResult) -> str:
    """A short description for the status bar, e.g. `MIB: 71,113 (downloaded)` or `MIB: none`."""

    if not result.pcf:
        return "MIB: none"
    return f"MIB: {len(result.pcf):,} ({result.origin}{', stale' if result.stale else ''})"


@dataclass
class MibSourceOverview:
    """How one loaded source contributes to the merged MIB (see `mib_overview()`)."""

    position: int
    """1-based position in the merge order."""
    result: MibLoadResult
    """The source's own load result."""
    entries: int = 0
    """PCF entries in this source."""
    overrides: int = 0
    """Entries that are also in an earlier source, which this one replaces."""
    overrides_changed: int = 0
    """Of `overrides`: those whose fields differ from what the earlier source(s) had."""
    replaced_later: int = 0
    """Entries that a later source replaces."""
    unique: int = 0
    """Entries that are in no other source."""
    changed_fields: dict[str, int] = field(default_factory=dict)
    """Of `overrides_changed`: per PCF field, in how many entries it differs, most first."""

    @property
    def used(self) -> int:
        """Entries of this source that are in the merged MIB."""

        return self.entries - self.replaced_later


def mib_overview(result: MibLoadResult) -> list[MibSourceOverview]:
    """Per source (in merge order): its entries and how they override, or are overridden by, the other sources.

    For a single source that is one entry; sources that failed to load are included with
    0 entries.
    """

    parts = result.parts or ([result] if result.pcf or result.source else [])
    key_sets = [set(part.pcf) for part in parts]
    overview = []
    merged: dict[str, dict] = {}
    for index, part in enumerate(parts):
        keys = key_sets[index]
        earlier = keys & merged.keys()
        later = set().union(*key_sets[index + 1 :]) if index + 1 < len(parts) else set()
        others = set().union(*(other for i, other in enumerate(key_sets) if i != index))
        changed = [key for key in earlier if part.pcf[key] != merged[key]]
        field_counts = collections.Counter(
            name
            for key in changed
            for name in part.pcf[key].keys() | merged[key].keys()
            if part.pcf[key].get(name) != merged[key].get(name)
        )
        overview.append(
            MibSourceOverview(
                position=index + 1,
                result=part,
                entries=len(keys),
                overrides=len(earlier),
                overrides_changed=len(changed),
                changed_fields=dict(field_counts.most_common()),
                replaced_later=len(keys & later),
                unique=len(keys - others),
            )
        )
        merged.update(part.pcf)
    return overview


def _format_time(moment: datetime.datetime | None) -> str:
    return f"{moment:%Y-%m-%d %H:%M:%S} UTC" if moment is not None else "–"


def _format_version(version: dict[str, str] | None) -> str:
    if not version:
        return "unknown (no `vdf.dat`)"
    labels = {"name": "name", "comment": "comment", "domain_id": "domain", "release": "release", "issue": "issue"}
    return ", ".join(f"{labels[key]} `{value}`" for key, value in version.items() if value)


_ORIGIN_DESCRIPTIONS = {
    "local": "local file, read at startup",
    "downloaded": "downloaded",
    "cache": "cached copy of a download",
    "none": "not loaded",
}


def _escape_cell(text: str) -> str:
    return text.replace("|", "\\|").replace("\n", " ")


def _table(rows: list[tuple[str, str]]) -> list[str]:
    """A two-column Markdown table whose first row is the header (an empty header row would show as a blank row)."""

    (first_label, first_value), *rest = rows
    lines = [f"| {first_label} | {_escape_cell(first_value)} |", "|---|---|"]
    lines.extend(f"| {label} | {_escape_cell(value)} |" for label, value in rest)
    return [*lines, ""]


TUI_REFRESH_HINT = "Press F5 to fetch remote sources again."
"""How to fetch the MIB again, in the TUI (the default of `mib_info_markdown()`)."""


def mib_info_markdown(profile: MissionProfile, result: MibLoadResult, refresh_hint: str = TUI_REFRESH_HINT) -> str:
    """The MIB info dialog's text: what is loaded, from where, which version, and which source overrides which.
    `refresh_hint` says how to fetch remote sources again in the front-end showing it."""

    # No **bold** or `code` with text right after it: Textual's Markdown widget drops the space that follows
    # ("Mission:plato", "darc28,927"). Punctuation right after it is fine.
    lines = ["# MIB", ""]
    entries = f"{len(result.pcf):,}" if result.pcf else "none — the parameter info panel stays empty"
    lines.extend(
        _table(
            [
                ("Mission", f"{profile.name} (data provider `{profile.data_provider}`)"),
                ("PCF entries", entries),
                ("Loaded", _format_time(result.loaded_at)),
            ]
        )
    )

    if not profile.mib_sources:
        lines.append("No MIB source is configured for this mission: set mib in its entry of the config file.")
        lines.append("")

    overview = mib_overview(result)
    if len(overview) > 1:
        lines.append(
            "The sources are merged in this order: for a parameter that is in several sources, the later source "
            "wins."
        )
        lines.append("")

    for item in overview:
        part = item.result
        title = part.source or "–"
        lines.append(f"## {item.position}. {title}" if len(overview) > 1 else f"## {title}")
        lines.append("")
        rows = [("Type", _ORIGIN_DESCRIPTIONS.get(part.origin, part.origin) + (" (stale)" if part.stale else ""))]
        if part.fetched_from:
            rows.append(("Fetched from", f"`{part.fetched_from}`"))
        if part.location:
            label = "Cached copy" if part.origin in ("downloaded", "cache") else "File"
            rows.append((label, f"`{part.location}`"))
        if part.modified_at is not None:
            rows.append(("File modified", _format_time(part.modified_at)))
        if part.fetched_at is not None:
            rows.append(("Downloaded", _format_time(part.fetched_at)))
        if part.pcf or part.origin != "none":
            rows.append(("Version", _format_version(part.version)))
        rows.append(("PCF entries", f"{item.entries:,}"))
        if len(overview) > 1 and item.entries:
            rows.append(("Used", f"{item.used:,}" + (" (all)" if item.used == item.entries else "")))
            if item.position > 1:
                rows.append(
                    (
                        "Overrides earlier sources",
                        f"{item.overrides:,} entries, of which {item.overrides_changed:,} with different values",
                    )
                )
            if item.changed_fields:
                rows.append(
                    (
                        "Fields that differ",
                        ", ".join(f"{name}: {count:,}" for name, count in item.changed_fields.items()),
                    )
                )
            if item.replaced_later:
                rows.append(("Overridden by later sources", f"{item.replaced_later:,} entries"))
            rows.append(("Only in this source", f"{item.unique:,}"))
        if part.warning:
            rows.append(("Warning", part.warning))
        lines.extend(_table(rows))

    lines.append(f"{refresh_hint} The sources are set with mib in the mission's entry of the config file.")
    return "\n".join(lines) + "\n"
