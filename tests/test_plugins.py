"""Mission plugins: finding and loading the configured plugin, its hooks, and how the app uses them."""

import asyncio
import datetime
import importlib.metadata
import textwrap

import pytest

import must_tui.fetching as fetching
import must_tui.plugins as plugins
from must_tui.mib_source import load_mib_async
from must_tui.plugins import PluginContext, PluginError, activate_plugin, available_plugins, load_plugin
from must_tui.profile import ConfigError, MibSourceSpec, MissionProfile, profile_from_config

PCF_LINE = "\t".join(["XYZ00001", "TEMP_A", "1", "degC"] + [""] * 19 + ["long description"]) + "\n"


def profile(plugin="demo", *sources) -> MissionProfile:
    return MissionProfile(
        name="ariel",
        data_provider="ARIEL",
        plugin=plugin,
        mib_sources=tuple(MibSourceSpec(source) for source in sources),
    )


@pytest.fixture
def install(monkeypatch, tmp_path, request):
    """Install plugin module source as an entry point: `install(name, source)`; the module is written to tmp_path."""

    entry_points = []
    monkeypatch.setattr(plugins, "_entry_points", lambda: list(entry_points))
    monkeypatch.syspath_prepend(str(tmp_path))

    def install_plugin(name: str, source: str, attribute: str = "create_plugin") -> None:
        module = f"plugin_{name}_{request.node.name}".replace("[", "_").replace("]", "_").replace("-", "_")
        (tmp_path / f"{module}.py").write_text(textwrap.dedent(source))
        entry_points.append(importlib.metadata.EntryPoint(name, f"{module}:{attribute}", plugins.PLUGIN_GROUP))

    return install_plugin


SIMPLE_PLUGIN = """
    class Plugin:
        name = "Demo plugin"

        def __init__(self, context):
            self.context = context

        def parameter_description(self, mib_name, metadata, mib_info):
            return f"demo {mib_name}" if mib_name.endswith("1") else None


    def create_plugin(context):
        return Plugin(context)
"""


# --- configuration ------------------------------------------------------------------------------------------------


def test_profile_reads_the_plugin_and_env_overrides_it(monkeypatch):
    config = {"missions": {"ariel": {"data_provider": "ARIEL", "plugin": "ariel"}}}
    assert profile_from_config(config).plugin == "ariel"
    monkeypatch.setenv("MUST_TUI_PLUGIN", "other")
    assert profile_from_config(config).plugin == "other"
    monkeypatch.setenv("MUST_TUI_PLUGIN", "")
    assert profile_from_config(config).plugin is None


def test_profile_without_plugin_and_legacy_top_level_plugin():
    assert profile_from_config({"missions": {"ariel": {"data_provider": "ARIEL"}}}).plugin is None
    assert profile_from_config({"plugin": "plato"}).plugin == "plato"


def test_profile_rejects_a_non_string_plugin():
    with pytest.raises(ConfigError, match="plugin"):
        profile_from_config({"missions": {"ariel": {"data_provider": "ARIEL", "plugin": 1}}})


# --- loading ------------------------------------------------------------------------------------------------------


def test_no_plugin_configured_loads_nothing(install):
    assert load_plugin(profile(None)) is None


def test_plugin_is_created_with_the_mission_context(install):
    install("demo", SIMPLE_PLUGIN)
    plugin = load_plugin(profile())

    assert plugin.name == "Demo plugin"
    assert plugin.entry_point.endswith(":create_plugin")
    assert isinstance(plugin.obj.context, PluginContext)
    assert plugin.obj.context.profile.name == "ariel"
    assert plugin.obj.context.api_version == plugins.PLUGIN_API_VERSION


def test_plugin_without_a_name_is_named_after_its_entry_point(install):
    install("demo", "def create_plugin(context):\n    return object()\n")
    assert load_plugin(profile()).name == "demo"


def test_only_the_configured_plugin_is_loaded(install):
    install("other", "raise RuntimeError('must not be imported')\n")
    install("demo", SIMPLE_PLUGIN)
    assert load_plugin(profile()).name == "Demo plugin"
    assert available_plugins() == ["demo", "other"]


def test_missing_plugin_lists_the_installed_ones(install):
    install("other", SIMPLE_PLUGIN)
    with pytest.raises(PluginError, match="'demo' is not installed.*other"):
        load_plugin(profile())


@pytest.mark.parametrize(
    "source",
    [
        "raise ImportError('no pcot here')\n",
        "def create_plugin(context):\n    raise ValueError('bad setup')\n",
    ],
)
def test_plugin_that_fails_to_import_or_create_is_a_plugin_error(install, source):
    install("demo", source)
    with pytest.raises(PluginError, match="could not be loaded"):
        load_plugin(profile())


def test_plugin_for_a_newer_api_is_refused(install):
    install("demo", "class P:\n    api_version = 99\n\ndef create_plugin(context):\n    return P()\n")
    with pytest.raises(PluginError, match="API version 99"):
        load_plugin(profile())


