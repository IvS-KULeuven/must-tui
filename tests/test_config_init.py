"""Creating the config file interactively (`must-tui --init-config`, and the offer at startup)."""

import json
import stat

from must_tui.config_init import build_config, offer_init_config, run_init_config
from must_tui.profile import load_profile


def scripted(answers):
    """An input() stand-in returning `answers` in order (raising EOFError when they run out)."""

    remaining = list(answers)
    prompts = []

    def input_fn(prompt):
        prompts.append(prompt)
        if not remaining:
            raise EOFError
        return remaining.pop(0)

    input_fn.prompts = prompts
    return input_fn


def run(path, answers, password=""):
    output = []
    code = run_init_config(path, scripted(answers), lambda _prompt: password, output.append)
    return code, output


def test_writes_a_config_with_one_default_mission_that_load_profile_accepts(tmp_path):
    path = tmp_path / "must-tui" / "config.json"
    code, _ = run(path, ["https://must.example/", "me", "ARIEL", "", ""], password="secret")

    assert code == 0
    assert json.loads(path.read_text()) == {
        "base_url": "https://must.example",
        "username": "me",
        "password": "secret",
        "default_mission": "ariel",
        "missions": {"ariel": {"data_provider": "ARIEL"}},
    }
    profile = load_profile(path)
    assert (profile.name, profile.data_provider) == ("ariel", "ARIEL")
    assert profile.credentials["password"] == "secret"


def test_config_file_is_readable_by_the_owner_only(tmp_path):
    path = tmp_path / "config.json"
    run(path, ["https://must.example", "me", "PLATO", "", ""], password="secret")
    assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_empty_username_and_password_are_not_stored(tmp_path):
    path = tmp_path / "config.json"
    run(path, ["https://must.example", "", "PLATO", "plato", ""])
    config = json.loads(path.read_text())
    assert "username" not in config and "password" not in config


def test_invalid_answers_are_asked_again(tmp_path):
    path = tmp_path / "config.json"
    code, output = run(path, ["must.example", "https://must.example", "me", "", "PLATO", "../evil", "plato-1", ""])

    assert code == 0
    assert any("must start with https://" in line for line in output)
    assert any("starting with a letter or digit" in line for line in output)
    config = json.loads(path.read_text())
    assert config["missions"] == {"plato-1": {"data_provider": "PLATO"}}


def test_existing_file_is_never_overwritten(tmp_path):
    path = tmp_path / "config.json"
    path.write_text("{}")
    code, output = run(path, ["https://must.example", "me", "PLATO", ""])
    assert code == 1
    assert path.read_text() == "{}"
    assert "already exists" in output[0]


def test_cancelling_writes_nothing(tmp_path):
    path = tmp_path / "config.json"
    code, output = run(path, ["https://must.example"])  # EOF (Ctrl+D) at the username question
    assert code == 1
    assert not path.exists()
    assert "Cancelled" in output[-1]


def test_build_config_layout():
    assert build_config("https://b", "", "", "x", "X") == {
        "base_url": "https://b",
        "default_mission": "x",
        "missions": {"x": {"data_provider": "X"}},
    }


def test_offer_declined_continues_without_a_file(tmp_path):
    path = tmp_path / "config.json"
    output = []
    assert offer_init_config(path, scripted(["n"]), lambda _p: "", output.append)
    assert not path.exists()
    assert "--init-config" in output[-1]


def test_offer_accepted_by_default_creates_the_file(tmp_path):
    path = tmp_path / "config.json"
    answers = ["", "https://must.example", "me", "PLATO", "", ""]
    assert offer_init_config(path, scripted(answers), lambda _p: "", lambda _line: None)
    assert load_profile(path).data_provider == "PLATO"


def test_offer_accepted_but_cancelled_reports_failure(tmp_path):
    path = tmp_path / "config.json"
    assert not offer_init_config(path, scripted(["y"]), lambda _p: "", lambda _line: None)
    assert not path.exists()


def test_mib_source_is_stored_in_the_mission(tmp_path):
    path = tmp_path / "config.json"
    run(path, ["https://must.example", "me", "ARIEL", "", "https://mib.example/ariel/mib.tar.gz"])
    config = json.loads(path.read_text())
    assert config["missions"]["ariel"]["mib"] == {"source": "https://mib.example/ariel/mib.tar.gz"}
    assert [spec.source for spec in load_profile(path).mib_sources] == ["https://mib.example/ariel/mib.tar.gz"]
