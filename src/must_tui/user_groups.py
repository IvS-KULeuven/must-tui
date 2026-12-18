"""The user's own parameter groups: made in the app (from the marked parameters), kept per mission in a JSON file.

The file is `$XDG_DATA_HOME/must-tui/<mission>/groups.json` (default `~/.local/share/...`; a legacy profile keeps
`must-tui/groups.json`): user data, not a cache, and not the config file (that one holds credentials, the app never
writes it). It is readable and editable by hand:

    {"version": 1, "groups": [{"name": "My temperatures", "parameters": ["CNAA0970", "CFBA1687"]}]}

Members are MIB names: they stay valid when the MIB's descriptions change, and derived parameters can be members.
A name the catalog doesn't know now is kept. Every change re-reads the file, changes it and writes it (temp file +
rename), so the TUI and the GUI running at the same time don't undo each other's changes. A file that can't be
read is never overwritten: changes are refused until it is fixed.
"""

from __future__ import annotations

import json
import os
import tempfile
from collections.abc import Iterable
from pathlib import Path

from egse.log import logger

FILE_VERSION = 1
GROUPS_FILE_NAME = "groups.json"
MAX_GROUP_NAME_LENGTH = 60

UserGroupsDict = dict[str, list[str]]
"""Group name → MIB names, both in their order (the file's)."""


def user_groups_path(mission: str | None = None) -> Path:
    """The user's groups file: per mission, or `must-tui/groups.json` without one (a legacy profile)."""

    root = Path(os.getenv("XDG_DATA_HOME") or Path.home() / ".local" / "share") / "must-tui"
    if mission:
        root = root / mission
    return root / GROUPS_FILE_NAME


def parse_user_groups(text: str) -> UserGroupsDict:
    """The groups in a groups file's text. Raises `ValueError` with a message for the user."""

    try:
        document = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ValueError(f"not valid JSON: {exc}") from None
    if not isinstance(document, dict) or not isinstance(document.get("groups"), list):
        raise ValueError("expected an object with a 'groups' list")
    version = document.get("version", FILE_VERSION)
    if not isinstance(version, int) or version > FILE_VERSION:
        raise ValueError(f"version {version!r} is newer than this must-tui knows ({FILE_VERSION})")
    groups: UserGroupsDict = {}
    for index, item in enumerate(document["groups"], start=1):
        if not isinstance(item, dict):
            raise ValueError(f"group {index} is not an object")
        name = item.get("name")
        if not isinstance(name, str) or not name.strip():
            raise ValueError(f"group {index}: 'name' must be a non-empty text")
        name = name.strip()
        if name.casefold() in {existing.casefold() for existing in groups}:
            raise ValueError(f"group {index}: there is another group named '{name}'")
        members = item.get("parameters", [])
        if not isinstance(members, list) or not all(isinstance(member, str) for member in members):
            raise ValueError(f"group '{name}': 'parameters' must be a list of MIB names")
        groups[name] = list(dict.fromkeys(member.strip() for member in members if member.strip()))
    return groups


def format_user_groups(groups: UserGroupsDict) -> str:
    document = {
        "version": FILE_VERSION,
        "groups": [{"name": name, "parameters": members} for name, members in groups.items()],
    }
    return json.dumps(document, indent=2) + "\n"


def load_user_groups(path: Path) -> tuple[UserGroupsDict, str]:
    """The groups in `path` and a warning for the user ("" when fine). No file: no groups, no warning. Never
    raises."""

    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return {}, ""
    except OSError as exc:
        return {}, f"Your parameter groups can't be read ({path}): {exc}"
    try:
        return parse_user_groups(text), ""
    except ValueError as exc:
        return {}, f"Your parameter groups can't be used ({path}): {exc}. Fix or remove the file."