def test_activate_plugin_never_raises_and_loads_once(install):
    install("demo", "COUNT = []\ndef create_plugin(context):\n    COUNT.append(1)\n    return object()\n")
    first, error = activate_plugin(profile())
    second, _ = activate_plugin(profile())
    assert error is None and first is second  # created once: the factory makes a new object per call

    missing, message = activate_plugin(profile("absent"))
    assert missing is None
    assert "'absent' is not installed" in message


# --- hooks --------------------------------------------------------------------------------------------------------


def test_missing_hook_gives_the_default(install):
    install("demo", "def create_plugin(context):\n    return object()\n")
    plugin = load_plugin(profile())
    assert not plugin.has_hook("parameter_description")
    assert plugin.call("parameter_description", "X", {}, {}, default="dflt") == "dflt"


def test_a_failing_hook_is_switched_off(install):
    install(
        "demo",
        """
        class P:
            calls = 0

            def parameter_description(self, *args):
                P.calls += 1
                raise KeyError("boom")


        def create_plugin(context):
            return P()
        """,
    )
    plugin = load_plugin(profile())
    assert plugin.call("parameter_description", "X", {}, {}) is None
    assert plugin.call("parameter_description", "Y", {}, {}) is None
    assert plugin.obj.calls == 1
    assert "parameter_description" in plugin.disabled_hooks


def test_plugin_mib_fetcher_is_used_for_its_scheme(install, tmp_path):
    (tmp_path / "remote_pcf.dat").write_text(PCF_LINE)
    install(
        "demo",
        f"""
        from pathlib import Path


        class FetchResult:
            def __init__(self, content):
                self.content, self.etag, self.last_modified = content, None, None


        async def fetch_demo(source, cached_meta):
            return FetchResult(Path({str(tmp_path / "remote_pcf.dat")!r}).read_bytes())


        class P:
            def mib_fetchers(self):
                return {{"demo": fetch_demo}}


        def create_plugin(context):
            return P()
        """,
    )
    prof = profile("demo", "demo://host/pcf.dat")
    before = asyncio.run(load_mib_async(prof))
    assert "no support for 'demo://'" in before.warning

    activate_plugin(prof)
    after = asyncio.run(load_mib_async(prof))
    assert after.origin == "downloaded"
    assert list(after.pcf) == ["XYZ00001"]


# --- the app ------------------------------------------------------------------------------------------------------


def _run_app(monkeypatch, prof, check):
    from textual.widgets import Static

    import must_tui.must_app as must_app

    async def fake_login(**_kwargs):
        return must_app.MustContext(base_url="http://x", token="t", authenticated=True)

    async def fake_load_catalog(data_provider, ctx, force_refresh=False):
        return {"XYZ00001": {"description": "from MUST"}, "XYZ00002": {"description": "also MUST"}}

    fresh = datetime.datetime.now(datetime.timezone.utc)
    monkeypatch.setattr(must_app, "login", fake_login)
    monkeypatch.setattr(must_app, "load_parameter_catalog_async", fake_load_catalog)
    monkeypatch.setattr(must_app, "get_parameter_cache_updated_at", lambda data_provider=None: fresh)

    async def main():
        app = must_app.MUSTApp(profile=prof)
        notifications = []
        app.notify = lambda message, **kwargs: notifications.append((message, kwargs.get("severity")))
        async with app.run_test(size=(140, 40)) as pilot:
            while not isinstance(app.screen, must_app.MainScreen):
                await pilot.pause(0.05)
            await pilot.pause()
            status = str(app.screen.query_one("#status-bar", Static)._Static__content)
            check(app, status, notifications)

    asyncio.run(main())


def test_app_uses_the_plugin_parameter_descriptions(monkeypatch, install):
    install("demo", SIMPLE_PLUGIN)

    def check(app, status, notifications):
        assert app.plugin.name == "Demo plugin"
        assert "XYZ00001 [demo XYZ00001]" in app.options  # from the plugin
        assert "XYZ00002 [also MUST]" in app.options  # the plugin returned None: must-tui's own choice
        assert "plugin: Demo plugin" in status
        assert notifications == []

    _run_app(monkeypatch, profile(), check)


def test_app_with_a_failing_description_hook_keeps_its_own_descriptions(monkeypatch, install):
    install(
        "demo",
        "class P:\n    def parameter_description(self, *a):\n        1 / 0\n\ndef create_plugin(c):\n    return P()\n",
    )

    def check(app, _status, _notifications):
        assert "XYZ00001 [from MUST]" in app.options
        assert "XYZ00002 [also MUST]" in app.options

    _run_app(monkeypatch, profile(), check)


def test_app_warns_when_the_plugin_is_not_installed(monkeypatch, install):
    def check(app, status, notifications):
        assert app.plugin is None
        assert "plugin: demo (not loaded)" in status
        assert any("'demo' is not installed" in text and severity == "warning" for text, severity in notifications)
        assert "XYZ00001 [from MUST]" in app.options  # otherwise the app works as without a plugin

    _run_app(monkeypatch, profile(), check)


