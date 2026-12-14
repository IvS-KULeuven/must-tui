"""Mission profiles: selecting a mission from the config file and resolving its data provider and credentials."""

import asyncio
import json

import pytest

import must_tui.must as must
from must_tui.must_app import MUSTApp
from must_tui.profile import (
    LEGACY_DATA_PROVIDER,
    ConfigError,
    default_config_file,
    load_profile,
    read_config,
)
from must_tui.time_ranges import get_time_range_history_path

TWO_MISSIONS = {
    "base_url": "https://shared.example",
    "username": "shared-user",
    "password": "shared-pw",
    "missions": {
        "plato": {"data_provider": "PLATO"},
        "ariel": {
            "data_provider": "ARIEL",
            "base_url": "https://ariel.example",
            "username": "ariel-user",
            "password": "ariel-pw",
        },
    },
}


def write_config(tmp_path, config) -> object:
    path = tmp_path / "config.json"
    path.write_text(json.dumps(config))
    return path


def test_default_config_file_follows_xdg_config_home(tmp_path):
    # conftest points XDG_CONFIG_HOME at tmp_path / "config"
    assert default_config_file() == tmp_path / "config" / "must-tui" / "config.json"


def test_missing_config_file_is_a_legacy_profile_with_the_plato_fallback(tmp_path):
    profile = load_profile(tmp_path / "does-not-exist.json")
    assert profile.legacy
    assert profile.data_provider == LEGACY_DATA_PROVIDER
    assert profile.credentials == {}


def test_legacy_config_keeps_top_level_credentials_and_data_provider(tmp_path):
    path = write_config(tmp_path, {"base_url": "https://b", "username": "u", "password": "p", "data_provider": "X"})
    profile = load_profile(path)
    assert profile.legacy
    assert (profile.name, profile.data_provider) == ("x", "X")
    assert profile.credentials == {"base_url": "https://b", "username": "u", "password": "p"}


def test_legacy_config_rejects_a_requested_mission(tmp_path):
    with pytest.raises(ConfigError, match="no 'missions'"):
        load_profile(write_config(tmp_path, {}), mission="ariel")


def test_mission_selected_by_argument_overrides_shared_credentials(tmp_path):
    profile = load_profile(write_config(tmp_path, TWO_MISSIONS), mission="ariel")
    assert not profile.legacy
    assert (profile.name, profile.data_provider) == ("ariel", "ARIEL")
    assert profile.credentials["base_url"] == "https://ariel.example"
    assert profile.credentials["username"] == "ariel-user"


def test_mission_without_own_credentials_uses_the_shared_ones(tmp_path):
    profile = load_profile(write_config(tmp_path, TWO_MISSIONS), mission="plato")
    assert profile.data_provider == "PLATO"
    assert profile.credentials == {
        "base_url": "https://shared.example",
        "username": "shared-user",
        "password": "shared-pw",
    }


def test_env_selects_the_mission_and_overrides_credentials_and_provider(tmp_path, monkeypatch):
    monkeypatch.setenv("MUST_TUI_MISSION", "ariel")
    monkeypatch.setenv("MUST_LINK_PASSWORD", "env-pw")
    monkeypatch.setenv("MUST_TUI_DATA_PROVIDER", "ARIEL_TEST")
    profile = load_profile(write_config(tmp_path, TWO_MISSIONS))
    assert profile.name == "ariel"
    assert profile.data_provider == "ARIEL_TEST"
    assert profile.credentials["password"] == "env-pw"
    assert profile.credentials["username"] == "ariel-user"


def test_argument_wins_over_env_and_default_mission(tmp_path, monkeypatch):
    monkeypatch.setenv("MUST_TUI_MISSION", "ariel")
    config = {**TWO_MISSIONS, "default_mission": "ariel"}
    assert load_profile(write_config(tmp_path, config), mission="plato").name == "plato"


