"""Profiles: the declarative, list-specific half of nym.

A profile says which buckets a list has, how an item's card looks, how status
is derived and which actions are offered.  It is plain data (TOML), so it can
be hand-written, shared, or drafted by an LLM and then reviewed.  Nothing in a
profile is executed except the argv lists in ``actions`` / ``status``, and
those only run when the user presses the action's key.
"""
from __future__ import annotations

import re
import shlex
import tomllib
from dataclasses import dataclass, field
from typing import Any

QUEUE = "queue"

# Keys the app itself uses; profiles may not rebind them.
RESERVED_KEYS = {
    "space", "l", "u", "e", "t", "f", "s", "o", "r", "R", "H", "q",
    "question_mark", "?", "tab", "shift+tab", "enter", "escape", "up", "down",
    "ctrl+c", "ctrl+q", "ctrl+p",
}

COLOURS = {"green", "red", "yellow", "blue", "magenta", "cyan", "white", "orange", "purple"}


class ProfileError(ValueError):
    pass


@dataclass
class Bucket:
    name: str
    key: str
    label: str = ""
    colour: str = "white"

    @property
    def title(self) -> str:
        return self.label or self.name.title()


@dataclass
class Field:
    label: str
    path: str
    link: bool = False


@dataclass
class Card:
    title: str = "{title}"
    summary: str = ""            # dotted path into details
    fields: list[Field] = field(default_factory=list)
    show_rest: bool = True       # dump remaining details below the fields


@dataclass
class StatusSpec:
    """How an item's status is derived.

    ``list_command`` runs once and prints one identifier per line; the first
    capture group of ``key_regex`` (or the whole line) is looked up against
    each item's ``match`` template (default ``{title}``).
    ``check_command`` runs once per item instead; exit code 0 means present.
    """
    list_command: list[str] = field(default_factory=list)
    check_command: list[str] = field(default_factory=list)
    key_regex: str = ""
    match: str = "{title}"
    present: str = "installed"
    absent: str = "not installed"

    @property
    def enabled(self) -> bool:
        return bool(self.list_command or self.check_command)


@dataclass
class Action:
    name: str
    key: str
    run: list[str]
    when_status: list[str] = field(default_factory=list)  # empty = always
    confirm: bool = False
    then_move: str = ""          # bucket to move the item to on success
    refresh_status: bool = False
    open_url: str = ""           # alternative to ``run``: open this template as a URL


@dataclass
class Profile:
    name: str = "default"
    description: str = ""
    buckets: list[Bucket] = field(default_factory=list)
    card: Card = field(default_factory=Card)
    status: StatusSpec = field(default_factory=StatusSpec)
    actions: list[Action] = field(default_factory=list)

    def bucket(self, name: str) -> Bucket:
        for b in self.buckets:
            if b.name == name:
                return b
        raise KeyError(name)

    @property
    def bucket_names(self) -> list[str]:
        return [b.name for b in self.buckets]

    @property
    def maybe_bucket(self) -> str | None:
        """The bucket that is re-queued when the queue empties: the last one
        flagged ``recycle``, falling back to a bucket literally named 'maybe'."""
        for b in self.buckets:
            if b.name == self.recycle:
                return b.name
        return None

    recycle: str = "maybe"


DEFAULT_TOML = """\
name = "default"
description = "Plain yes / no / maybe sorting."
recycle = "maybe"

[[buckets]]
name = "yes"
key = "y"
colour = "green"

[[buckets]]
name = "maybe"
key = "m"
colour = "yellow"

[[buckets]]
name = "no"
key = "n"
colour = "red"
"""


# ---------------------------------------------------------------- parsing

def _argv(value: Any, where: str) -> list[str]:
    if value in (None, "", []):
        return []
    if isinstance(value, str):
        return shlex.split(value)
    if isinstance(value, list) and all(isinstance(v, str) for v in value):
        return list(value)
    raise ProfileError(f"{where}: command must be a string or a list of strings")


def _req(d: dict, k: str, where: str) -> Any:
    if k not in d:
        raise ProfileError(f"{where}: missing '{k}'")
    return d[k]