def test_app_without_a_plugin_shows_none(monkeypatch, install):
    def check(app, status, _notifications):
        assert app.plugin is None
        assert "plugin" not in status

    _run_app(monkeypatch, profile(None), check)


# --- parameter groups ---------------------------------------------------------------------------------------------

GROUPS_PLUGIN = """
    class Plugin:
        name = "Groups"

        def parameter_groups(self, catalog, mib):
            return {
                "Ones": [name for name in catalog if name.endswith("1")],
                "Twos": {"XYZ00002", "NOT_IN_CATALOG"},
                "Empty": [],
            }


    def create_plugin(context):
        return Plugin()
"""


def test_parameter_groups_from_plugin_keeps_order_and_drops_invalid_entries(install):
    install(
        "demo",
        """
        class P:
            def parameter_groups(self, catalog, mib):
                return {"B": ["x", 3], "A": ("y",), 5: ["z"], "S": "not a collection", "N": None}


        def create_plugin(context):
            return P()
        """,
    )
    groups = plugins.parameter_groups_from_plugin(load_plugin(profile()), {}, {})
    assert list(groups) == ["B", "A"]
    assert groups == {"B": frozenset({"x"}), "A": frozenset({"y"})}


def test_parameter_groups_without_the_hook_or_with_a_bad_result_are_empty(install):
    source = "class P:\n    def parameter_groups(self, c, m):\n        return []\n\ncreate_plugin = lambda c: P()\n"
    install("demo", source)
    assert plugins.parameter_groups_from_plugin(load_plugin(profile()), {}, {}) == {}


def _run_app_with_groups(monkeypatch, prof, check, catalog=None):
    from textual.widgets import OptionList, Select, Static

    import must_tui.must_app as must_app

    catalog = catalog or {f"XYZ0000{i}": {"description": f"par {i}"} for i in range(1, 4)}

    async def fake_login(**_kwargs):
        return must_app.MustContext(base_url="http://x", token="t", authenticated=True)

    async def fake_load_catalog(data_provider, ctx, force_refresh=False):
        return catalog

    fresh = datetime.datetime.now(datetime.timezone.utc)
    monkeypatch.setattr(must_app, "login", fake_login)
    monkeypatch.setattr(must_app, "load_parameter_catalog_async", fake_load_catalog)
    monkeypatch.setattr(must_app, "get_parameter_cache_updated_at", lambda data_provider=None: fresh)

    async def main():
        app = must_app.MUSTApp(profile=prof)
        async with app.run_test(size=(160, 40)) as pilot:
            while not isinstance(app.screen, must_app.MainScreen):
                await pilot.pause(0.05)
            await app.workers.wait_for_complete()
            await pilot.pause()

            def status():
                return str(app.screen.query_one("#status-bar", Static)._Static__content)

            def shown():
                option_list = app.screen.query_one("#parameter-list", OptionList)
                return [str(option_list.get_option_at_index(i).prompt) for i in range(option_list.option_count)]

            await check(app, pilot, app.screen.query_one("#parameter-group", Select), shown, status)

    asyncio.run(main())


def test_group_selector_filters_the_parameter_list(monkeypatch, install):
    install("demo", GROUPS_PLUGIN)

    async def check(app, pilot, select, shown, status):
        assert select.display
        assert [str(prompt) for prompt, _value in select._options[1:]] == ["Ones (1)", "Twos (1)", "Empty (0)"]
        assert len(shown()) == 3 and "3 parameters" in status()

        select.value = "Twos"
        await pilot.pause()
        assert app.group == "Twos"
        assert shown() == ["XYZ00002 [par 2]"]
        assert "1 of 3 parameters in Twos" in status()

        select.clear()
        await pilot.pause()
        assert app.group is None
        assert len(shown()) == 3

    _run_app_with_groups(monkeypatch, profile(), check)


def test_search_works_within_the_selected_group(monkeypatch, install):
    from textual.widgets import Input

    install("demo", GROUPS_PLUGIN)
    catalog = {name: {"description": "temperature"} for name in ("XYZ00001", "XYZ00011", "XYZ00002")}

    async def check(app, pilot, select, shown, _status):
        select.value = "Ones"
        await pilot.pause()
        assert sorted(shown()) == ["XYZ00001 [temperature]", "XYZ00011 [temperature]"]

        async def search(text, expected):
            app.screen.query_one("#input-search", Input).value = text
            for _ in range(100):  # the search is debounced and runs in a worker
                await pilot.pause(0.05)
                if sorted(shown()) == expected:
                    break
            assert sorted(shown()) == expected

        await search("temp", ["XYZ00001 [temperature]", "XYZ00011 [temperature]"])  # not XYZ00002
        await search("00011", ["XYZ00011 [temperature]"])
        await search("0000", ["XYZ00001 [temperature]"])  # XYZ00002 would match too, but isn't in the group

    _run_app_with_groups(monkeypatch, profile(), check, catalog)


