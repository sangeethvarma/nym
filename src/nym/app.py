"""The Textual front end: queue | card | buckets.  All state lives in Store;
this module only renders it and turns keypresses into Store calls."""
from __future__ import annotations

import time

from rich.style import Style
from rich.text import Text
from textual import work
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import (Footer, Header, Input, Label, OptionList, SelectionList, Static, TextArea)
from textual.widgets.option_list import Option
from textual.widgets.selection_list import Selection

from . import profile as P
from . import runner
from .profile import QUEUE
from .store import SORTS, Store, View

_RICH_COLOUR = {"orange": "dark_orange", "purple": "medium_purple"}


def colour(name: str) -> str:
    return _RICH_COLOUR.get(name, name)


# ---------------------------------------------------------------- modals
class _Modal(ModalScreen):
    BINDINGS = [Binding("alt+n,ctrl+n", "cursor_down", "Down", show=False),
                Binding("alt+p,ctrl+p", "cursor_up", "Up", show=False)]
    DEFAULT_CSS = """
    _Modal { align: center middle; }
    _Modal > Vertical { width: 70; max-width: 90%; height: auto; max-height: 85%;
                        border: round $accent; background: $surface; padding: 1 2; }
    _Modal Label.hint { color: $text-muted; margin-top: 1; }
    """

    def action_cursor_up(self) -> None:
        _move_cursor(self.focused, "up")

    def action_cursor_down(self) -> None:
        _move_cursor(self.focused, "down")


def _move_cursor(widget, step: str) -> None:
    fn = getattr(widget, f"action_cursor_{step}", None)
    if fn:
        fn()


class Confirm(_Modal):
    BINDINGS = [Binding("y,enter", "yes", "Yes"), Binding("n,escape", "no", "No")]

    def __init__(self, question: str):
        super().__init__()
        self.question = question

    def compose(self) -> ComposeResult:
        with Vertical():
            yield Label(self.question)
            yield Label("[y/enter] yes   [n/esc] no", classes="hint")

    def action_yes(self) -> None:
        self.dismiss(True)

    def action_no(self) -> None:
        self.dismiss(False)


class TextEntry(_Modal):
    BINDINGS = [Binding("escape", "cancel", "Cancel")]

    def __init__(self, prompt: str, value: str = "", hint: str = ""):
        super().__init__()
        self.prompt, self.value, self.hint = prompt, value, hint

    def compose(self) -> ComposeResult:
        with Vertical():
            yield Label(self.prompt)
            yield Input(self.value, id="entry")
            if self.hint:
                yield Label(self.hint, classes="hint")

    def on_input_submitted(self, e: Input.Submitted) -> None:
        self.dismiss(e.value)

    def action_cancel(self) -> None:
        self.dismiss(None)


class NoteEditor(_Modal):
    BINDINGS = [Binding("ctrl+s", "save", "Save"), Binding("escape", "cancel", "Cancel")]

    def __init__(self, title: str, text: str):
        super().__init__()
        self.title_, self.text = title, text

    def compose(self) -> ComposeResult:
        with Vertical():
            yield Label(f"Notes: {self.title_}")
            yield TextArea(self.text, id="notes")
            yield Label("ctrl+s save · esc cancel", classes="hint")

    def on_mount(self) -> None:
        self.query_one(TextArea).focus()

    def action_save(self) -> None:
        self.dismiss(self.query_one(TextArea).text)

    def action_cancel(self) -> None:
        self.dismiss(None)


class FilterScreen(_Modal):
    BINDINGS = [Binding("ctrl+s", "apply", "Apply"), Binding("escape", "cancel", "Cancel"),
                Binding("ctrl+r", "reset", "Reset")]
    DEFAULT_CSS = """
    FilterScreen SelectionList { height: auto; max-height: 10; margin-bottom: 1; }
    """

    def __init__(self, store: Store):
        super().__init__()
        self.store = store

    def compose(self) -> ComposeResult:
        v = self.store.view
        statuses = self.store.all_statuses()
        tags = self.store.all_tags()
        with Vertical():
            yield Label("Filter the queue")
            if statuses:
                yield Label("Status (tick the ones to show)")
                yield SelectionList(*[Selection(s or "(none)", s, v.statuses is None or s in v.statuses)
                                      for s in statuses], id="statuses")
            if tags:
                yield Label("Tags (any of; none ticked = all)")
                yield SelectionList(*[Selection(t, t, t in v.tags) for t in tags], id="tags")
            yield Label("Text in title or notes")
            yield Input(v.text, id="text")
            yield Label("space tick · tab move · ctrl+s apply · ctrl+r reset · esc cancel", classes="hint")

    def _view(self) -> View:
        old = self.store.view
        sel = self.query("#statuses")
        statuses = None
        if sel:
            chosen = list(sel.first(SelectionList).selected)
            if 0 < len(chosen) < len(self.store.all_statuses()):
                statuses = chosen
        tg = self.query("#tags")
        tags = list(tg.first(SelectionList).selected) if tg else []
        return View(sort=old.sort, statuses=statuses, tags=tags, text=self.query_one("#text", Input).value.strip())

    def action_apply(self) -> None:
        self.dismiss(self._view())

    def action_reset(self) -> None:
        self.dismiss(View(sort=self.store.view.sort))

    def action_cancel(self) -> None:
        self.dismiss(None)