def from_dict(d: dict) -> Profile:
    p = Profile(name=str(d.get("name", "default")), description=str(d.get("description", "")))
    p.recycle = str(d.get("recycle", "maybe"))

    seen_keys: set[str] = set()

    def claim(key: str, what: str) -> str:
        if not isinstance(key, str) or not key:
            raise ProfileError(f"{what}: key must be a non-empty string")
        if key in RESERVED_KEYS:
            raise ProfileError(f"{what}: key '{key}' is reserved by nym")
        if key in seen_keys:
            raise ProfileError(f"{what}: key '{key}' is used twice")
        seen_keys.add(key)
        return key

    for i, b in enumerate(d.get("buckets", [])):
        where = f"buckets[{i}]"
        name = str(_req(b, "name", where))
        if name == QUEUE:
            raise ProfileError(f"{where}: 'queue' is reserved")
        if name in p.bucket_names:
            raise ProfileError(f"{where}: duplicate bucket '{name}'")
        colour = str(b.get("colour", "white"))
        if colour not in COLOURS:
            raise ProfileError(f"{where}: unknown colour '{colour}' (use one of {sorted(COLOURS)})")
        p.buckets.append(Bucket(name, claim(_req(b, "key", where), where),
                                str(b.get("label", "")), colour))
    if not p.buckets:
        raise ProfileError("a profile needs at least one bucket")
    if p.recycle and p.recycle not in p.bucket_names:
        p.recycle = ""

    c = d.get("card", {})
    p.card = Card(
        title=str(c.get("title", "{title}")),
        summary=str(c.get("summary", "")),
        show_rest=bool(c.get("show_rest", True)),
        fields=[Field(str(_req(f, "label", "card.fields")), str(_req(f, "path", "card.fields")),
                      bool(f.get("link", False))) for f in c.get("fields", [])],
    )

    s = d.get("status", {})
    p.status = StatusSpec(
        list_command=_argv(s.get("list_command"), "status.list_command"),
        check_command=_argv(s.get("check_command"), "status.check_command"),
        key_regex=str(s.get("key_regex", "")),
        match=str(s.get("match", "{title}")),
        present=str(s.get("present", "installed")),
        absent=str(s.get("absent", "not installed")),
    )
    if p.status.key_regex:
        try:
            re.compile(p.status.key_regex)
        except re.error as e:
            raise ProfileError(f"status.key_regex: {e}") from e

    for i, a in enumerate(d.get("actions", [])):
        where = f"actions[{i}]"
        act = Action(
            name=str(_req(a, "name", where)),
            key=claim(_req(a, "key", where), where),
            run=_argv(a.get("run"), where + ".run"),
            when_status=[str(x) for x in a.get("when_status", [])],
            confirm=bool(a.get("confirm", False)),
            then_move=str(a.get("then_move", "")),
            refresh_status=bool(a.get("refresh_status", False)),
            open_url=str(a.get("open_url", "")),
        )
        if not act.run and not act.open_url:
            raise ProfileError(f"{where}: needs 'run' or 'open_url'")
        if act.then_move and act.then_move not in p.bucket_names:
            raise ProfileError(f"{where}: then_move '{act.then_move}' is not a bucket")
        p.actions.append(act)
    return p


def loads(text: str) -> Profile:
    try:
        return from_dict(tomllib.loads(text))
    except tomllib.TOMLDecodeError as e:
        raise ProfileError(f"invalid TOML: {e}") from e


def default() -> Profile:
    return loads(DEFAULT_TOML)


# -------------------------------------------------------------- templating

_FIELD = re.compile(r"\{([^{}]+)\}")


def dig(obj: Any, path: str) -> Any:
    """Follow a dotted path through nested dicts / lists; None if absent."""
    for part in path.split("."):
        if isinstance(obj, dict):
            obj = obj.get(part)
        elif isinstance(obj, list) and part.isdigit() and int(part) < len(obj):
            obj = obj[int(part)]
        else:
            return None
        if obj is None:
            return None
    return obj


def render(template: str, item: dict) -> str:
    """Substitute ``{key}``, ``{title}``, ``{status}``, ``{notes}`` and
    ``{details.a.b}`` from an item.  Unknown fields render as empty text.
    Substitution is textual only, so it is safe to use inside an argv element."""
    def sub(m: re.Match) -> str:
        name = m.group(1).strip()
        if name.startswith("details."):
            v = dig(item.get("details", {}), name[len("details."):])
        else:
            v = item.get(name)
        if v is None:
            return ""
        if isinstance(v, (dict, list)):
            return str(v)
        return str(v)
    return _FIELD.sub(sub, template)
