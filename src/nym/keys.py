"""`nym keys`: show exactly what key events the terminal delivers.

Terminals differ in how they send Alt+<letter> (usually ESC then the letter);
this makes it visible, with the gap between events, so a binding can be chosen
that really works on your setup.
"""
from __future__ import annotations

import time

from textual import events
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.widgets import Footer, Header, RichLog


class KeyProbe(App):
    ENABLE_COMMAND_PALETTE = False
    TITLE = "nym keys"
    SUB_TITLE = "press keys; ctrl+q or ctrl+c quits"
    BINDINGS = [Binding("ctrl+q", "quit", "Quit"), Binding("ctrl+c", "quit", "Quit", show=False)]

    def __init__(self) -> None:
        super().__init__()
        self._last = time.monotonic()

    def compose(self) -> ComposeResult:
        yield Header()
        yield RichLog(id="log", markup=False, wrap=False)
        yield Footer()

    def on_key(self, e: events.Key) -> None:
        now = time.monotonic()
        gap = (now - self._last) * 1000
        self._last = now
        self.query_one(RichLog).write(
            f"key={e.key!r:18} character={e.character!r:8} +{gap:6.0f} ms   aliases={e.aliases}")
        if e.key not in ("ctrl+q", "ctrl+c"):   # let the quit bindings through
            e.stop()
            e.prevent_default()