class SortScreen(_Modal):
    BINDINGS = [Binding("escape", "cancel", "Cancel")]

    def __init__(self, current: str):
        super().__init__()
        self.current = current

    def compose(self) -> ComposeResult:
        with Vertical():
            yield Label("Sort the queue")
            yield OptionList(*[Option(("● " if k == self.current else "  ") + label, id=k)
                               for k, label in SORTS.items()], id="sorts")
            yield Label("Skipped items always sink to the back.", classes="hint")

    def on_mount(self) -> None:
        ol = self.query_one(OptionList)
        ol.highlighted = list(SORTS).index(self.current) if self.current in SORTS else 0
        ol.focus()

    def on_option_list_option_selected(self, e: OptionList.OptionSelected) -> None:
        self.dismiss(e.option.id)

    def action_cancel(self) -> None:
        self.dismiss(None)


class HistoryScreen(_Modal):
    BINDINGS = [Binding("escape,q", "close", "Close")]
    DEFAULT_CSS = "HistoryScreen > Vertical { width: 90; height: 80%; } HistoryScreen VerticalScroll { height: 1fr; }"

    def __init__(self, store: Store):
        super().__init__()
        self.store = store

    def compose(self) -> ComposeResult:
        with Vertical():
            yield Label(f"History · now in round {self.store.round}")
            with VerticalScroll():
                yield Static(self._text())
            yield Label("esc close", classes="hint")

    def _text(self) -> Text:
        t = Text()
        evs = self.store.history(300)
        if not evs:
            return Text("Nothing yet.", style="dim")
        last_round = None
        for e in evs:
            if e["round"] != last_round:
                t.append(f"\n── round {e['round']} ──\n", style="bold")
                last_round = e["round"]
            p = e["payload"]
            when = time.strftime("%H:%M:%S", time.localtime(e["ts"]))
            what = {"move": f"{p.get('from')} → {p.get('to')}", "skip": "skipped"}.get(e["kind"], e["kind"])
            if p.get("advanced"):
                what += f"   (round advanced: {len(p['advanced'])} back in queue)"
            t.append(f"{when}  {e['key']}  {what}\n", style="strike dim" if e["undone"] else "")
        return t

    def action_close(self) -> None:
        self.dismiss(None)


