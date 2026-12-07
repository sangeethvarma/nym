"""Source pipeline: turn "a list from somewhere" into clean ``Item``s.

    fetch  ->  parse  ->  normalise  ->  dedupe

A *source* is a function ``(args: list[str]) -> Iterable[Item]`` registered in
``SOURCES``.  Everything after parsing (stripping, dropping blanks, dedupe by
key) is shared, so a new source only has to parse.  Drop your own sources in
``~/.config/nym/sources/*.py`` -- each module may define ``SOURCES = {name: fn}``.
"""
from __future__ import annotations

import csv
import importlib.util
import io
import json
import shutil
import subprocess
import sys
from html.parser import HTMLParser
from pathlib import Path
from typing import Callable, Iterable, Iterator

from .store import Item, config_dir

Source = Callable[[list[str]], Iterable[Item]]


class SourceError(RuntimeError):
    pass


def _read(arg: str) -> str:
    if arg == "-":
        return sys.stdin.read()
    try:
        return Path(arg).expanduser().read_text(encoding="utf-8-sig")
    except OSError as e:
        raise SourceError(f"cannot read {arg}: {e.strerror or e}") from e


# ------------------------------------------------------------ plain text
def lines(args: list[str]) -> Iterator[Item]:
    """One item per line.  ``thing :: details`` or ``thing<TAB>details`` adds a
    one-line description.  Blank lines and ``#`` comments are ignored."""
    if not args:
        raise SourceError("lines: give a file (or - for stdin)")
    for raw in _read(args[0]).splitlines():
        raw = raw.strip()
        if not raw or raw.startswith("#"):
            continue
        for sep in (" :: ", "\t"):
            if sep in raw:
                k, d = raw.split(sep, 1)
                yield Item.make(k.strip(), details={"description": d.strip()})
                break
        else:
            yield Item.make(raw)


def clipboard(args: list[str]) -> Iterator[Item]:
    """The clipboard, one item per line.  Works under WSL (via PowerShell),
    Wayland (wl-paste) and X11 (xclip / xsel)."""
    cmds = [["powershell.exe", "-NoProfile", "-Command", "Get-Clipboard"],
            ["wl-paste", "--no-newline"], ["xclip", "-selection", "clipboard", "-o"],
            ["xsel", "-b", "-o"]]
    for c in cmds:
        if shutil.which(c[0]):
            r = subprocess.run(c, capture_output=True, text=True, timeout=10)
            if r.returncode == 0:
                for line in r.stdout.replace("\r", "").split("\n"):
                    if line.strip():
                        yield Item.make(line.strip())
                return
    raise SourceError("no clipboard tool found (tried powershell.exe, wl-paste, xclip, xsel)")


# ------------------------------------------------------------------ csv
def csv_source(args: list[str]) -> Iterator[Item]:
    """CSV with a header row.  First column is the item; the rest are details.
    ``--key COL`` / ``--title COL`` choose columns by header name."""
    if not args:
        raise SourceError("csv: give a file")
    path, opts = args[0], args[1:]
    key_col = title_col = None
    it = iter(opts)
    for o in it:
        if o == "--key":
            key_col = next(it, None)
        elif o == "--title":
            title_col = next(it, None)
        else:
            raise SourceError(f"csv: unknown option {o}")
    rd = csv.DictReader(io.StringIO(_read(path)))
    cols = rd.fieldnames or []
    if not cols:
        return
    key_col = key_col or cols[0]
    for col in (key_col, title_col):
        if col and col not in cols:
            raise SourceError(f"csv: no column '{col}' (have: {', '.join(cols)})")
    for row in rd:
        details = {c: v for c, v in row.items() if c not in (key_col, title_col) and v not in (None, "")}
        yield Item.make(row[key_col], row.get(title_col) if title_col else None, details)


# ----------------------------------------------------------------- json
def json_source(args: list[str]) -> Iterator[Item]:
    """JSON in any of these shapes:
         {"thing": "details" | {...}}            (dict of thing -> details)
         ["thing", ...]                           (list of strings)
         [{"key"|"name"|"title"|"id": ..., ...}]  (list of objects)
    Details may be nested."""
    if not args:
        raise SourceError("json: give a file")
    try:
        data = json.loads(_read(args[0]))
    except json.JSONDecodeError as e:
        raise SourceError(f"json: invalid JSON in {args[0]}: {e}") from e
    if isinstance(data, dict):
        for k, v in data.items():
            yield Item.make(k, details=v if isinstance(v, dict) else ({"description": v} if v not in (None, "") else {}))
    elif isinstance(data, list):
        for x in data:
            if isinstance(x, dict):
                name = next((x[f] for f in ("key", "name", "title", "id") if x.get(f)), None)
                if name is None:
                    raise SourceError("json: object without key/name/title/id")
                yield Item.make(str(name), details={k: v for k, v in x.items() if k not in ("key", "name", "title", "id")})
            else:
                yield Item.make(str(x))
    else:
        raise SourceError("json: expected an object or a list at the top level")


