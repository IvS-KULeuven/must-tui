"""Loading the MIB (PCF) from a mission's configured source: local, HTTP with a cache, and the fallbacks."""

import asyncio
import datetime
import io
import json
import tarfile
import zipfile

import pytest
from aiohttp import web

import must_tui.mib_source as mib_source
from must_tui.mib_source import (
    MibLoadResult,
    extract_pcf,
    format_mib_status,
    get_mib_cache_dir,
    load_mib_async,
    parse_pcf_bytes,
)
from must_tui.profile import ConfigError, MibSourceSpec, MissionProfile, profile_from_config


def pcf_line(name: str, mnemonic: str, description_2: str = "long description") -> str:
    fields = [name, mnemonic, "1", "degC"] + [""] * 19 + [description_2]
    assert len(fields) == 24
    return "\t".join(fields) + "\n"


PCF_V1 = (pcf_line("XYZ00001", "TEMP_A") + pcf_line("XYZ00002", "TEMP_B")).encode()
PCF_V2 = (PCF_V1.decode() + pcf_line("XYZ00003", "TEMP_C")).encode()


def profile(*sources, data_provider="ARIEL", max_age=datetime.timedelta(days=1)) -> MissionProfile:
    specs = tuple(MibSourceSpec(source, max_age) for source in sources if source is not None)
    return MissionProfile(name="ariel", data_provider=data_provider, mib_sources=specs)


def cache_dir(source="test://host/pcf.dat"):
    return get_mib_cache_dir("ariel", source)


def load(prof, **kwargs) -> MibLoadResult:
    return asyncio.run(load_mib_async(prof, **kwargs))


def tar_gz(members: dict[str, bytes]) -> bytes:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
        for name, content in members.items():
            info = tarfile.TarInfo(name)
            info.size = len(content)
            archive.addfile(info, io.BytesIO(content))
    return buffer.getvalue()