def validate_group_name(name: str, existing: Iterable[str] = (), reserved: Iterable[str] = ()) -> str:
    """`name` trimmed. Raises `ValueError` when it is empty, too long, one of `existing` (case-insensitively) or
    one of `reserved` (the plugin's group names)."""

    name = name.strip()
    if not name:
        raise ValueError("A group needs a name.")
    if len(name) > MAX_GROUP_NAME_LENGTH:
        raise ValueError(f"A group name has at most {MAX_GROUP_NAME_LENGTH} characters.")
    if name.casefold() in {other.casefold() for other in existing}:
        raise ValueError(f"You have a group named '{name}' already.")
    if name in set(reserved):
        raise ValueError(f"The plugin has a group named '{name}': choose another name.")
    return name


class UserGroups:
    """The user's groups of one mission, kept in `path`. Each change re-reads the file first (another must-tui
    may have changed it), then writes it; `groups` is what the file holds after the last load or change."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.groups: UserGroupsDict = {}
        self.warning = ""
        """Why the file can't be used ("" when it can): then changes are refused."""

    def load(self) -> UserGroupsDict:
        self.groups, self.warning = load_user_groups(self.path)
        if self.warning:
            logger.warning(self.warning)
        return self.groups

    def find(self, name: str) -> str | None:
        """The group's name as stored, for `name` in any case; `None` when there is no such group."""

        return next((existing for existing in self.groups if existing.casefold() == name.strip().casefold()), None)

    def add(self, name: str, names: Iterable[str], reserved: Iterable[str] = ()) -> tuple[str, int]:
        """Add `names` to group `name`, creating it when it doesn't exist (`reserved`: names it can't get).
        Returns the group's name as stored and how many were added."""

        groups = self._reload()
        existing = next((group for group in groups if group.casefold() == name.strip().casefold()), None)
        if existing is None:
            existing = validate_group_name(name, groups, reserved)
            groups[existing] = []
        members = groups[existing]
        added = [member for member in dict.fromkeys(names) if member not in members]
        members.extend(added)
        self._write(groups)
        return existing, len(added)

    def remove(self, name: str, names: Iterable[str]) -> int:
        """Remove `names` from group `name` (the group stays, also when empty). Returns how many were removed."""

        groups = self._reload()
        group = self._existing(groups, name)
        drop = set(names)
        kept = [member for member in groups[group] if member not in drop]
        removed = len(groups[group]) - len(kept)
        groups[group] = kept
        self._write(groups)
        return removed

    def rename(self, name: str, new_name: str, reserved: Iterable[str] = ()) -> str:
        """Rename group `name`; returns the new name as stored."""

        groups = self._reload()
        group = self._existing(groups, name)
        others = [other for other in groups if other != group]
        new_name = validate_group_name(new_name, others, reserved)
        groups = {new_name if key == group else key: members for key, members in groups.items()}
        self._write(groups)
        return new_name

    def delete(self, name: str) -> None:
        groups = self._reload()
        del groups[self._existing(groups, name)]
        self._write(groups)

    # --- the file -------------------------------------------------------------------------------------------

    def _reload(self) -> UserGroupsDict:
        groups, warning = load_user_groups(self.path)
        if warning:
            self.groups, self.warning = {}, warning
            raise ValueError(warning)
        return groups

    @staticmethod
    def _existing(groups: UserGroupsDict, name: str) -> str:
        group = next((existing for existing in groups if existing.casefold() == name.strip().casefold()), None)
        if group is None:
            raise ValueError(f"There is no group named '{name}' (any more).")
        return group

    def _write(self, groups: UserGroupsDict) -> None:
        """Raises `ValueError` (with the reason) when the file can't be written."""

        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            descriptor, temporary = tempfile.mkstemp(prefix=".groups-", suffix=".tmp", dir=self.path.parent)
            try:
                with os.fdopen(descriptor, "w", encoding="utf-8") as file:
                    file.write(format_user_groups(groups))
                os.replace(temporary, self.path)
            except BaseException:
                Path(temporary).unlink(missing_ok=True)
                raise
        except OSError as exc:
            raise ValueError(f"Saving your parameter groups to {self.path} failed: {exc}") from None
        self.groups, self.warning = groups, ""