def test_group_selector_dropdown_is_not_styled_as_the_parameter_list(monkeypatch, install):
    """The dropdown (a SelectOverlay) is an OptionList too: a type rule for the parameter list shrank it to 7×2."""

    from textual.widgets import OptionList

    install("demo", GROUPS_PLUGIN)

    async def check(app, pilot, select, _shown, _status):
        select.focus()
        await pilot.press("enter")
        await pilot.pause()
        overlay = select.query_one("SelectOverlay")
        assert select.expanded
        assert overlay.region.width == select.region.width
        assert overlay.region.height >= 4  # three groups + "All parameters" (+ its border)
        assert app.screen.query_one("#parameter-list", OptionList).region.width > 0

    _run_app_with_groups(monkeypatch, profile(), check)


def test_group_selector_is_hidden_without_groups(monkeypatch, install):
    install("demo", SIMPLE_PLUGIN)  # a plugin without the parameter_groups hook

    async def check(app, _pilot, select, shown, _status):
        assert not select.display
        assert app.parameter_groups == {}
        assert len(shown()) == 3

    _run_app_with_groups(monkeypatch, profile(), check)


def test_a_selected_group_that_disappears_falls_back_to_all(monkeypatch, install):
    install("demo", GROUPS_PLUGIN)

    async def check(app, pilot, select, shown, _status):
        notifications = []
        app.notify = lambda message, **kwargs: notifications.append(message)
        select.value = "Ones"
        await pilot.pause()
        assert len(shown()) == 1

        app._set_parameter_groups({"Other": frozenset({"XYZ00003"})})
        await pilot.pause()
        assert app.group is None
        assert len(shown()) == 3
        assert any("'Ones' no longer exists" in message for message in notifications)

    _run_app_with_groups(monkeypatch, profile(), check)


def test_groups_are_recomputed_after_a_catalog_refresh_and_the_selection_kept(monkeypatch, install):
    install("demo", GROUPS_PLUGIN)

    async def check(app, pilot, select, shown, _status):
        select.value = "Ones"
        await pilot.pause()
        app._apply_parameter_catalog({**app.pars_catalog, "XYZ00021": {"description": "new"}})
        await app.workers.wait_for_complete()
        await pilot.pause()
        assert app.group == "Ones"
        assert sorted(shown()) == ["XYZ00001 [par 1]", "XYZ00021 [new]"]
        assert select.value == "Ones"

    _run_app_with_groups(monkeypatch, profile(), check)


# --- listing and switching plugins --------------------------------------------------------------------------------


def test_installed_plugins_lists_entry_points_without_importing_them(install):
    install("zeta", "raise ImportError('must not be imported')\n")
    install("alpha", SIMPLE_PLUGIN)
    infos = plugins.installed_plugins()
    assert [info.name for info in infos] == ["alpha", "zeta"]
    assert infos[0].entry_point.endswith(":create_plugin") and infos[0].distribution is None

    text = plugins.format_plugin_list(infos, configured="zeta")
    assert text.splitlines()[0].startswith("alpha  plugin_alpha_")
    assert text.splitlines()[1].endswith("← configured")
    assert plugins.format_plugin_list([]) == "No must-tui plugins are installed."


def test_list_plugins_marks_the_configured_plugin_and_reports_a_missing_one(monkeypatch, install):
    from must_tui.__main__ import list_plugins

    install("groups", GROUPS_PLUGIN)
    lines = []
    monkeypatch.setenv("MUST_TUI_PLUGIN", "groups")
    assert list_plugins(None, None, print_fn=lines.append) == 0
    assert lines[0].endswith("← configured")

    lines.clear()
    monkeypatch.setenv("MUST_TUI_PLUGIN", "missing")
    list_plugins(None, None, print_fn=lines.append)
    assert "← configured" not in lines[0]
    assert lines[1] == "The plugin 'missing' of mission 'plato' is not installed."


def test_plugin_dialog_switches_the_plugin_for_the_session(monkeypatch, install):
    from textual.widgets import OptionList

    from must_tui.dialogs import PluginDialog

    install("demo", SIMPLE_PLUGIN)
    install("groups", GROUPS_PLUGIN)

    async def check(app, pilot, select, shown, status):
        notifications = []
        app.notify = lambda message, **kwargs: notifications.append(message)
        assert "XYZ00001 [demo XYZ00001]" in shown() and not select.display

        await pilot.press("f10")
        await pilot.pause()
        assert isinstance(app.screen, PluginDialog)
        options = app.screen.query_one("#opt-plugins", OptionList)
        assert [options.get_option_at_index(i).id for i in range(options.option_count)] == [
            "no-plugin",
            "plugin-demo",
            "plugin-groups",
        ]
        assert options.highlighted == 1  # the active plugin
        await pilot.press("down", "enter")
        for _ in range(100):
            await pilot.pause(0.02)
            if app.parameter_groups:
                break

        assert app.plugin is not None and app.plugin.name == "Groups"
        assert app.profile.plugin == "groups" and app._configured_plugin == "demo"
        assert "XYZ00001 [par 1]" in shown()  # the descriptions of the previous plugin are gone
        assert select.display and list(app.parameter_groups) == ["Ones", "Twos", "Empty"]
        assert "plugin: Groups" in status()
        assert "Plugin Groups is active until must-tui stops." in notifications

        select.value = "Ones"
        await pilot.pause()
        await pilot.press("f10")
        await pilot.pause()
        assert app.screen.query_one("#opt-plugins", OptionList).highlighted == 2
        await pilot.press("home", "enter")  # No plugin
        await app.workers.wait_for_complete()
        await pilot.pause()

        assert app.plugin is None and app.profile.plugin is None
        assert app.group is None and app.parameter_groups == {} and not select.display
        assert len(shown()) == 3 and "plugin:" not in status()

    _run_app_with_groups(monkeypatch, profile(), check)