def test_default_mission_is_used_without_argument_or_env(tmp_path):
    config = {**TWO_MISSIONS, "default_mission": "ariel"}
    assert load_profile(write_config(tmp_path, config)).name == "ariel"


def test_single_mission_needs_no_selection(tmp_path):
    config = {"missions": {"ariel": {"data_provider": "ARIEL"}}}
    assert load_profile(write_config(tmp_path, config)).name == "ariel"


def test_several_missions_without_a_choice_is_an_error_listing_them(tmp_path):
    with pytest.raises(ConfigError, match="ariel, plato"):
        load_profile(write_config(tmp_path, TWO_MISSIONS))


def test_unknown_mission_is_an_error_listing_the_configured_ones(tmp_path):
    with pytest.raises(ConfigError, match="Unknown mission 'euclid'.*ariel, plato"):
        load_profile(write_config(tmp_path, TWO_MISSIONS), mission="euclid")


@pytest.mark.parametrize(
    "config, message",
    [
        ({"missions": {}}, "no missions"),
        ({"missions": []}, "must be an object"),
        ({"missions": {"ariel": "ARIEL"}}, "must be an object"),
        ({"missions": {"ariel": {}}}, "no 'data_provider'"),
        ({"missions": {"../x": {"data_provider": "X"}}}, "Invalid mission name"),
    ],
)
def test_invalid_missions_section(tmp_path, config, message):
    with pytest.raises(ConfigError, match=message):
        load_profile(write_config(tmp_path, config))


def test_invalid_json_is_a_config_error(tmp_path):
    path = tmp_path / "config.json"
    path.write_text("{not json")
    with pytest.raises(ConfigError, match="not valid JSON"):
        read_config(path)


def test_profile_repr_does_not_show_credentials(tmp_path):
    profile = load_profile(write_config(tmp_path, TWO_MISSIONS), mission="ariel")
    assert "ariel-pw" not in repr(profile)


def test_login_uses_the_mission_credentials(tmp_path, monkeypatch):
    sent = {}

    class FakeResponse:
        status = 200

        async def json(self):
            return {"token": "tok"}

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_exc):
            return False

    class FakeSession:
        def __init__(self, *_args, **_kwargs):
            pass

        def post(self, url, json=None, headers=None):
            sent["url"] = url
            sent["payload"] = json
            return FakeResponse()

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_exc):
            return False

    monkeypatch.setattr(must.aiohttp, "ClientSession", FakeSession)
    ctx = asyncio.run(must.login(config_file=write_config(tmp_path, TWO_MISSIONS), mission="ariel"))

    assert ctx.authenticated
    assert ctx.profile.name == "ariel"
    assert sent["url"] == "https://ariel.example/auth/login"
    assert sent["payload"] == {"username": "ariel-user", "password": "ariel-pw"}


def test_login_with_an_invalid_config_does_not_raise(tmp_path):
    ctx = asyncio.run(must.login(config_file=write_config(tmp_path, TWO_MISSIONS), mission="euclid"))
    assert not ctx.authenticated


def test_app_uses_the_mission_data_provider_and_its_own_time_range_history(tmp_path):
    app = MUSTApp(config_file=write_config(tmp_path, TWO_MISSIONS), mission="ariel")
    assert app.DATA_PROVIDER == "ARIEL"
    assert app._time_range_history_path == get_time_range_history_path(mission="ariel")
    assert app._time_range_history_path.parent.name == "ariel"
    assert app._mission_label() == "ARIEL"


def test_app_with_a_legacy_config_keeps_the_original_time_range_history():
    app = MUSTApp()
    assert app.DATA_PROVIDER == LEGACY_DATA_PROVIDER
    assert app._time_range_history_path == get_time_range_history_path()


def test_app_with_an_invalid_mission_raises_config_error(tmp_path):
    with pytest.raises(ConfigError):
        MUSTApp(config_file=write_config(tmp_path, TWO_MISSIONS), mission="euclid")
