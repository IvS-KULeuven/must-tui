"""The parameters a front-end offers: MUST's catalog, described by the MIB, plus a plugin's derived parameters.

`ParameterCatalog` holds what the parameter list is built from and keeps it consistent: the label of each parameter
(`"NAME [description]"`), its search fields, the plugin's groups and the selected one (which parameters are offered),
and the marked parameters. It knows nothing about widgets: a front-end shows `labels` (the selected group's part of
`all_labels`) and calls the methods here when the user marks, picks a group, etc. Not thread-safe: change it on one
thread; the read-only methods (`match_names()`, ...) can run on a worker thread meanwhile, as the TUI does.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field

from must_tui.search import SearchFields, match_options
from must_tui.series import DerivedParameter, derived_parameter_info

Describe = Callable[[str, dict, dict], object]
"""A plugin's `parameter_description(mib_name, metadata, mib_info)`: a non-empty str replaces must-tui's choice."""

NO_DESCRIPTION = "no description"


@dataclass
class ResolvedNames:
    """What `ParameterCatalog.resolve_names()` made of a list of names."""

    names: list[str] = field(default_factory=list)
    """The MIB names found, in the order given, without repeats."""
    unknown: list[str] = field(default_factory=list)
    """The names given that are no parameter, MIB name or mnemonic."""
    ambiguous: dict[str, list[str]] = field(default_factory=dict)
    """A mnemonic given → the MIB names it matched, when more than one (all of them are in `names`)."""


class ParameterCatalog:
    def __init__(self) -> None:
        self.parameters: dict[str, dict] = {}
        """MUST's parameters: MIB name → metadata (the module-level catalog cache of `must`, shared with the REPL)."""
        self.mib: dict[str, dict] = {}
        """The loaded MIB's PCF: MIB name → fields (see `mib.read_pcf()`)."""
        self.derived: dict[str, DerivedParameter] = {}
        """The plugin's derived parameters by name (never in `parameters`: that one is MUST's)."""
        self.label_to_name: dict[str, str] = {}
        self.name_to_label: dict[str, str] = {}
        """The reverse of `label_to_name` (see `label_of()`)."""
        """Parameter label (`"NAME [description]"`) → MIB name, for MUST's and the derived parameters."""
        self.descriptions: dict[str, str] = {}
        """MIB name → the description in its label (separately searchable, see `SearchFields`)."""
        self.all_labels: list[str] = []
        """Every parameter's label, sorted; `labels` is the part of it in the selected `group`."""
        self.all_search_fields: list[SearchFields] = []
        """`SearchFields` for `all_labels`, in the same order."""
        self.plugin_groups: dict[str, frozenset[str]] = {}
        """Group name → MIB names, from the plugin's `parameter_groups` hook (in its order); empty without groups."""
        self.user_groups: dict[str, frozenset[str]] = {}
        """The user's own groups (see `user_groups`), in the file's order."""
        self.group: str | None = None
        """The selected group; `None` = all parameters."""
        self.labels: list[str] = []
        """The labels offered: those of the selected group, or all. Search and jump work on these."""
        self.search_fields: list[SearchFields] = []
        """`SearchFields` for `labels`, in the same order."""
        self.marked: dict[str, None] = {}
        """The marked parameters' MIB names, in the order they were marked (a dict as an ordered set). Marks stay
        when the search or group changes."""

    # --- building ---------------------------------------------------------------------------------------------

    def rebuild(self, describe: Describe | None = None) -> None:
        """Build the labels and search fields of MUST's and the derived parameters, drop the marks of parameters
        that are gone (e.g. a previous plugin's derived ones), and apply the selected group.

        `describe` is the plugin's `parameter_description` hook (or `None`): a non-empty str it returns is used as
        the description; otherwise MUST's description, unless empty or just the name, then the PCF's.
        """

        self.label_to_name = {}
        self.descriptions = {}
        mib = self.mib if isinstance(self.mib, dict) else {}

        for mib_name, metadata in sorted(self.parameters.items()):
            must_description = (metadata.get("description") or "").strip()
            mib_info = mib.get(mib_name, {})
            pcf_description = str(mib_info.get("description", "")).strip()
            pcf_description_2 = str(mib_info.get("description_2", "")).strip()

            # Prefer MUST description unless it is empty or just repeats the name.
            description = must_description
            if not description or description.casefold() == mib_name.casefold():
                description = pcf_description or pcf_description_2
            if describe is not None:
                plugin_description = describe(mib_name, metadata, mib_info)
                if isinstance(plugin_description, str) and plugin_description.strip():
                    description = plugin_description.strip()
            if not description:
                description = NO_DESCRIPTION
            self.descriptions[mib_name] = description

            label = f"{mib_name} [{description}]"
            if label in self.label_to_name and self.label_to_name[label] != mib_name:
                label = f"{label} ({mib_name})"
            self.label_to_name[label] = mib_name

        for name, parameter in self.derived.items():
            description = f"derived: {parameter.description}"
            self.descriptions[name] = description
            self.label_to_name[f"{name} [{description}]"] = name

        self.all_labels = sorted(self.label_to_name.keys())
        self.name_to_label = {name: label for label, name in self.label_to_name.items()}
        known = set(self.name_to_label)
        self.marked = {name: None for name in self.marked if name in known}
        self.all_search_fields = [self.search_fields_for(label) for label in self.all_labels]
        self.apply_group_filter()

    def search_fields_for(self, label: str) -> SearchFields:
        """The label, MIB name, the label's bracketed description, and PCF description_2, for searching."""

        mib_name = self.label_to_name.get(label, "")
        mib_info = self.mib.get(mib_name, {}) if isinstance(self.mib, dict) else {}
        description = self.descriptions.get(mib_name, "")
        description_2 = str(mib_info.get("description_2", ""))
        return label, mib_name, description, description_2

    # --- groups -----------------------------------------------------------------------------------------------

    @property
    def groups(self) -> dict[str, frozenset[str]]:
        """Every group: the user's first, then the plugin's. A user group wins over a plugin group of that name."""

        return {**self.user_groups, **{k: v for k, v in self.plugin_groups.items() if k not in self.user_groups}}

    @groups.setter
    def groups(self, groups: dict[str, frozenset[str]]) -> None:
        """Set the plugin's groups (as before there were user groups)."""

        self.plugin_groups = groups

    def is_user_group(self, name: str | None) -> bool:
        return name is not None and name in self.user_groups

    def set_user_groups(self, groups: dict[str, Iterable[str]]) -> str | None:
        """Use the user's `groups`; like `set_groups()`, returns the selected group's name when it is gone. Call
        `apply_group_filter()` afterwards."""

        self.user_groups = {name: frozenset(members) for name, members in groups.items()}
        return self._keep_selected_group()

    def _keep_selected_group(self) -> str | None:
        if self.group is not None and self.group not in self.groups:
            gone, self.group = self.group, None
            return gone
        return None

    def apply_group_filter(self) -> None:
        """Set `labels`/`search_fields` to the selected group's part of all parameters."""

        members = self.groups.get(self.group) if self.group is not None else None
        if members is None:
            self.labels = self.all_labels
            self.search_fields = self.all_search_fields
        else:
            indices = [
                index for index, label in enumerate(self.all_labels) if self.label_to_name.get(label) in members
            ]
            self.labels = [self.all_labels[index] for index in indices]
            self.search_fields = [self.all_search_fields[index] for index in indices]

    def set_groups(self, groups: dict[str, frozenset[str]]) -> str | None:
        """Use `groups`; the selected group stays when it still exists. Returns the selected group's name when it
        no longer does (the selection then goes back to all parameters), else `None`. Call `apply_group_filter()`
        afterwards."""

        self.plugin_groups = groups
        return self._keep_selected_group()

    def group_sizes(self) -> list[tuple[str, int]]:
        """Each group with its number of known parameters (MUST's and derived), in the groups' order."""

        known = set(self.parameters) | set(self.derived)
        return [(name, len(members & known)) for name, members in self.groups.items()]

    # --- looking up -------------------------------------------------------------------------------------------

    def resolve_names(self, text: str) -> ResolvedNames:
        """The parameters named in `text` (separated by white space, commas or semicolons): MIB names, or mnemonics
        (the MIB's description, PCF_DESCR, or the description in the list), case-insensitive, exact. A mnemonic
        of several parameters gives all of them."""

        by_name = {name.casefold(): name for name in self.name_to_label}
        by_mnemonic: dict[str, list[str]] = {}
        for name in self.name_to_label:
            mnemonics = {str(self.mib.get(name, {}).get("description", "")).strip(), self.descriptions.get(name, "")}
            for mnemonic in mnemonics - {"", NO_DESCRIPTION}:
                by_mnemonic.setdefault(mnemonic.casefold(), []).append(name)
        result = ResolvedNames()
        found: dict[str, None] = {}
        for word in dict.fromkeys(part for part in re.split(r"[\s,;]+", text) if part):
            key = word.casefold()
            if key in by_name:
                found[by_name[key]] = None
            elif key in by_mnemonic:
                names = sorted(by_mnemonic[key])
                found.update(dict.fromkeys(names))
                if len(names) > 1:
                    result.ambiguous[word] = names
            else:
                result.unknown.append(word)
        result.names = list(found)
        return result

    def name_of(self, label: str) -> str | None:
        """The MIB name of a parameter label; `None` for anything else."""

        return self.label_to_name.get(label)

    def label_of(self, name: str) -> str | None:
        """The list label of a parameter (e.g. for the marked ones); `None` for an unknown name."""

        return self.name_to_label.get(name)

    def names(self) -> set[str]:
        """Every known parameter name: MUST's and the derived ones."""

        return set(self.label_to_name.values())

    def parameter_info(self, name: str) -> dict:
        """The fields for a parameter's info: the PCF's, or a derived parameter's own."""

        if name in self.derived:
            return derived_parameter_info(self.derived[name])
        return self.mib.get(name, {})

    def mib_description(self, name: str) -> str:
        """The MIB description (PCF_DESCR) of a parameter, or a derived one's own; "" when unknown."""

        return str(self.parameter_info(name).get("description", "") or "")

    def match_names(self, patterns: Iterable[str]) -> tuple[list[str], list[str]]:
        """The parameters (MIB names, in pattern then list order, no repeats) that the regex `patterns` match, as
        the search box matches (over all parameters, whatever the group), and the patterns that match nothing.

        Raises:
            re.error: for an invalid pattern.
        """

        names: dict[str, None] = {}
        unmatched = []
        labels, fields, mapping = self.all_labels, self.all_search_fields, self.label_to_name
        for pattern in patterns:
            indices = match_options(pattern, fields, "regex")
            if not indices:
                unmatched.append(pattern)
            for index in indices:
                if labels[index] in mapping:
                    names[mapping[labels[index]]] = None
        return list(names), unmatched

    # --- marks ------------------------------------------------------------------------------------------------

    def is_marked(self, name: str) -> bool:
        return name in self.marked

    def toggle_mark(self, name: str) -> bool:
        """Mark or unmark `name`; returns whether it is marked now."""

        if name in self.marked:
            del self.marked[name]
            return False
        self.marked[name] = None
        return True

    def set_mark(self, name: str, mark: bool) -> bool:
        """Mark or unmark `name`; returns whether that changed anything."""

        if (name in self.marked) == mark:
            return False
        if mark:
            self.marked[name] = None
        else:
            del self.marked[name]
        return True

    def clear_marks(self) -> int:
        """Unmark every parameter; returns how many were marked."""

        count = len(self.marked)
        self.marked = {}
        return count