# ------------------------------------------------------------ bookmarks
class _Bookmarks(HTMLParser):
    """Netscape bookmark export (Chrome / Edge / Firefox 'Export bookmarks')."""
    def __init__(self) -> None:
        super().__init__()
        self.items: list[Item] = []
        self._href: str | None = None
        self._buf: list[str] = []
        self._folders: list[str] = []
        self._pending_folder = False
        self._attrs: dict = {}

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "a" and a.get("href"):
            self._href, self._buf, self._attrs = a["href"], [], a
        elif tag == "h3":
            self._pending_folder, self._buf = True, []

    def handle_data(self, data):
        if self._href is not None or self._pending_folder:
            self._buf.append(data)

    def handle_endtag(self, tag):
        if tag == "a" and self._href is not None:
            title = "".join(self._buf).strip() or self._href
            d = {"url": self._href}
            if self._folders:
                d["folder"] = "/".join(self._folders)
            if self._attrs.get("add_date", "").isdigit():
                d["added"] = int(self._attrs["add_date"])
            self.items.append(Item.make(self._href, title, d))
            self._href = None
        elif tag == "h3" and self._pending_folder:
            self._folders.append("".join(self._buf).strip())
            self._pending_folder = False
        elif tag == "dl" and self._folders:
            self._folders.pop()


def bookmarks(args: list[str]) -> Iterator[Item]:
    if not args:
        raise SourceError("bookmarks: give an exported bookmarks .html file")
    p = _Bookmarks()
    p.feed(_read(args[0]))
    return iter(p.items)


# ---------------------------------------------------------------- scoop
def _scoop_license(v) -> str:
    if isinstance(v, dict):
        return str(v.get("identifier", ""))
    return str(v or "")


def _scoop_arch(m: dict) -> str:
    arch = m.get("architecture")
    if isinstance(arch, dict):
        if "arm64" in arch:
            return "native"
        if "64bit" in arch:
            return "x64 only"
        return "x86 only"
    return "any" if "url" in m else "unknown"


def scoop(args: list[str]) -> Iterator[Item]:
    """Scoop bucket manifests.  Each arg is a bucket directory (the repo root,
    or its ``bucket/`` folder).  Under WSL these live at
    /mnt/c/Users/<you>/scoop/buckets/<name>."""
    if not args:
        raise SourceError("scoop: give one or more bucket directories")
    for a in args:
        root = Path(a).expanduser()
        if not root.is_dir():
            raise SourceError(f"scoop: {a} is not a directory")
        mdir = root / "bucket" if (root / "bucket").is_dir() else root
        bname = root.name
        for f in sorted(mdir.glob("*.json")):
            try:
                m = json.loads(f.read_text(encoding="utf-8-sig"))
            except (json.JSONDecodeError, OSError):
                continue
            if not isinstance(m, dict):
                continue
            name = f.stem
            d = {"description": m.get("description", ""), "homepage": m.get("homepage", ""),
                 "version": m.get("version", ""), "license": _scoop_license(m.get("license")),
                 "bucket": bname, "arm64": _scoop_arch(m)}
            if m.get("notes"):
                d["notes"] = m["notes"] if isinstance(m["notes"], str) else "\n".join(m["notes"])
            yield Item.make(f"{bname}/{name}", name, {k: v for k, v in d.items() if v not in ("", None)})


SOURCES: dict[str, Source] = {
    "lines": lines, "text": lines, "clip": clipboard, "csv": csv_source,
    "json": json_source, "bookmarks": bookmarks, "scoop": scoop,
}


def load_user_sources() -> None:
    d = config_dir() / "sources"
    if not d.is_dir():
        return
    for f in sorted(d.glob("*.py")):
        spec = importlib.util.spec_from_file_location(f"nym_user_source_{f.stem}", f)
        if spec and spec.loader:
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            SOURCES.update(getattr(mod, "SOURCES", {}))


def clean(items: Iterable[Item]) -> list[Item]:
    """Normalise and de-duplicate (first occurrence wins)."""
    seen: set[str] = set()
    out: list[Item] = []
    for it in items:
        it.key = " ".join(it.key.split())
        it.title = " ".join(it.title.split()) or it.key
        if not it.key or it.key in seen:
            continue
        seen.add(it.key)
        out.append(it)
    return out


def run(name: str, args: list[str]) -> list[Item]:
    load_user_sources()
    if name not in SOURCES:
        raise SourceError(f"unknown source '{name}' (have: {', '.join(sorted(SOURCES))})")
    return clean(SOURCES[name](args))