# ------------------------------------------------------------------- app
class NymApp(App):
    TITLE = "nym"
    CSS = """
    #main { height: 1fr; }
    #left { width: 30%; min-width: 24; }
    #middle { width: 1fr; }
    #right { width: 28%; min-width: 22; }
    #left, .bucket { border: round $primary-darken-1; }
    #left:focus-within, .bucket:focus-within { border: round $accent; }
    #queue { height: 1fr; border: none; background: transparent; }
    .bucket { background: transparent; }
    .bucket { height: 1fr; }
    #card { height: 1fr; border: round $primary-darken-1; padding: 0 1; }
    #cardbody { height: auto; }
    #choices { height: auto; padding: 0 1; }
    #jobs { height: auto; padding: 0 2; color: $warning; }
    OptionList { padding: 0; }
    """
    BINDINGS = [
        Binding("space,l", "skip", "Later"),
        Binding("u", "undo", "Undo"),
        Binding("e", "notes", "Notes"),
        Binding("t", "tags", "Tags"),
        Binding("f", "filter", "Filter"),
        Binding("s", "sort", "Sort"),
        Binding("o", "open_link", "Open link"),
        Binding("r", "recall", "Re-queue", show=False),
        Binding("R", "refresh_status", "Refresh status", show=False),
        Binding("H", "history", "History", show=False),
        Binding("escape", "focus_queue", "Queue", show=False),
        Binding("q", "quit", "Quit"),
        # Alt is stripped by some terminal setups (it arrives as a bare letter), so Ctrl works too.
        Binding("alt+n,ctrl+n", "cursor_down", "Down", show=False),
        Binding("alt+p,ctrl+p", "cursor_up", "Up", show=False),
    ]
    ENABLE_COMMAND_PALETTE = False   # ctrl+p is ours; the palette is of no use here
    # Actions defined by nym.  Everything else (Tab, focus, scrolling, the
    # command palette ...) belongs to Textual and must never be gated here.
    OWN_ACTIONS = {"skip", "undo", "notes", "tags", "filter", "sort", "open_link", "recall",
                   "refresh_status", "history", "focus_queue", "move", "act", "open_url"}
    NEEDS_ITEM = {"skip", "notes", "tags", "recall", "move", "act", "open_link"}

    def __init__(self, store: Store, name: str = "list"):
        super().__init__()
        self.store = store
        self.list_name = name
        self.profile = store.profile
        self.cur: dict | None = None        # light row of the highlighted item
        self.jobs: dict[int, str] = {}
        self._job_id = 0
        self.limits: dict[str, int] = {}

    # --------------------------------------------------------- layout
    def compose(self) -> ComposeResult:
        yield Header()
        with Horizontal(id="main"):
            with Vertical(id="left"):
                yield OptionList(id="queue")
            with Vertical(id="middle"):
                with VerticalScroll(id="card"):
                    yield Static(id="cardbody")
                yield Static(id="choices")
                yield Static(id="jobs")
            with Vertical(id="right"):
                for b in self.profile.buckets:
                    yield OptionList(id=f"b-{b.name}", classes="bucket")
        yield Footer()

    def on_mount(self) -> None:
        self.title = f"nym · {self.list_name}"
        for b in self.profile.buckets:
            self.bind(b.key, f"move('{b.name}')", description=b.title)
            ol = self.query_one(f"#b-{b.name}", OptionList)
            ol.styles.border = ("round", colour(b.colour))
        for i, a in enumerate(self.profile.actions):
            self.bind(a.key, f"act({i})", description=a.name)
        self.query_one("#left").border_title = "Queue"
        self.query_one("#card").border_title = "Item"
        self.reload(select_first=True)
        self.query_one("#queue").focus()
        if self.profile.status.list_command:
            self.action_refresh_status(quiet=True)

    # ------------------------------------------------------ rendering
    def _item_prompt(self, r: dict) -> Text:
        t = Text(r["title"], no_wrap=True, overflow="ellipsis")
        if r.get("skips"):
            t.append(" ↻", style="dim")
        if r["status"]:
            t.append(f"  {r['status']}", style="dim italic")
        if r["tags"]:
            t.append("  #" + " #".join(r["tags"]), style="dim cyan")
        return t

    WINDOW = 150     # rows rendered per list; laying out thousands of rows per keypress is slow
    MORE = "__more__"

    def _fill(self, ol: OptionList, rows: list[dict], keep_index: int | None) -> None:
        limit = self.limits.get(ol.id, self.WINDOW)
        opts = [Option(self._item_prompt(r), id=r["key"]) for r in rows[:limit]]
        if len(rows) > limit:
            opts.append(Option(Text(f"… {len(rows) - limit} more (enter to show more)", style="dim italic"),
                               id=self.MORE))
        ol.clear_options()
        ol.add_options(opts)
        if opts:
            ol.highlighted = min(keep_index or 0, len(opts) - 1)

    def on_option_list_option_selected(self, e: OptionList.OptionSelected) -> None:
        if e.option.id == self.MORE and e.option_list.id:
            lid = e.option_list.id
            self.limits[lid] = self.limits.get(lid, self.WINDOW) + 500
            self.reload({lid[2:]} if lid.startswith("b-") else set())

    def reload(self, buckets: set[str] | None = None, select_first: bool = False) -> None:
        """Re-render the queue and the named bucket lists (default: all)."""
        s = self.store
        counts = s.counts()
        if select_first:
            self.limits.pop("queue", None)
        q = self.query_one("#queue", OptionList)
        rows = s.queue()
        self._fill(q, rows, None if select_first else q.highlighted)
        view = s.view
        bits = [f"sort: {SORTS.get(view.sort, view.sort)}"]
        if view.filtered:
            bits.append(f"showing {len(rows)} of {counts[QUEUE]}")
        left = self.query_one("#left")
        left.border_title = f"Queue · {counts[QUEUE]}"
        left.border_subtitle = " · ".join(bits)
        for b in self.profile.buckets:
            if buckets is None or b.name in buckets:
                self._fill(self.query_one(f"#b-{b.name}", OptionList), s.bucket(b.name), None)
            self.query_one(f"#b-{b.name}").border_title = f"{b.title} · {counts[b.name]}"
        self.sub_title = f"{self.profile.name} · round {s.round}"
        self._sync_current()

    def _focused_list(self) -> OptionList:
        f = self.focused
        return f if isinstance(f, OptionList) and f.id and (f.id == "queue" or f.id.startswith("b-")) \
            else self.query_one("#queue", OptionList)

    def _sync_current(self) -> None:
        ol = self._focused_list()
        key = None
        if ol.highlighted is not None and ol.option_count:
            key = ol.get_option_at_index(ol.highlighted).id
            if key == self.MORE:
                key = None
        self.cur = self.store.get(key) if key else None
        self._draw_card()
        self.refresh_bindings()

    def on_option_list_option_highlighted(self, e: OptionList.OptionHighlighted) -> None:
        if e.option_list is self._focused_list():
            self._sync_current()

    def on_descendant_focus(self, e) -> None:
        self._sync_current()

    # ----------------------------------------------------------- card
    def _link(self, t: Text, url: str) -> None:
        t.append(url, style=Style(color="cyan", underline=True, meta={"@click": f"app.open_url({url!r})"}))

    def _value(self, t: Text, v, indent: int) -> None:
        pad = "  " * indent
        if isinstance(v, dict):
            for k, x in v.items():
                if isinstance(x, (dict, list)):
                    t.append(f"\n{pad}{k}:", style="bold dim")
                    self._value(t, x, indent + 1)
                else:
                    t.append(f"\n{pad}{k}: ", style="bold dim")
                    self._value(t, x, indent)
        elif isinstance(v, list):
            for x in v:
                t.append(f"\n{pad}• ")
                if isinstance(x, (dict, list)):
                    self._value(t, x, indent + 1)
                else:
                    self._value(t, x, indent)
        elif isinstance(v, str) and v.startswith(("http://", "https://")) and " " not in v:
            self._link(t, v)
        else:
            t.append(str(v))

    def _draw_card(self) -> None:
        body = self.query_one("#cardbody", Static)
        choices = self.query_one("#choices", Static)
        card = self.query_one("#card")
        if not self.cur:
            counts = self.store.counts()
            t = Text()
            if sum(counts.values()) == 0:
                t.append("This list is empty.\n\n", style="bold")
                t.append(f"Add items with:  nym import {self.list_name} <source> ...")
            else:
                t.append("Nothing in the queue.\n\n", style="bold")
                if self.store.view.filtered:
                    t.append("A filter is hiding items: press f, then ctrl+r to reset it.\n\n")
                elif counts[QUEUE] == 0:
                    t.append("All sorted. ")
                for b in self.profile.buckets:
                    t.append(f"{b.title}: {counts[b.name]}   ", style=colour(b.colour))
            body.update(t)
            choices.update("")
            card.border_title = "Item"
            return

        item = self.store.get(self.cur["key"])
        d, c = item["details"], self.profile.card
        card.border_title = P.render(c.title, item) or item["title"]
        t = Text()
        t.append(P.render(c.title, item) or item["title"], style="bold")
        if item["status"]:
            t.append(f"   [{item['status']}]", style="reverse")
        if item["bucket"] != QUEUE:
            t.append(f"   in {item['bucket']}", style="dim")
        used = set()
        if c.summary:
            used.add(c.summary.split(".")[0])
            s = P.dig(d, c.summary)
            if s:
                t.append("\n\n" + str(s))
        t.append("\n")
        for f in c.fields:
            used.add(f.path.split(".")[0])
            v = P.dig(d, f.path)
            if v in (None, "", [], {}):
                continue
            t.append(f"\n{f.label}: ", style="bold dim")
            if f.link and isinstance(v, str):
                self._link(t, v)
            else:
                self._value(t, v, 1)
        if c.show_rest:
            rest = {k: v for k, v in d.items() if k not in used and v not in (None, "", [], {})}
            if rest:
                self._value(t, rest, 0)
        if item["tags"]:
            t.append("\n\nTags: ", style="bold dim")
            t.append(", ".join(item["tags"]), style="cyan")
        t.append("\n\nNotes", style="bold dim")
        t.append("  (e to edit)\n", style="dim")
        t.append(item["notes"] or "—", style="" if item["notes"] else "dim")
        body.update(t)
        choices.update(self._choices(item))

    def _choices(self, item: dict) -> Text:
        t = Text()

        def chip(key: str, label: str, col: str, click: str) -> None:
            st = Style(meta={"@click": click})
            t.append(f" {key} ", style=Style(bgcolor=colour(col), color="black", bold=True, meta=st.meta))
            t.append(f" {label}  ", style=Style(meta=st.meta))

        for b in self.profile.buckets:
            if item["bucket"] != b.name:
                chip(b.key, b.title, b.colour, f"app.move({b.name!r})")
        if item["bucket"] == QUEUE:
            chip("space", "Later", "white", "app.skip")
        else:
            chip("r", "Re-queue", "white", "app.recall")
        for i, a in enumerate(self.profile.actions):
            if not a.when_status or item["status"] in a.when_status:
                chip(a.key, a.name, "blue", f"app.act({i})")
        return t

    # ------------------------------------------------------ gating
    def check_action(self, action: str, parameters: tuple) -> bool | None:
        if action not in self.OWN_ACTIONS:
            return True
        if self.screen.is_modal:          # bucket keys must not fire under a dialog
            return False
        cur = self.cur
        if action in self.NEEDS_ITEM and cur is None:
            return False
        if action == "skip":
            return cur["bucket"] == QUEUE
        if action == "recall":
            return cur["bucket"] != QUEUE
        if action == "move":
            return cur["bucket"] != parameters[0]
        if action == "act":
            a = self.profile.actions[parameters[0]]
            return not a.when_status or cur["status"] in a.when_status
        if action == "open_link":
            return runner.link_for(self.store.get(cur["key"]), self.profile) is not None
        return True

    # ---------------------------------------------------- actions
    def _moved(self, key: str, to: str, frm: str | None = None) -> None:
        frm = frm or (self.cur["bucket"] if self.cur else QUEUE)
        res = self.store.move(key, to)
        if res is None:
            return
        self.reload({frm, to, *(self.profile.bucket_names if res["advanced"] else ())})
        if res["advanced"]:
            self.notify(f"Round {self.store.round}: {len(res['advanced'])} item(s) from "
                        f"{self.profile.maybe_bucket} are back in the queue.", title="New round")

    def action_move(self, bucket: str) -> None:
        if self.cur:
            self._moved(self.cur["key"], bucket)

    def action_skip(self) -> None:
        if self.cur and self.store.skip(self.cur["key"]):
            self.reload(set())

    def action_recall(self) -> None:
        if self.cur:
            self._moved(self.cur["key"], QUEUE)

    def action_undo(self) -> None:
        ev = self.store.undo()
        if ev is None:
            self.notify("Nothing to undo.", severity="warning")
            return
        self.reload()
        self.notify(f"Undid {ev['kind']} of {ev['key']}.")

    def action_cursor_up(self) -> None:
        _move_cursor(self.focused, "up")

    def action_cursor_down(self) -> None:
        _move_cursor(self.focused, "down")

    def action_focus_queue(self) -> None:
        self.query_one("#queue").focus()

    def action_notes(self) -> None:
        if not self.cur:
            return
        key, it = self.cur["key"], self.store.get(self.cur["key"])

        def done(text: str | None) -> None:
            if text is not None:
                self.store.set_notes(key, text.rstrip())
                self._draw_card()
        self.push_screen(NoteEditor(it["title"], it["notes"]), done)

    def action_tags(self) -> None:
        if not self.cur:
            return
        key, it = self.cur["key"], self.store.get(self.cur["key"])
        known = self.store.all_tags()

        def done(text: str | None) -> None:
            if text is not None:
                self.store.set_tags(key, text.split(","))
                self.reload(set(self.profile.bucket_names))
        self.push_screen(TextEntry(f"Tags for {it['title']} (comma separated)", ", ".join(it["tags"]),
                                   ("existing: " + ", ".join(known)) if known else ""), done)

    def action_filter(self) -> None:
        def done(v: View | None) -> None:
            if v is not None:
                self.store.view = v
                self.reload(set(), select_first=True)
        self.push_screen(FilterScreen(self.store), done)

    def action_sort(self) -> None:
        def done(k: str | None) -> None:
            if k:
                v = self.store.view
                v.sort = k
                self.store.view = v
                self.reload(set(), select_first=True)
        self.push_screen(SortScreen(self.store.view.sort), done)

    def action_history(self) -> None:
        self.push_screen(HistoryScreen(self.store))

    def action_open_link(self) -> None:
        if self.cur:
            url = runner.link_for(self.store.get(self.cur["key"]), self.profile)
            if url:
                self.action_open_url(url)

    def action_open_url(self, url: str) -> None:
        self._open_in_browser(url)

    @work(thread=True, group="open")
    def _open_in_browser(self, url: str) -> None:
        res = runner.open_url(url)
        self.call_from_thread(self.notify, res.output[:200], severity="information" if res.ok else "error")

    # ------------------------------------------- background commands
    def _job(self, label: str) -> int:
        self._job_id += 1
        self.jobs[self._job_id] = label
        self._draw_jobs()
        return self._job_id

    def _job_done(self, jid: int) -> None:
        self.jobs.pop(jid, None)
        self._draw_jobs()

    def _draw_jobs(self) -> None:
        self.query_one("#jobs", Static).update(
            Text("⏳ " + " · ".join(self.jobs.values())) if self.jobs else "")

    def action_act(self, idx: int) -> None:
        if not self.cur:
            return
        a, item = self.profile.actions[idx], self.store.get(self.cur["key"])
        if a.confirm:
            self.push_screen(Confirm(f"{a.name} “{item['title']}”?"),
                             lambda ok: ok and self._start_action(a, item))
        else:
            self._start_action(a, item)

    def _start_action(self, a: P.Action, item: dict) -> None:
        if a.open_url:
            self._open_in_browser(P.render(a.open_url, item))
            return
        jid = self._job(f"{a.name} {item['title']}")
        self._run_action(a, item, jid)

    @work(thread=True, group="actions")
    def _run_action(self, a: P.Action, item: dict, jid: int) -> None:
        res = runner.run_argv(a.run, item)
        self.call_from_thread(self._action_finished, a, item, jid, res)

    def _action_finished(self, a: P.Action, item: dict, jid: int, res: runner.Result) -> None:
        self._job_done(jid)
        tail = res.output.strip().splitlines()[-1][:160] if res.output.strip() else ""
        if not res.ok:
            self.notify(f"{a.name} {item['title']} failed: {tail or 'no output'}", severity="error", timeout=12)
            return
        self.notify(f"{a.name} {item['title']}: done. {tail}", timeout=6)
        if a.then_move and self.store.get(item["key"])["bucket"] != a.then_move:
            self._moved(item["key"], a.then_move, self.store.get(item["key"])["bucket"])
        if a.refresh_status:
            self.action_refresh_status(quiet=True, only=item)

    def action_refresh_status(self, quiet: bool = False, only: dict | None = None) -> None:
        spec = self.profile.status
        if not spec.enabled:
            if not quiet:
                self.notify("This list's profile defines no status command.", severity="warning")
            return
        if spec.list_command:
            jid = self._job("refreshing status")
            self._status_bulk(list(self.store.keys_and_titles()), jid, quiet)
        else:
            tgt = only or (self.store.get(self.cur["key"]) if self.cur else None)
            if tgt:
                jid = self._job(f"checking {tgt['title']}")
                self._status_one(tgt, jid)

    @work(thread=True, group="status")
    def _status_bulk(self, items, jid: int, quiet: bool) -> None:
        try:
            out, err = runner.derive_statuses(self.profile, items), None
        except runner.RunError as e:
            out, err = {}, str(e)
        self.call_from_thread(self._status_done, out, err, jid, quiet)

    def _status_done(self, out: dict, err: str | None, jid: int, quiet: bool) -> None:
        self._job_done(jid)
        if err:
            self.notify(err, severity="error", timeout=10)
            return
        n = self.store.apply_statuses(out)
        self.reload(set(), select_first=False)
        if not quiet:
            self.notify(f"Status refreshed for {n} item(s).")

    @work(thread=True, group="status")
    def _status_one(self, item: dict, jid: int) -> None:
        st = runner.check_status(self.profile, item)
        self.call_from_thread(self._status_one_done, item, st, jid)

    def _status_one_done(self, item: dict, st: str | None, jid: int) -> None:
        self._job_done(jid)
        if st:
            self.store.apply_statuses({item["key"]: st})
            self.reload(set())