def zip_bytes(members: dict[str, bytes]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, content in members.items():
            archive.writestr(name, content)
    return buffer.getvalue()


# --- profile settings ---------------------------------------------------------------------------------------------


def test_profile_reads_mib_source_and_max_age():
    config = {"missions": {"ariel": {"data_provider": "ARIEL", "mib": {"source": "/m", "max_age_hours": 2}}}}
    prof = profile_from_config(config)
    assert prof.mib_sources == (MibSourceSpec("/m", datetime.timedelta(hours=2)),)


def test_profile_mib_as_a_plain_string_and_env_override(monkeypatch):
    config = {"missions": {"ariel": {"data_provider": "ARIEL", "mib": "https://x/pcf.dat"}}}
    assert profile_from_config(config).mib_sources == (MibSourceSpec("https://x/pcf.dat"),)
    monkeypatch.setenv("MUST_TUI_MIB_SOURCE", "/base; /other")
    assert [spec.source for spec in profile_from_config(config).mib_sources] == ["/base", "/other"]


def test_legacy_profile_reads_a_top_level_mib():
    assert profile_from_config({"mib": "/m"}).mib_sources == (MibSourceSpec("/m"),)


def test_profile_reads_a_list_of_mib_sources_in_order():
    mib = ["/base", {"source": "https://x/mib.zip", "max_age_hours": 6}]
    prof = profile_from_config({"missions": {"plato": {"data_provider": "PLATO", "mib": mib}}})
    assert prof.mib_sources == (
        MibSourceSpec("/base"),
        MibSourceSpec("https://x/mib.zip", datetime.timedelta(hours=6)),
    )


@pytest.mark.parametrize(
    "mib",
    [3, {"source": 3}, {"source": "/m", "max_age_hours": -1}, {"source": "/m", "max_age_hours": "1"}, {}, ["/m", 3]],
)
def test_profile_rejects_invalid_mib_settings(mib):
    with pytest.raises(ConfigError, match="(?i)mib"):
        profile_from_config({"missions": {"ariel": {"data_provider": "ARIEL", "mib": mib}}})


# --- parsing and archives -----------------------------------------------------------------------------------------


def test_parse_pcf_bytes_rejects_wrong_field_count_and_empty_content():
    with pytest.raises(ValueError, match="fields"):
        parse_pcf_bytes(b"not\ta\tpcf\n")
    with pytest.raises(ValueError, match="empty"):
        parse_pcf_bytes(b"\n")


def test_extract_pcf_from_archives_by_member_name():
    assert extract_pcf(tar_gz({"mib/README": b"x", "mib/PCF.DAT": PCF_V1}), "mib.tar.gz") == PCF_V1
    assert extract_pcf(zip_bytes({"a/pcf.dat": PCF_V1}), "MIB.ZIP") == PCF_V1
    assert extract_pcf(PCF_V1, "pcf.dat") == PCF_V1
    with pytest.raises(ValueError, match="contains no pcf.dat"):
        extract_pcf(zip_bytes({"other.dat": b""}), "mib.zip")
    with pytest.raises(ValueError, match="Cannot read"):
        extract_pcf(b"garbage", "mib.zip")


# --- local sources ------------------------------------------------------------------------------------------------


def test_local_file_directory_file_url_and_archive(tmp_path):
    (tmp_path / "pcf.dat").write_bytes(PCF_V1)
    (tmp_path / "mib.tgz").write_bytes(tar_gz({"x/pcf.dat": PCF_V2}))

    for source in (str(tmp_path / "pcf.dat"), str(tmp_path), (tmp_path / "pcf.dat").as_uri()):
        result = load(profile(source))
        assert result.origin == "local"
        assert set(result.pcf) == {"XYZ00001", "XYZ00002"}
        assert result.pcf["XYZ00001"]["description"] == "TEMP_A"
    assert len(load(profile(str(tmp_path / "mib.tgz"))).pcf) == 3
    assert not (get_mib_cache_dir("ariel", "x").parent).exists()  # local sources are not cached


def test_missing_local_source_warns_and_has_no_mib_for_another_mission(tmp_path):
    result = load(profile(str(tmp_path / "missing.dat")))
    assert result.origin == "none"
    assert result.pcf == {}
    assert "Could not read the MIB" in result.warning


@pytest.mark.parametrize("data_provider", ["ARIEL", "PLATO"])
def test_no_source_means_no_mib_for_any_mission(data_provider):
    result = load(profile(None, data_provider=data_provider))
    assert result.origin == "none"
    assert result.pcf == {}
    assert result.warning is None


def test_failing_source_means_no_mib_also_for_plato(tmp_path):
    result = load(profile(str(tmp_path / "missing.dat"), data_provider="PLATO"))
    assert result.origin == "none"
    assert result.pcf == {}
    assert "missing.dat" in result.warning


def test_the_removed_bundled_source_is_a_warning(tmp_path):
    (tmp_path / "pcf.dat").write_bytes(PCF_V1)
    result = load(profile("bundled", str(tmp_path / "pcf.dat"), data_provider="PLATO"))
    assert result.origin == "local"
    assert len(result.pcf) == 2
    assert "no longer bundles a PCF" in result.warning


def test_unsupported_scheme_is_a_warning():
    result = load(profile("gopher://x/pcf.dat"))
    assert result.origin == "none"
    assert "gopher://" in result.warning


# --- remote sources: cache, refresh, fallback (fake fetcher) ------------------------------------------------------


@pytest.fixture
def fake_fetcher(monkeypatch):
    """A `test://` fetcher whose responses the test sets; records the cached metadata it was called with."""

    state = {"responses": [], "calls": []}

    async def fetch(source, cached_meta):
        state["calls"].append(dict(cached_meta))
        response = state["responses"].pop(0)
        if isinstance(response, Exception):
            raise response
        return response

    monkeypatch.setitem(mib_source._FETCHERS, "test", fetch)
    return state


def test_download_is_cached_and_reused_while_fresh(fake_fetcher):
    fake_fetcher["responses"] = [mib_source.FetchResult(PCF_V1, etag='"v1"')]
    prof = profile("test://host/pcf.dat")

    first = load(prof)
    assert first.origin == "downloaded"
    assert len(first.pcf) == 2
    meta = json.loads((cache_dir() / "meta.json").read_text())
    assert meta["source"] == "test://host/pcf.dat"
    assert meta["etag"] == '"v1"'

    second = load(prof)
    assert second.origin == "cache"
    assert not second.stale
    assert len(fake_fetcher["calls"]) == 1  # not fetched again


def test_stale_copy_is_refetched_conditionally(fake_fetcher):
    fake_fetcher["responses"] = [
        mib_source.FetchResult(PCF_V1, etag='"v1"'),
        mib_source.FetchResult(None, etag='"v1"'),  # not modified
        mib_source.FetchResult(PCF_V2, etag='"v2"'),
    ]
    prof = profile("test://host/pcf.dat", max_age=datetime.timedelta(0))
    load(prof)

    not_modified = load(prof)
    assert not_modified.origin == "downloaded"
    assert len(not_modified.pcf) == 2
    assert fake_fetcher["calls"][1]["etag"] == '"v1"'

    changed = load(prof)
    assert len(changed.pcf) == 3
    assert (cache_dir() / "pcf.dat").read_bytes() == PCF_V2


def test_allow_stale_returns_the_old_copy_without_fetching(fake_fetcher):
    fake_fetcher["responses"] = [mib_source.FetchResult(PCF_V1)]
    prof = profile("test://host/pcf.dat", max_age=datetime.timedelta(0))
    load(prof)

    result = load(prof, allow_stale=True)
    assert (result.origin, result.stale) == ("cache", True)
    assert len(fake_fetcher["calls"]) == 1


def test_force_refresh_fetches_a_fresh_copy_again(fake_fetcher):
    fake_fetcher["responses"] = [mib_source.FetchResult(PCF_V1), mib_source.FetchResult(PCF_V2)]
    prof = profile("test://host/pcf.dat")
    load(prof)
    assert len(load(prof, force_refresh=True).pcf) == 3


def test_failed_refresh_keeps_using_the_cached_copy_with_a_warning(fake_fetcher):
    fake_fetcher["responses"] = [mib_source.FetchResult(PCF_V1), ConnectionError("unreachable")]
    prof = profile("test://host/pcf.dat")
    load(prof)

    result = load(prof, force_refresh=True)
    assert result.origin == "cache"
    assert len(result.pcf) == 2
    assert "unreachable" in result.warning
    assert "Using the copy from" in result.warning


def test_invalid_download_does_not_replace_the_cached_copy(fake_fetcher):
    fake_fetcher["responses"] = [mib_source.FetchResult(PCF_V1), mib_source.FetchResult(b"<html>error</html>")]
    prof = profile("test://host/pcf.dat")
    load(prof)

    result = load(prof, force_refresh=True)
    assert result.origin == "cache"
    assert result.warning
    assert (cache_dir() / "pcf.dat").read_bytes() == PCF_V1


def test_cache_from_another_source_is_not_used(fake_fetcher):
    fake_fetcher["responses"] = [mib_source.FetchResult(PCF_V1), mib_source.FetchResult(PCF_V2)]
    load(profile("test://host/old/pcf.dat"))

    result = load(profile("test://host/new/pcf.dat"))
    assert result.origin == "downloaded"
    assert len(result.pcf) == 3
    assert fake_fetcher["calls"][1] == {}  # no conditional request with the other source's ETag


def test_first_download_failing_without_a_cache_has_no_mib(fake_fetcher):
    fake_fetcher["responses"] = [ConnectionError("unreachable")]
    result = load(profile("test://host/pcf.dat"))
    assert result.origin == "none"
    assert "unreachable" in result.warning


def test_downloaded_archive_is_extracted(fake_fetcher):
    fake_fetcher["responses"] = [mib_source.FetchResult(zip_bytes({"mib/pcf.dat": PCF_V2}))]
    result = load(profile("test://host/mib.zip"))
    assert len(result.pcf) == 3
    assert (cache_dir("test://host/mib.zip") / "pcf.dat").read_bytes() == PCF_V2


def test_several_sources_are_merged_with_the_last_one_winning(tmp_path):
    base = pcf_line("XYZ00001", "OLD_A") + pcf_line("XYZ00002", "TEMP_B")
    newer = pcf_line("XYZ00001", "NEW_A") + pcf_line("XYZ00003", "TEMP_C")
    (tmp_path / "base.dat").write_text(base)
    (tmp_path / "newer.dat").write_text(newer)

    result = load(profile(str(tmp_path / "base.dat"), str(tmp_path / "newer.dat")))

    assert set(result.pcf) == {"XYZ00001", "XYZ00002", "XYZ00003"}
    assert result.pcf["XYZ00001"]["description"] == "NEW_A"
    assert result.origin == "local+local"
    assert [len(part.pcf) for part in result.parts] == [2, 2]
    assert result.warning is None


def test_a_failing_source_among_several_is_a_warning_and_the_others_still_load(tmp_path):
    (tmp_path / "pcf.dat").write_bytes(PCF_V1)
    result = load(profile(str(tmp_path / "missing.dat"), str(tmp_path / "pcf.dat"), data_provider="PLATO"))

    assert result.origin == "local"
    assert len(result.pcf) == 2
    assert "missing.dat" in result.warning


def test_when_no_source_loads_the_warnings_of_all_are_kept(tmp_path):
    result = load(profile(str(tmp_path / "a.dat"), str(tmp_path / "b.dat")))
    assert result.origin == "none"
    assert "a.dat" in result.warning and "b.dat" in result.warning


def test_remote_sources_are_cached_separately(fake_fetcher):
    fake_fetcher["responses"] = [mib_source.FetchResult(PCF_V1), mib_source.FetchResult(PCF_V2)]
    prof = profile("test://host/a/pcf.dat", "test://host/b/pcf.dat")
    load(prof)

    again = load(prof)
    assert again.origin == "cache+cache"
    assert len(again.pcf) == 3
    assert (cache_dir("test://host/a/pcf.dat") / "pcf.dat").read_bytes() == PCF_V1
    assert (cache_dir("test://host/b/pcf.dat") / "pcf.dat").read_bytes() == PCF_V2


def test_a_null_unit_is_empty(tmp_path):
    line = pcf_line("XYZ00001", "TEMP_A").replace("\tdegC\t", "\tNULL\t")
    (tmp_path / "pcf.dat").write_text(line + pcf_line("XYZ00002", "TEMP_B"))
    pcf = load(profile(str(tmp_path / "pcf.dat"))).pcf
    assert pcf["XYZ00001"]["unit"] == ""
    assert pcf["XYZ00002"]["unit"] == "degC"


def test_format_mib_status():
    assert format_mib_status(MibLoadResult()) == "MIB: none"
    result = MibLoadResult(pcf={"A": {}, "B": {}}, origin="cache", stale=True)
    assert format_mib_status(result) == "MIB: 2 (cache, stale)"


# --- HTTP, against a local server ---------------------------------------------------------------------------------


def test_http_download_then_not_modified_with_etag():
    requests = []

    async def handler(request):
        requests.append(request.headers.get("If-None-Match"))
        if request.headers.get("If-None-Match") == '"v1"':
            return web.Response(status=304)
        return web.Response(body=PCF_V1, headers={"ETag": '"v1"'})

    async def run():
        app = web.Application()
        app.router.add_get("/mib/pcf.dat", handler)
        runner = web.AppRunner(app)
        await runner.setup()
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        port = runner.addresses[0][1]
        prof = profile(f"http://127.0.0.1:{port}/mib/pcf.dat", max_age=datetime.timedelta(0))
        try:
            return await load_mib_async(prof), await load_mib_async(prof)
        finally:
            await runner.cleanup()

    first, second = asyncio.run(run())
    assert first.origin == second.origin == "downloaded"
    assert len(second.pcf) == 2
    assert requests == [None, '"v1"']


def test_http_error_status_is_a_failed_fetch():
    async def handler(_request):
        return web.Response(status=404)

    async def run():
        app = web.Application()
        app.router.add_get("/pcf.dat", handler)
        runner = web.AppRunner(app)
        await runner.setup()
        site = web.TCPSite(runner, "127.0.0.1", 0)
        await site.start()
        port = runner.addresses[0][1]
        try:
            return await load_mib_async(profile(f"http://127.0.0.1:{port}/pcf.dat"))
        finally:
            await runner.cleanup()

    result = asyncio.run(run())
    assert result.origin == "none"
    assert "404" in result.warning


# --- the app ------------------------------------------------------------------------------------------------------


def _start_app(monkeypatch, prof, check, size=(120, 40)):
    """Run the real startup of `MUSTApp(profile=prof)` (login and catalog faked), then `await check(app, pilot)`."""

    from textual.widgets import Static

    import must_tui.must_app as must_app

    async def fake_login(**_kwargs):
        return must_app.MustContext(base_url="http://x", token="t", authenticated=True)

    async def fake_load_catalog(data_provider, ctx, force_refresh=False):
        return {"XYZ00001": {"description": ""}, "XYZ00009": {"description": "from MUST"}}

    fresh = datetime.datetime.now(datetime.timezone.utc)
    monkeypatch.setattr(must_app, "login", fake_login)
    monkeypatch.setattr(must_app, "load_parameter_catalog_async", fake_load_catalog)
    monkeypatch.setattr(must_app, "get_parameter_cache_updated_at", lambda data_provider=None: fresh)

    async def main():
        app = must_app.MUSTApp(profile=prof)
        notifications = []
        app.notify = lambda message, **kwargs: notifications.append((message, kwargs.get("severity")))
        async with app.run_test(size=size) as pilot:
            while not isinstance(app.screen, must_app.MainScreen):
                await pilot.pause(0.05)
            await pilot.pause()
            status = str(app.screen.query_one("#status-bar", Static)._Static__content)
            await check(app, pilot, status, notifications)

    asyncio.run(main())


def test_app_uses_the_configured_mib_for_info_and_labels(monkeypatch, tmp_path):
    (tmp_path / "pcf.dat").write_bytes(PCF_V1)

    async def check(app, _pilot, status, notifications):
        assert app.mib.origin == "local"
        assert set(app.pars_info) == {"XYZ00001", "XYZ00002"}
        assert "XYZ00001 [TEMP_A]" in app.options  # the PCF description, as MUST has none
        assert "MIB: 2 (local)" in status
        assert notifications == []

    _start_app(monkeypatch, profile(str(tmp_path / "pcf.dat")), check)


def test_app_warns_when_the_mib_source_fails(monkeypatch, tmp_path):
    async def check(app, _pilot, status, notifications):
        assert app.pars_info == {}
        assert "MIB: none" in status
        assert any("Could not read the MIB" in m and s == "warning" for m, s in notifications)

    _start_app(monkeypatch, profile(str(tmp_path / "missing.dat")), check)


def test_app_starts_with_a_stale_copy_and_refreshes_it_in_the_background(monkeypatch, fake_fetcher):
    fake_fetcher["responses"] = [mib_source.FetchResult(PCF_V1), mib_source.FetchResult(PCF_V2)]
    prof = profile("test://host/pcf.dat", max_age=datetime.timedelta(0))
    load(prof)  # an existing, (immediately) stale cached copy

    async def check(app, pilot, _status, _notifications):
        for _ in range(100):
            if len(app.pars_info) == 3:
                break
            await pilot.pause(0.05)
        assert len(app.pars_info) == 3
        assert app.mib.origin == "downloaded"
        assert "XYZ00001 [TEMP_A]" in app.options

    _start_app(monkeypatch, prof, check)


def test_f5_refreshes_a_remote_mib(monkeypatch, fake_fetcher):
    fake_fetcher["responses"] = [mib_source.FetchResult(PCF_V1), mib_source.FetchResult(PCF_V2)]
    prof = profile("test://host/pcf.dat")

    async def check(app, pilot, _status, notifications):
        assert len(app.pars_info) == 2
        await pilot.press("f5")
        for _ in range(100):
            if len(app.pars_info) == 3:
                break
            await pilot.pause(0.05)
        assert len(app.pars_info) == 3
        assert any(m.startswith("MIB reloaded: 3 PCF entries") for m, _s in notifications)

    _start_app(monkeypatch, prof, check)


# --- version (vdf.dat) and the MIB info dialog ---------------------------------------------------------------------

VDF = b"V0000001\tPLATO Payload MAIN Branch\t1\t99999\t54200\n"
VDF_RECORD = {
    "name": "V0000001",
    "comment": "PLATO Payload MAIN Branch",
    "domain_id": "1",
    "release": "99999",
    "issue": "54200",
}


def test_version_from_a_vdf_next_to_the_pcf_in_a_directory(tmp_path):
    (tmp_path / "pcf.dat").write_bytes(PCF_V1)
    (tmp_path / "vdf.dat").write_bytes(VDF)
    result = load(profile(str(tmp_path)))
    assert result.version == VDF_RECORD
    assert result.location == str((tmp_path / "pcf.dat").resolve())
    assert result.modified_at is not None


def test_no_vdf_means_no_version(tmp_path):
    (tmp_path / "pcf.dat").write_bytes(PCF_V1)
    assert load(profile(str(tmp_path / "pcf.dat"))).version is None


def test_version_from_the_vdf_in_the_same_archive_directory_as_the_pcf(tmp_path):
    other_vdf = b"V0000099\tsomething else\t1\t1\t1\n"
    archive = zip_bytes({"docs/vdf.dat": other_vdf, "delivery/MIB/pcf.dat": PCF_V1, "delivery/MIB/vdf.dat": VDF})
    (tmp_path / "mib.zip").write_bytes(archive)
    result = load(profile(str(tmp_path / "mib.zip")))
    assert result.version == VDF_RECORD
    assert result.location.endswith("mib.zip → delivery/MIB/pcf.dat")


def test_version_of_a_download_is_kept_with_the_cached_copy(fake_fetcher):
    fake_fetcher["responses"] = [
        mib_source.FetchResult(tar_gz({"MIB/pcf.dat": PCF_V1, "MIB/vdf.dat": VDF}), etag='"1"'),
        mib_source.FetchResult(None, etag='"1"'),  # not modified
    ]
    prof = profile("test://host/mib.tar.gz", max_age=datetime.timedelta(0))
    assert load(prof).version == VDF_RECORD
    assert load(prof, allow_stale=True).version == VDF_RECORD  # from meta.json
    not_modified = load(prof)
    assert not_modified.version == VDF_RECORD
    assert "(from MIB/pcf.dat)" in not_modified.location


def test_mib_overview_counts_overrides_per_source(tmp_path):
    (tmp_path / "a.dat").write_text(pcf_line("P1", "A") + pcf_line("P2", "A") + pcf_line("P3", "A"))
    # P1 identical, P2 changed (description), P4 new
    (tmp_path / "b.dat").write_text(pcf_line("P1", "A") + pcf_line("P2", "B") + pcf_line("P4", "B"))
    (tmp_path / "c.dat").write_text(pcf_line("P4", "C") + pcf_line("P5", "C"))
    result = load(profile(*(str(tmp_path / name) for name in ("a.dat", "b.dat", "c.dat"))))

    a, b, c = mib_source.mib_overview(result)
    assert (a.entries, a.overrides, a.replaced_later, a.used, a.unique) == (3, 0, 2, 1, 1)
    assert (b.entries, b.overrides, b.overrides_changed, b.replaced_later, b.used, b.unique) == (3, 2, 1, 1, 2, 0)
    assert b.changed_fields == {"description": 1}
    assert (c.entries, c.overrides, c.overrides_changed, c.used, c.unique) == (2, 1, 1, 2, 1)
    assert len(result.pcf) == a.used + b.used + c.used


def test_mib_info_markdown_for_merged_sources(tmp_path):
    (tmp_path / "base").mkdir()
    (tmp_path / "base" / "pcf.dat").write_bytes(PCF_V2)
    (tmp_path / "pcf.dat").write_bytes(PCF_V1)
    (tmp_path / "vdf.dat").write_bytes(VDF)
    prof = profile(str(tmp_path / "base"), str(tmp_path))
    text = mib_source.mib_info_markdown(prof, load(prof))

    assert "| Mission | ariel (data provider `ARIEL`) |" in text
    assert "the later source wins" in text
    assert f"## 1. {tmp_path / 'base'}" in text
    assert f"## 2. {tmp_path}" in text
    assert "unknown (no `vdf.dat`)" in text  # base has no vdf.dat
    assert "comment `PLATO Payload MAIN Branch`" in text and "issue `54200`" in text
    assert "Overrides earlier sources" in text


def test_mib_info_markdown_shows_the_warning_of_a_failing_source(tmp_path):
    prof = profile(str(tmp_path / "missing.dat"), data_provider="PLATO")
    text = mib_source.mib_info_markdown(prof, load(prof))
    assert "none — the parameter info panel stays empty" in text
    assert "Could not read the MIB" in text and "missing.dat" in text


def test_mib_info_markdown_without_any_mib():
    text = mib_source.mib_info_markdown(profile(), load(profile()))
    assert "none — the parameter info panel stays empty" in text
    assert "No MIB source is configured" in text


@pytest.mark.parametrize("size", [(120, 40), (80, 24)])
def test_f9_opens_the_mib_info_dialog_inside_the_screen(monkeypatch, tmp_path, size):
    from textual.containers import VerticalScroll
    from textual.widgets import Button

    from must_tui.dialogs import MibInfoDialog

    (tmp_path / "pcf.dat").write_bytes(PCF_V1)
    (tmp_path / "vdf.dat").write_bytes(VDF)

    async def check(app, pilot, _status, _notifications):
        await pilot.press("f9")
        await pilot.pause()
        assert isinstance(app.screen, MibInfoDialog)
        assert "PLATO Payload MAIN Branch" in app.screen._markdown
        screen_region = app.screen.region
        # the Markdown itself is taller than the screen; it scrolls inside the VerticalScroll
        for widget in (app.screen.query_one(VerticalScroll), app.screen.query_one(Button)):
            assert screen_region.contains_region(widget.region), widget
        await pilot.press("escape")
        await pilot.pause()
        assert not isinstance(app.screen, MibInfoDialog)

    _start_app(monkeypatch, profile(str(tmp_path)), check, size=size)


def test_an_archive_is_recognised_by_its_content_when_the_source_has_no_suffix(fake_fetcher):
    """A plugin's source type need not end in `.zip` (e.g. PLATO's `pcot-cal:`): the archive is read anyway."""

    vdf = b"PTODB051\t30.11.26_PFM\t0\t51\t0\n"
    for archive in (zip_bytes({"MIB/pcf.dat": PCF_V1, "MIB/vdf.dat": vdf}), tar_gz({"MIB/pcf.dat": PCF_V1})):
        assert extract_pcf(archive, "") == PCF_V1
    assert mib_source.extract_mib_files(PCF_V1, "")[1] is None  # a plain PCF stays one

    fake_fetcher["responses"] = [mib_source.FetchResult(zip_bytes({"MIB/pcf.dat": PCF_V1, "MIB/vdf.dat": vdf}))]
    result = load(profile("test:"))
    assert result.origin == "downloaded" and len(result.pcf) == 2
    assert json.loads((cache_dir("test:") / "meta.json").read_text())["member"] == "MIB/pcf.dat"


def test_a_mistyped_source_type_gets_a_hint(monkeypatch):
    """User: "pcot_cal:" (an underscore isn't allowed in a URL scheme) was read as a local file name."""

    monkeypatch.setitem(mib_source._FETCHERS, "pcot-cal", lambda *_args: None)
    result = load(profile("pcot_cal:"))
    assert "No such file" in result.warning and "pcot-cal:" in result.warning and "no _" in result.warning
    assert "source type" not in load(profile("/nope/pcf.dat")).warning  # a plain path: no hint


def test_f9_shows_where_the_fetcher_found_the_mib_also_from_the_cache(fake_fetcher):
    """User: F9 named only the cached copy; for `pcot-cal:` the user wants the zip that was picked."""

    archive = zip_bytes({"MIB/pcf.dat": PCF_V1})
    zip_path = "/cal/mib/MIB_30.11.26_PFM.zip"
    fake_fetcher["responses"] = [
        mib_source.FetchResult(archive, etag="e1", location=zip_path),
        mib_source.FetchResult(None, etag="e1"),  # not modified, says no location: the stored one stays
    ]
    prof = profile("test:", max_age=datetime.timedelta(0))
    expected = f"{zip_path} → MIB/pcf.dat"

    downloaded = load(prof)
    assert downloaded.fetched_from == expected
    assert downloaded.location == str(cache_dir("test:") / "pcf.dat")
    cached = load(prof, allow_stale=True)
    assert cached.origin == "cache" and cached.fetched_from == expected
    not_modified = load(prof)
    assert not_modified.origin == "downloaded" and not_modified.fetched_from == expected

    text = mib_source.mib_info_markdown(prof, cached)
    assert f"| Fetched from | `{expected}` |" in text
    assert f"| Cached copy | `{cached.location}` |" in text
