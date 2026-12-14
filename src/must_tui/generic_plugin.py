"""The `generic` must-tui plugin: parameter groups from generic SCOS-2000 PCF fields.

It works for any mission with a MIB. It is optional: select it with `"plugin": "generic"` in a mission of the config
file, or `MUST_TUI_PLUGIN=generic`. A mission plugin can offer the same groups by subclassing `GenericPlugin`.

The groups, in this order:

- "Not in the MIB": parameters MUST knows that the loaded MIB doesn't describe.
- "Numeric", "Status", "Text": by the PCF category (`PCF_CATEG`: N, S, T).
- "Synthetic": parameters with PCF nature (`PCF_NATUR`) D, H or S (dynamic OL, hardcoded, saved synthetic).
- "Subsystem <id>": by the PCF subsystem (`PCF_SUBSYS`), sorted by id.

Its commands (command palette, `Ctrl+P`): "Show the subsystem group of the selected parameter" (`Ctrl+G`) and
"Parameter group summary".
"""

from __future__ import annotations

from collections import defaultdict

CATEGORIES = {"N": "Numeric", "S": "Status", "T": "Text"}
"""PCF_CATEG values and their group names."""

SYNTHETIC_NATURES = frozenset({"D", "H", "S"})
"""PCF_NATUR values of synthetic parameters (dynamic OL, hardcoded, saved synthetic)."""


class GenericPlugin:
    name = "generic"
    api_version = 1

    def __init__(self, context=None):
        self.context = context

    def parameter_groups(self, catalog: dict[str, dict], mib: dict[str, dict]) -> dict[str, list[str]]:
        not_in_mib: list[str] = []
        by_category: dict[str, list[str]] = defaultdict(list)
        synthetic: list[str] = []
        by_subsystem: dict[str, list[str]] = defaultdict(list)

        for name in catalog:
            fields = mib.get(name)
            if fields is None:
                not_in_mib.append(name)
                continue
            category = CATEGORIES.get(str(fields.get("categ", "")).strip())
            if category:
                by_category[category].append(name)
            if str(fields.get("natur", "")).strip() in SYNTHETIC_NATURES:
                synthetic.append(name)
            subsystem = str(fields.get("subsys", "")).strip()
            if subsystem:
                by_subsystem[subsystem].append(name)

        groups: dict[str, list[str]] = {}
        if not_in_mib:
            groups["Not in the MIB"] = not_in_mib
        for category in CATEGORIES.values():
            if by_category.get(category):
                groups[category] = by_category[category]
        if synthetic:
            groups["Synthetic"] = synthetic
        for subsystem in sorted(by_subsystem):
            groups[f"Subsystem {subsystem}"] = by_subsystem[subsystem]
        return groups


    def commands(self) -> list[dict]:
        return [
            {
                "id": "subsystem-group",
                "title": "Show the subsystem group of the selected parameter",
                "help": "Limit the parameter list to the subsystem of the parameter last picked.",
                "key": "ctrl+g",
                "run": self.select_subsystem_group,
            },
            {
                "id": "group-summary",
                "title": "Parameter group summary",
                "help": "The groups and their number of parameters.",
                "run": self.show_group_summary,
            },
        ]

    @staticmethod
    def select_subsystem_group(context) -> None:
        name = context.selected_parameter
        if not name:
            context.notify("Pick a parameter first.", severity="warning")
            return
        subsystem = str(context.mib.get(name, {}).get("subsys", "")).strip()
        if not subsystem:
            context.notify(f"{name} has no subsystem in the MIB.", severity="warning")
            return
        context.select_group(f"Subsystem {subsystem}")

    @staticmethod
    def show_group_summary(context) -> None:
        catalog = set(context.catalog)
        rows = [f"| {name} | {len(members & catalog):,} |" for name, members in context.groups.items()]
        if not rows:
            context.notify("There are no parameter groups (yet).", severity="warning")
            return
        selected = context.group or "all parameters"
        context.show_markdown(
            "Parameter groups",
            f"{len(catalog):,} parameters; showing: {selected}.\n\n| Group | Parameters |\n| --- | --- |\n"
            + "\n".join(rows),
        )


def create_plugin(context) -> GenericPlugin:
    return GenericPlugin(context)
