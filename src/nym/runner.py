"""Running things: actions, status derivation, opening URLs.  No UI imports,
so everything here is callable from a worker thread and testable."""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import webbrowser
from dataclasses import dataclass

from . import profile as P

# Values substituted into a command must be boring.  Profiles often wrap the
# command in `powershell -Command "..."`, where an imported item named
# `x; Remove-Item ...` would otherwise be executed.
_SAFE = re.compile(r"^[\w.@+/:=,~-]*$")
_FIELD = re.compile(r"\{([^{}]+)\}")
TIMEOUT = 900


class RunError(RuntimeError):
    pass


@dataclass
class Result:
    ok: bool
    output: str


def build_argv(argv: list[str], item: dict) -> list[str]:
    out = []
    for part in argv:
        for m in _FIELD.finditer(part):
            val = P.render(m.group(0), item)
            if not _SAFE.match(val):
                raise RunError(f"refusing to run: {m.group(1)!r} is {val!r}, which has characters "
                               f"unsafe inside a command")
        out.append(P.render(part, item))
    return out


def run_argv(argv: list[str], item: dict, timeout: int = TIMEOUT) -> Result:
    try:
        cmd = build_argv(argv, item)
    except RunError as e:
        return Result(False, str(e))
    if not shutil.which(cmd[0]):
        return Result(False, f"command not found: {cmd[0]}")
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        return Result(False, f"timed out after {timeout}s: {cmd[0]}")
    except OSError as e:
        return Result(False, f"{cmd[0]}: {e}")
    out = (r.stdout + ("\n" + r.stderr if r.stderr.strip() else "")).strip()
    return Result(r.returncode == 0, out)


def is_wsl() -> bool:
    return bool(os.environ.get("WSL_DISTRO_NAME") or os.environ.get("WSL_INTEROP"))


def open_url(url: str) -> Result:
    if not re.match(r"^https?://", url, re.I):
        return Result(False, f"not an http(s) URL: {url}")
    if is_wsl():
        for cmd in (["wslview", url], ["explorer.exe", url]):
            if shutil.which(cmd[0]):
                # explorer.exe exits 1 even when it works, so don't trust the code.
                subprocess.run(cmd, capture_output=True, stdin=subprocess.DEVNULL, timeout=15)
                return Result(True, f"opened {url}")
    if webbrowser.open(url):
        return Result(True, f"opened {url}")
    return Result(False, "no way to open a browser here")


def link_for(item: dict, profile: P.Profile) -> str | None:
    """The item's first link: a link field on the card, else any http URL in details."""
    for f in profile.card.fields:
        if f.link:
            v = P.dig(item.get("details", {}), f.path)
            if isinstance(v, str) and v.startswith("http"):
                return v
    for k in ("url", "homepage", "link"):
        v = item.get("details", {}).get(k)
        if isinstance(v, str) and v.startswith("http"):
            return v
    return None


# ------------------------------------------------------------------ status
def derive_statuses(profile: P.Profile, items: list[tuple[str, str, dict]]) -> dict[str, str]:
    """Bulk status for every item via ``list_command``.  Raises RunError if the
    command fails, so a broken command can't silently mark everything absent."""
    spec = profile.status
    if not spec.list_command:
        return {}
    res = run_argv(spec.list_command, {})
    if not res.ok:
        raise RunError(f"status command failed: {res.output[:300]}")
    rx = re.compile(spec.key_regex) if spec.key_regex else None
    found: set[str] = set()
    for line in res.output.splitlines():
        line = line.strip()
        if not line:
            continue
        if rx:
            m = rx.search(line)
            if not m:
                continue
            line = (m.group(1) if m.groups() else m.group(0)).strip()
        found.add(line)
    out = {}
    for key, title, details in items:
        probe = P.render(spec.match, {"key": key, "title": title, "details": details})
        out[key] = spec.present if probe in found else spec.absent
    return out


def check_status(profile: P.Profile, item: dict) -> str | None:
    spec = profile.status
    if not spec.check_command:
        return None
    return spec.present if run_argv(spec.check_command, item).ok else spec.absent
