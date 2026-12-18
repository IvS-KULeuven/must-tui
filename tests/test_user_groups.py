"""The user's own parameter groups: the file (`user_groups`) and how the catalog uses them."""

import json

import pytest

from must_tui.catalog import ParameterCatalog
from must_tui.user_groups import UserGroups, load_user_groups, user_groups_path, validate_group_name


def test_the_file_is_per_mission_in_the_data_directory(tmp_path):
    assert user_groups_path("plato") == tmp_path / "data" / "must-tui" / "plato" / "groups.json"  # conftest
    assert user_groups_path(None) == tmp_path / "data" / "must-tui" / "groups.json"


def test_add_creates_and_extends_remove_rename_delete(tmp_path):
    path = tmp_path / "groups.json"
    groups = UserGroups(path)
    assert groups.load() == {} and groups.warning == ""

    assert groups.add("My temps", ["CNAA0970", "CFBA1687"]) == ("My temps", 2)
    assert groups.add("my TEMPS", ["CFBA1687", "DCUA1823"]) == ("My temps", 1)  # the existing one, any case
    assert groups.groups == {"My temps": ["CNAA0970", "CFBA1687", "DCUA1823"]}
    assert json.loads(path.read_text()) == {
        "version": 1, "groups": [{"name": "My temps", "parameters": ["CNAA0970", "CFBA1687", "DCUA1823"]}]
    }

    assert groups.remove("My temps", ["CFBA1687", "UNKNOWN"]) == 1
    assert groups.rename("My temps", "  Board temps ") == "Board temps"
    groups.add("Second", ["X"])
    assert list(groups.groups) == ["Board temps", "Second"]
    groups.delete("board temps")
    assert groups.groups == {"Second": ["X"]}
    assert UserGroups(path).load() == {"Second": ["X"]}


def test_a_change_rereads_the_file_so_two_apps_dont_undo_each_other(tmp_path):
    path = tmp_path / "groups.json"
    tui, gui = UserGroups(path), UserGroups(path)
    tui.load(), gui.load()
    tui.add("A", ["P1"])
    gui.add("B", ["P2"])  # gui never saw A
    assert UserGroups(path).load() == {"A": ["P1"], "B": ["P2"]}


def test_names_are_checked():
    with pytest.raises(ValueError, match="needs a name"):
        validate_group_name("  ")
    with pytest.raises(ValueError, match="at most 60"):
        validate_group_name("x" * 61)
    with pytest.raises(ValueError, match="already"):
        validate_group_name("mine", existing=["Mine"])
    with pytest.raises(ValueError, match="plugin has a group"):
        validate_group_name("NC01", reserved=["NC01"])
    assert validate_group_name(" ok ") == "ok"


def test_a_broken_file_gives_a_warning_and_is_never_overwritten(tmp_path):
    path = tmp_path / "groups.json"
    path.write_text('{"groups": [{"name": "A", "parameters": ["P1"]}, ')
    groups = UserGroups(path)
    assert groups.load() == {} and "not valid JSON" in groups.warning
    with pytest.raises(ValueError, match="can't be used"):
        groups.add("B", ["P2"])
    assert path.read_text() == '{"groups": [{"name": "A", "parameters": ["P1"]}, '

    for text, problem in [
        ('{"groups": [{"name": ""}]}', "non-empty"),
        ('{"groups": [{"name": "A"}, {"name": "a"}]}', "another group"),
        ('{"groups": [{"name": "A", "parameters": "P1"}]}', "list of MIB names"),
        ('{"version": 2, "groups": []}', "newer"),
    ]:
        path.write_text(text)
        assert problem in load_user_groups(path)[1], text


def _catalog() -> ParameterCatalog:
    catalog = ParameterCatalog()
    catalog.parameters = {"CNAA0970": {}, "CNAA0971": {}, "CFBA1687": {}, "DCUA1823": {}}
    catalog.mib = {
        "CNAA0970": {"description": "NC01_PRT1"},
        "CNAA0971": {"description": "NC01_PRT1"},  # the same mnemonic twice
        "CFBA1687": {"description": "FC2_1_T_CCD_VAL"},
    }
    catalog.rebuild()
    return catalog


def test_user_groups_come_first_and_filter_like_plugin_groups():
    catalog = _catalog()
    catalog.set_groups({"Plugin": frozenset({"CFBA1687"}), "Same": frozenset({"CFBA1687"})})
    catalog.set_user_groups({"Mine": ["DCUA1823", "GONE"], "Same": ["DCUA1823"]})
    assert list(catalog.groups) == ["Mine", "Same", "Plugin"]
    assert catalog.groups["Same"] == {"DCUA1823"}  # the user's wins
    assert catalog.is_user_group("Mine") and not catalog.is_user_group("Plugin") and not catalog.is_user_group(None)
    assert dict(catalog.group_sizes())["Mine"] == 1  # GONE isn't a parameter

    catalog.group = "Mine"
    catalog.apply_group_filter()
    assert [catalog.name_of(label) for label in catalog.labels] == ["DCUA1823"]
    assert catalog.set_user_groups({}) == "Mine" and catalog.group is None  # deleted: back to all
    catalog.set_groups({})
    assert catalog.groups == {}


def test_resolve_names_takes_mib_names_and_mnemonics():
    catalog = _catalog()
    resolved = catalog.resolve_names("dcua1823, FC2_1_T_CCD_VAL\nnc01_prt1;  NOPE dcua1823")
    assert resolved.names == ["DCUA1823", "CFBA1687", "CNAA0970", "CNAA0971"]
    assert resolved.unknown == ["NOPE"]
    assert resolved.ambiguous == {"nc01_prt1": ["CNAA0970", "CNAA0971"]}