def test_switching_to_a_plugin_that_fails_keeps_the_current_one(monkeypatch, install):
    install("demo", SIMPLE_PLUGIN)
    install("broken", "def create_plugin(context):\n    raise RuntimeError('boom')\n")

    async def check(app, _pilot, _select, shown, _status):
        notifications = []
        app.notify = lambda message, **kwargs: notifications.append((message, kwargs.get("severity")))
        assert await app.switch_plugin("broken") is False
        assert app.plugin is not None and app.profile.plugin == "demo"
        assert "XYZ00001 [demo XYZ00001]" in shown()
        assert any("boom" in message and severity == "error" for message, severity in notifications)

    _run_app_with_groups(monkeypatch, profile(), check)


# --- plugin commands ----------------------------------------------------------------------------------------------

COMMANDS_PLUGIN = """
    import threading


    class Command:  # a command can be an object with attributes, too
        id = "obj"
        title = "Object command"
        help = ""
        key = None

        @staticmethod
        def run(context):
            context.notify("object ran")


    class Plugin:
        name = "Cmds"
        calls = []

        def parameter_groups(self, catalog, mib):
            return {"Ones": [name for name in catalog if name.endswith("1")], "Twos": ["XYZ00002"]}

        def commands(self):
            return [
                {"id": "ones", "title": "Select Ones", "help": "Only the ones.", "key": "ctrl+g", "run": self.ones},
                {"id": "async", "title": "Async command", "key": "f11", "run": self.async_run},
                {"id": "fails", "title": "Failing command", "key": "ctrl+o", "run": self.fails},
                {"id": "taken", "title": "Wants Ctrl+Q", "key": "ctrl+q", "run": self.ones},
                {"id": "bad id'", "title": "Bad id", "run": self.ones},
                Command(),
                {"id": "dialog-first", "title": "Dialog then group", "run": self.dialog_then_group},
            ]

        def dialog_then_group(self, context):
            context.show_markdown("Title", "text")
            context.select_group("Twos")

        def ones(self, context):
            Plugin.calls.append(("ones", threading.current_thread() is threading.main_thread(), context.group))
            context.select_group("Ones")
            context.notify(f"selected={context.selected_parameter} plotted={context.plotted_parameters}")

        async def async_run(self, context):
            Plugin.calls.append(("async", threading.current_thread() is threading.main_thread(), context.group))
            context.select_group(None)

        def fails(self, context):
            context.select_group("No such group")


    def create_plugin(context):
        return Plugin()
"""


def test_commands_from_plugin_checks_each_command(install):
    install("cmds", COMMANDS_PLUGIN)
    commands = plugins.commands_from_plugin(load_plugin(profile("cmds")))
    assert [command.id for command in commands] == ["ones", "async", "fails", "taken", "obj", "dialog-first"]
    assert commands[0].title == "Select Ones" and commands[0].help == "Only the ones." and commands[0].key == "ctrl+g"
    assert commands[4].key is None and commands[4].title == "Object command"


def test_check_command_keys_drops_invalid_reserved_and_duplicate_keys():
    def command(command_id, key):
        return plugins.PluginCommand(command_id, command_id.title(), print, key=key)

    commands, warnings = plugins.check_command_keys(
        [command("a", "ctrl+g"), command("b", "g"), command("c", "ctrl+q"), command("d", "ctrl+g"),
         command("e", "ctrl+i"), command("f", "f12"), command("g", None)],
        reserved={"ctrl+q"},
        plugin_name="demo",
    )
    assert [c.key for c in commands] == ["ctrl+g", None, None, None, None, "f12", None]
    assert len(warnings) == 4
    assert "only Ctrl+letter and function keys" in warnings[0] and "already in use" in warnings[1]


