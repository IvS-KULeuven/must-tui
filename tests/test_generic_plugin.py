"""The built-in generic plugin (`must_tui.generic_plugin`, entry point `generic`)."""

import importlib.metadata

from must_tui.generic_plugin import GenericPlugin


def test_generic_plugin_groups_by_generic_pcf_fields():
    mib = {
        "A1": {"categ": "N", "natur": "R", "subsys": "S2"},
        "A2": {"categ": "S", "natur": "D", "subsys": "S1"},
        "A3": {"categ": "N", "natur": "R", "subsys": ""},
        "A4": {"categ": "T", "natur": "S", "subsys": "S2"},
        "B9": {"categ": "N", "natur": "R", "subsys": "S9"},  # not in the catalog
    }
    catalog = {name: {} for name in ("A1", "A2", "A3", "A4", "X1")}

    groups = GenericPlugin().parameter_groups(catalog, mib)

    assert groups == {
        "Not in the MIB": ["X1"],
        "Numeric": ["A1", "A3"],
        "Status": ["A2"],
        "Text": ["A4"],
        "Synthetic": ["A2", "A4"],
        "Subsystem S1": ["A2"],
        "Subsystem S2": ["A1", "A4"],
    }


def test_generic_plugin_leaves_out_empty_groups():
    assert GenericPlugin().parameter_groups({"A1": {}}, {"A1": {"categ": "N", "natur": "R", "subsys": ""}}) == {
        "Numeric": ["A1"]
    }


def test_generic_plugin_is_registered_as_entry_point():
    entry_points = importlib.metadata.entry_points(group="must_tui.plugins", name="generic")
    assert [entry_point.value for entry_point in entry_points] == ["must_tui.generic_plugin:create_plugin"]


def test_a_mission_plugin_can_extend_the_generic_groups():
    class MissionPlugin(GenericPlugin):
        name = "mission"

        def parameter_groups(self, catalog, mib):
            return {"Cameras": [name for name in catalog if name.startswith("NC")]} | super().parameter_groups(
                catalog, mib
            )

    groups = MissionPlugin(None).parameter_groups({"NC01": {}, "A1": {}}, {"A1": {"categ": "N", "subsys": "S1"}})
    assert groups == {"Cameras": ["NC01"], "Not in the MIB": ["NC01"], "Numeric": ["A1"], "Subsystem S1": ["A1"]}


class FakeContext:
    def __init__(self, selected=None, mib=None, groups=None, catalog=None, group=None):
        self.selected_parameter, self.mib, self.groups = selected, mib or {}, groups or {}
        self.catalog, self.group = catalog or {}, group
        self.notifications, self.selected_groups, self.markdown = [], [], []

    def notify(self, message, severity="information", title=None):
        self.notifications.append((message, severity))

    def select_group(self, name):
        self.selected_groups.append(name)

    def show_markdown(self, title, markdown):
        self.markdown.append((title, markdown))


def test_generic_plugin_commands():
    commands = {command["id"]: command for command in GenericPlugin().commands()}
    assert commands["subsystem-group"]["key"] == "ctrl+g" and "key" not in commands["group-summary"]

    select = commands["subsystem-group"]["run"]
    context = FakeContext()
    select(context)
    assert context.notifications == [("Pick a parameter first.", "warning")]
    context = FakeContext("A1", {"A1": {"subsys": ""}})
    select(context)
    assert context.notifications == [("A1 has no subsystem in the MIB.", "warning")] and not context.selected_groups
    context = FakeContext("A1", {"A1": {"subsys": "S2"}})
    select(context)
    assert context.selected_groups == ["Subsystem S2"]

    summary = commands["group-summary"]["run"]
    context = FakeContext()
    summary(context)
    assert context.notifications == [("There are no parameter groups (yet).", "warning")]
    context = FakeContext(groups={"Numeric": frozenset({"A1", "Z9"})}, catalog={"A1": {}, "A2": {}}, group="Numeric")
    summary(context)
    title, markdown = context.markdown[0]
    assert title == "Parameter groups"
    assert markdown.startswith("2 parameters; showing: Numeric.") and "| Numeric | 1 |" in markdown