def test_plugin_commands_run_from_their_keys_and_the_palette(monkeypatch, install):
    from textual.widgets import OptionList

    import must_tui.must_app as must_app
    from must_tui.must_app import MainScreen, load_help_markdown

    install("cmds", COMMANDS_PLUGIN)
    plugin_module = None

    async def check(app, pilot, select, shown, _status):
        nonlocal plugin_module
        plugin_module = type(app.plugin.obj)
        notifications = []
        app.notify = lambda message, **kwargs: notifications.append((message, kwargs.get("severity")))
        assert list(app.plugin_commands) == ["ones", "async", "fails", "taken", "obj", "dialog-first"]
        assert app._plugin_command_keys == ["ctrl+g", "f11", "ctrl+o"]  # not ctrl+q: must-tui's own

        async def no_metadata(*_args, **_kwargs):
            return []

        async def no_plot(_self, _name):  # offline: no MUST request
            return None

        monkeypatch.setattr(must_app, "get_parameter_metadata", no_metadata)
        monkeypatch.setattr(must_app.MUSTApp, "_plot_parameter", no_plot)
        option_list = app.screen.query_one("#parameter-list", OptionList)
        option_list.focus()
        option_list.highlighted = 1
        await pilot.press("enter")
        await pilot.pause()
        assert app.selected_parameter == "XYZ00002"

        async def press_and_wait(key):
            await pilot.press(key)
            await pilot.pause()
            await app.workers.wait_for_complete()
            await pilot.pause()

        await press_and_wait("ctrl+g")  # a plain function: on a worker thread
        assert plugin_module.calls[-1] == ("ones", False, None)
        assert app.group == "Ones" and select.value == "Ones" and shown() == ["XYZ00001 [par 1]"]
        assert ("selected=XYZ00002 plotted=[]", "information") in notifications

        await press_and_wait("f11")  # async: on the event loop
        assert plugin_module.calls[-1] == ("async", True, "Ones")
        assert app.group is None and len(shown()) == 3

        await press_and_wait("ctrl+o")
        assert any("'Failing command' failed: There is no parameter group 'No such group'." == message
                   and severity == "error" for message, severity in notifications)
        assert "fails" in app.plugin_commands  # still there: it may work next time

        palette = {command.title: command for command in app.get_system_commands(app.screen)}
        assert palette["Select Ones"].help == "Only the ones. (Ctrl+G)"
        assert palette["Object command"].help == "Plugin Cmds"
        palette["Object command"].callback()
        await app.workers.wait_for_complete()
        await pilot.pause()
        assert ("object ran", "information") in notifications

        # The search field has focus when the app starts: the key works there too.
        app.screen.query_one("#input-search").focus()
        await pilot.pause()
        await press_and_wait("ctrl+g")
        assert app.group == "Ones" and app.screen.query_one("#input-search").value == ""
        app.select_group(None)

        # Through the command palette itself (its callback runs once the palette has closed).
        await pilot.press("ctrl+p")
        await pilot.pause()
        await pilot.press(*"select ones")
        await pilot.pause(0.5)
        await press_and_wait("enter")
        assert app.group == "Ones" and isinstance(app.screen, MainScreen)
        app.select_group(None)

        # A main-screen change while a dialog is open is refused, not half applied.
        palette["Dialog then group"].callback()
        await app.workers.wait_for_complete()
        await pilot.pause()
        assert app.group is None and not select.value == "Twos"
        assert any(
            "'Dialog then group' failed: the main screen isn't showing" in message for message, _ in notifications
        )
        await pilot.press("escape")
        await pilot.pause()

        help_text = load_help_markdown(app.plugin.name, list(app.plugin_commands.values()))
        assert "### Plugin Cmds" in help_text and "| `Ctrl+G` | Select Ones | Only the ones. |" in help_text
        assert "| – | Object command |  |" in help_text

        # Switching the plugin away takes its keys and commands with it.
        await app.switch_plugin(None)
        await pilot.pause()
        assert app.plugin_commands == {} and "ctrl+g" not in app._bindings.key_to_bindings
        assert not [c for c in app.get_system_commands(app.screen) if c.title == "Select Ones"]
        calls = len(plugin_module.calls)
        await press_and_wait("ctrl+g")
        assert len(plugin_module.calls) == calls and isinstance(app.screen, MainScreen)
        assert "### Plugin" not in load_help_markdown(None, [])

    _run_app_with_groups(monkeypatch, profile("cmds"), check)


def test_command_context_sets_the_time_range_and_shows_markdown(monkeypatch, install):
    from must_tui.dialogs import PluginMarkdownDialog
    from must_tui.plugin_context import CommandContext

    install("demo", SIMPLE_PLUGIN)

    async def check(app, pilot, _select, _shown, _status):
        reloads = []
        monkeypatch.setattr(app, "reload_plotted_parameters", lambda *a, **k: reloads.append(app.time_range))
        context = CommandContext(app, "demo")
        start = datetime.datetime(2026, 1, 1, 1, 0, tzinfo=datetime.timezone(datetime.timedelta(hours=1)))
        context.set_time_range(start, datetime.datetime(2026, 1, 2))
        assert app.time_range.start == datetime.datetime(2026, 1, 1, 0, 0)  # converted to naive UTC
        assert context.time_range == app.time_range and reloads == [app.time_range]
        with pytest.raises(ValueError, match="must be before"):
            context.set_time_range(datetime.datetime(2026, 1, 2), datetime.datetime(2026, 1, 1))

        context.show_markdown("Title", "Some *text*.")
        await pilot.pause()
        assert isinstance(app.screen, PluginMarkdownDialog)
        assert app.screen._markdown == "# Title\n\nSome *text*."

    _run_app_with_groups(monkeypatch, profile(), check)


# --- derived parameters -------------------------------------------------------------------------------------------

DERIVED_PLUGIN = """
    class Plugin:
        name = "Derived"

        def derived_parameters(self, catalog, mib):
            return [
                {"name": "SUM12", "description": "sum of 1 and 2", "unit": "V",
                 "inputs": ["XYZ00001", "XYZ00002"], "compute": self.sum},
                {"name": "BROKEN", "description": "fails", "inputs": ["XYZ00001"], "compute": self.broken},
                {"name": "MISSING", "inputs": ["NOPE"], "compute": self.sum},
            ]

        @staticmethod
        def sum(inputs):
            (times, first), (_, second) = inputs["XYZ00001"], inputs["XYZ00002"]
            return times[: len(second)], [a + b for a, b in zip(first, second)]

        @staticmethod
        def broken(inputs):
            raise RuntimeError("bad input")


    def create_plugin(context):
        return Plugin()
"""

HANG = None


def _fake_must(monkeypatch, plan):
    """Fake MUST data: `plan[name]` = page sizes (`HANG`: a page that never comes); values: index + 10 * n.

    Returns the list of (name, start) fetches and of names asked for metadata. A derived name never reaches MUST.
    """

    import must_tui.must_app as must_app

    fetches, metadata_requests = [], []

    async def fake_get_parameter_data(_ctx, _provider, name, start, end, paginated=False, truncated=None):
        assert name in plan, f"{name} was sent to MUST"
        fetches.append((name, start))
        first = datetime.datetime.fromisoformat(start)
        base = 10 * int(name[-1])
        offset = 0
        for size in plan[name]:
            if size is HANG:
                await asyncio.Event().wait()
            ms = [int((first + datetime.timedelta(minutes=offset + i)).replace(tzinfo=datetime.timezone.utc)
                      .timestamp() * 1000) for i in range(size)]
            yield {"content": [{"data": [{"date": str(m), "value": float(base + offset + i)}
                                         for i, m in enumerate(ms)]}]}
            offset += size

    async def fake_metadata(_ctx, name):
        metadata_requests.append(name)
        return []

    monkeypatch.setattr(fetching, "get_parameter_data", fake_get_parameter_data)
    monkeypatch.setattr(must_app, "get_parameter_metadata", fake_metadata)
    return fetches, metadata_requests


async def _derived_ready(app, pilot):
    for _ in range(100):
        if app.derived:
            return
        await pilot.pause(0.02)
    raise AssertionError("no derived parameters")


def test_derived_parameters_are_listed_selected_and_plotted(monkeypatch, install):
    from textual.widgets import Input

    from must_tui.must_app import ParameterInfo, ParameterMetadata, parameter_data_range
    from must_tui.time_range_input import TimeRange

    install("derived", DERIVED_PLUGIN)
    plan = {"XYZ00001": [3], "XYZ00002": [3]}
    fetches, metadata_requests = _fake_must(monkeypatch, plan)

    async def check(app, pilot, _select, shown, status):
        notifications = []
        app.notify = lambda message, **kwargs: notifications.append((message, kwargs.get("severity")))
        await _derived_ready(app, pilot)
        await app.update_derived_parameters().wait()  # again, now that notifications are recorded
        await pilot.pause()

        assert list(app.derived) == ["SUM12", "BROKEN"]
        assert "SUM12 [derived: sum of 1 and 2]" in shown() and "BROKEN [derived: fails]" in shown()
        assert "5 parameters" in status()
        assert ("Derived parameter 'MISSING' left out: input(s) not known to MUST: NOPE.", "warning") in notifications
        assert "SUM12" not in app.pars_catalog  # MUST's catalog (shared with the REPL) is left alone

        app.screen.query_one("#input-search", Input).value = "derived: sum"
        for _ in range(100):
            await pilot.pause(0.02)
            if shown() == ["SUM12 [derived: sum of 1 and 2]"]:
                break
        assert shown() == ["SUM12 [derived: sum of 1 and 2]"]

        app.select_parameter("SUM12")
        for _ in range(100):
            await pilot.pause(0.02)
            if app.plot_widget.labels and not app.workers._workers:
                break
        await app.workers.wait_for_complete()
        await pilot.pause()

        info = app.screen.query_one(ParameterInfo).par_info
        assert info["description_2"] == "Derived by plugin Derived from: XYZ00001, XYZ00002" and info["unit"] == "V"
        metadata = app.screen.query_one(ParameterMetadata).metadata
        assert metadata["provider"] == "plugin Derived" and metadata["data-type"] == "derived"
        with pytest.raises(ValueError, match="no data range on MUST"):
            parameter_data_range(metadata)
        assert metadata_requests == []  # no MUST request for a derived parameter
        assert [name for name, _ in fetches] == ["XYZ00001", "XYZ00002"]
        assert app.plot_widget.labels == ["SUM12"]
        assert app.plot_widget.data[0] == [30.0, 32.0, 34.0]  # (10 + i) + (20 + i)

        # A new time range: the inputs are fetched again and it's computed again.
        app.time_range = TimeRange(app.time_range.start + datetime.timedelta(days=1),
                                   app.time_range.end + datetime.timedelta(days=1))
        await app.reload_plotted_parameters().wait()
        assert [name for name, _ in fetches][2:] == ["XYZ00001", "XYZ00002"]
        assert app.plot_widget.fetched_ranges == [(app.time_range, False)]

    _run_app_with_groups(monkeypatch, profile("derived"), check)


def test_a_failing_compute_is_shown_and_plots_nothing(monkeypatch, install):
    install("derived", DERIVED_PLUGIN)
    _fake_must(monkeypatch, {"XYZ00001": [3], "XYZ00002": [3]})

    async def check(app, pilot, _select, _shown, _status):
        notifications = []
        app.notify = lambda message, **kwargs: notifications.append((message, kwargs.get("severity")))
        await _derived_ready(app, pilot)
        await app.plot_parameter("BROKEN").wait()
        assert app.plot_widget.labels == []
        assert ("Computing BROKEN failed: bad input", "error") in notifications

    _run_app_with_groups(monkeypatch, profile("derived"), check)


def test_escape_during_the_second_input_plots_an_incomplete_derived_parameter(monkeypatch, install):
    install("derived", DERIVED_PLUGIN)
    plan = {"XYZ00001": [4], "XYZ00002": [2, HANG]}
    _fake_must(monkeypatch, plan)

    async def check(app, pilot, _select, _shown, _status):
        await _derived_ready(app, pilot)
        worker = app.plot_parameter("SUM12")
        for _ in range(200):
            await pilot.pause(0.02)
            if "input 2/2 XYZ00002: 2 samples" in app.fetch_progress_text():
                break
        assert app.fetch_progress_text() == "Loading SUM12: input 2/2 XYZ00002: 2 samples – Esc: stop"
        await pilot.press("escape")
        await worker.wait()
        assert app.plot_widget.data == [[30.0, 32.0]]
        assert app.plot_widget.fetched_ranges == [(app.time_range, True)]  # incomplete

    _run_app_with_groups(monkeypatch, profile("derived"), check)


def test_switching_the_plugin_removes_its_derived_parameters(monkeypatch, install):
    install("derived", DERIVED_PLUGIN)
    install("groups", GROUPS_PLUGIN)
    fetches, _ = _fake_must(monkeypatch, {"XYZ00001": [3], "XYZ00002": [3]})

    async def check(app, pilot, _select, shown, _status):
        notifications = []
        app.notify = lambda message, **kwargs: notifications.append(message)
        await _derived_ready(app, pilot)
        await app.plot_parameter("SUM12").wait()
        await app.plot_parameter("XYZ00001").wait()
        assert app.plot_widget.labels == ["SUM12", "XYZ00001"]

        await app.switch_plugin("groups")
        await app.workers.wait_for_complete()
        await pilot.pause()
        assert app.derived == {} and app.plot_widget.labels == ["XYZ00001"]
        assert not [label for label in shown() if "derived" in label]
        assert "Removed from the plot (derived by the previous plugin): SUM12." in notifications

        await app.reload_plotted_parameters().wait()  # SUM12 isn't sent to MUST (the fake would fail)
        assert fetches[-1][0] == "XYZ00001"

    _run_app_with_groups(monkeypatch, profile("derived"), check)


def test_group_select_width_fits_the_widest_label_up_to_the_maximum():
    import must_tui.must_app as must_app

    chrome = must_app.GROUP_SELECT_CHROME
    assert must_app.group_select_width(["Ones (1)"], "All parameters") == len("All parameters") + chrome
    assert must_app.group_select_width(["N-FEE electronics T all N-CAMs (168)"]) == 36 + chrome
    assert must_app.group_select_width(["x" * 80]) == must_app.GROUP_SELECT_MAX_WIDTH


LONG_GROUPS_PLUGIN = """
    class Plugin:
        def parameter_groups(self, catalog, mib):
            groups = {"F-FEE electronics T FC2 AEB4": list(catalog), "N-FEE electronics T all N-CAMs": list(catalog)}
            groups.update({f"Group {i}": list(catalog) for i in range(30)})  # the dropdown gets a scrollbar
            return groups


    def create_plugin(context):
        return Plugin()
"""


def test_group_names_take_one_line_in_the_dropdown(monkeypatch, install):
    """User-reported: names such as "N-FEE electronics T all N-CAMs (3)" took two lines in the 36-wide selector."""

    from textual.widgets._select import SelectOverlay

    import must_tui.must_app as must_app

    install("demo", LONG_GROUPS_PLUGIN)

    async def check(app, pilot, select, shown, status):
        assert select.size.width == len("N-FEE electronics T all N-CAMs (3)") + must_app.GROUP_SELECT_CHROME
        select.expanded = True
        await pilot.pause()
        overlay = select.query_one(SelectOverlay)
        assert overlay.virtual_size.height == overlay.option_count  # one line per option

    _run_app_with_groups(monkeypatch, profile(), check)
