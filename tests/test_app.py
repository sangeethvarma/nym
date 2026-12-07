import json

import pytest

from nym import profile as P
from nym.app import NymApp
from nym.store import Item, Store, View

PROFILE = P.DEFAULT_TOML + '''
[card]
summary = "description"

[[card.fields]]
label = "Homepage"
path = "homepage"
link = true

[status]
list_command = ["printf", "bat\\n"]

[[actions]]
name = "Install"
key = "i"
run = ["true"]
when_status = ["not installed"]
confirm = true
then_move = "yes"

[[actions]]
name = "Uninstall"
key = "x"
run = ["true"]
when_status = ["installed"]
'''


def store(n=4):
    s = Store(":memory:", PROFILE)
    s.upsert([Item.make(f"extras/app{k}", f"app{k}",
                        {"description": f"The app number {k}", "homepage": f"https://example.org/{k}",
                         "nested": {"a": [1, 2], "b": {"c": "deep"}}}) for k in range(1, n + 1)])
    return s


def queue_keys(s):
    return [r["key"] for r in s.queue()]


async def test_sort_flow_skip_undo_and_round():
    s = store(3)
    app = NymApp(s, "t")
    async with app.run_test(size=(140, 40)) as pilot:
        await pilot.pause()
        assert app.cur["key"] == "extras/app1"
        await pilot.press("y")                       # yes -> next item slides in
        assert app.cur["key"] == "extras/app2"
        await pilot.press("space")                   # skip -> goes to back
        assert queue_keys(s) == ["extras/app3", "extras/app2"]
        assert app.cur["key"] == "extras/app3"
        await pilot.press("m")
        await pilot.press("n")                       # queue empty -> maybe (app3) returns: round 2
        assert s.round == 2 and queue_keys(s) == ["extras/app3"]
        await pilot.press("u")                       # undo the 'n' and the round
        assert s.round == 1 and s.counts()["no"] == 0
        await pilot.press("u", "u")
        assert queue_keys(s) == ["extras/app2", "extras/app3"]   # skip and maybe both reversed
        assert s.counts()["yes"] == 1


async def test_bucket_keys_ignored_inside_modals_and_typing():
    s = store(2)
    app = NymApp(s, "t")
    async with app.run_test(size=(140, 40)) as pilot:
        await pilot.press("t")                       # tag modal
        await pilot.press("y", "n", "m")             # typing into the Input, not sorting
        await pilot.press("enter")
        assert s.counts()["queue"] == 2
        assert s.get("extras/app1")["tags"] == ["ynm"]


async def test_notes_roundtrip():
    s = store(1)
    app = NymApp(s, "t")
    async with app.run_test(size=(140, 40)) as pilot:
        await pilot.press("e")
        await pilot.press(*"hello", "ctrl+s")
        assert s.get("extras/app1")["notes"] == "hello"


async def test_actions_visible_by_status_and_confirm_then_move():
    s = store(2)
    s.set_status("extras/app1", "not installed"); s.set_status("extras/app2", "installed")
    app = NymApp(s, "t")
    async with app.run_test(size=(140, 40)) as pilot:
        await pilot.pause()
        assert app.check_action("act", (0,)) is True and app.check_action("act", (1,)) is False
        await pilot.press("i")                       # confirm modal
        assert app.screen.is_modal
        await pilot.press("y")                       # confirm: must NOT also sort the item
        await pilot.pause(0.5)
        await app.workers.wait_for_complete()
        await pilot.pause()
        assert s.get("extras/app1")["bucket"] == "yes"   # via then_move, exactly once
        assert s.counts()["yes"] == 1 and s.counts()["queue"] == 1


async def test_filter_and_sort_screens_persist_view():
    s = store(3)
    s.set_status("extras/app1", "installed"); s.set_status("extras/app2", "not installed")
    s.set_status("extras/app3", "not installed")
    app = NymApp(s, "t")
    async with app.run_test(size=(140, 40)) as pilot:
        await pilot.press("s")
        await pilot.press("down", "enter")           # Title A→Z
        assert s.view.sort == "title"
        s.view = View(sort="title", statuses=["not installed"])
        app.reload(set(), select_first=True)
        assert [r["key"] for r in s.queue()] == ["extras/app2", "extras/app3"]
        assert app.cur["key"] == "extras/app2"
        await pilot.press("f")
        assert app.screen.is_modal
        await pilot.press("ctrl+r")
        assert not s.view.filtered and s.view.sort == "title"


async def test_status_refresh_from_command():
    s = store(2)
    s.upsert([Item.make("extras/bat", "bat")])
    app = NymApp(s, "t")
    async with app.run_test(size=(140, 40)) as pilot:
        await pilot.pause(0.5)
        await app.workers.wait_for_complete()
        await pilot.pause()
        assert s.get("extras/bat")["status"] == "installed"
        assert s.get("extras/app1")["status"] == "not installed"


async def test_recall_from_bucket_with_focus():
    s = store(2)
    app = NymApp(s, "t")
    async with app.run_test(size=(140, 40)) as pilot:
        await pilot.press("n")
        assert s.counts()["no"] == 1
        app.query_one("#b-no").focus()
        await pilot.pause()
        assert app.cur["key"] == "extras/app1"
        await pilot.press("r")
        assert s.counts()["no"] == 0 and s.get("extras/app1")["bucket"] == "queue"


async def test_empty_states_render():
    s = Store(":memory:", PROFILE)
    app = NymApp(s, "empty")
    async with app.run_test(size=(120, 30)) as pilot:
        await pilot.pause()
        assert app.cur is None
        await pilot.press("y", "space", "e")         # must not crash


async def test_link_opens_via_key_and_via_mouse_click(monkeypatch):
    opened = []
    from nym import runner
    monkeypatch.setattr(runner, "open_url", lambda u: (opened.append(u), runner.Result(True, "ok"))[1])
    s = store(1)
    app = NymApp(s, "t")
    async with app.run_test(size=(140, 40)) as pilot:
        await pilot.pause()
        await pilot.press("o")
        await app.workers.wait_for_complete()
        assert opened == ["https://example.org/1"]
        # the card is: title, blank, summary, blank, Homepage line -> row 4
        await pilot.click("#cardbody", offset=(len("Homepage: ") + 5, 4))
        await app.workers.wait_for_complete()
        assert opened == ["https://example.org/1"] * 2


async def test_tab_cycles_every_pane_even_with_empty_buckets():
    app = NymApp(store(3), "t")
    async with app.run_test(size=(140, 40)) as pilot:
        await pilot.pause()
        seen = [app.focused.id]
        for _ in range(6):
            await pilot.press("tab")
            seen.append(app.focused.id)
        assert seen == ["queue", "card", "b-yes", "b-maybe", "b-no", "queue", "card"]   # wraps round
        await pilot.press("shift+tab")
        assert app.focused.id == "queue"
        await pilot.press("shift+tab")
        assert app.focused.id == "b-no"                   # backwards wraps too


@pytest.mark.parametrize("key", ["f", "t", "s", "e"])
async def test_tab_works_inside_dialogs_and_bucket_keys_still_dont_leak(key):
    s = store(3)
    s.set_status("extras/app1", "installed"); s.set_status("extras/app2", "not installed")
    s.set_tags("extras/app1", ["a"])
    app = NymApp(s, "t")
    async with app.run_test(size=(140, 40)) as pilot:
        await pilot.press(key)
        assert app.screen.is_modal
        before = app.focused
        await pilot.press("tab")
        moved = app.focused is not before
        if key == "f":                       # statuses list -> tags list -> text box
            assert moved and len({type(app.focused).__name__}) == 1
            seen = {id(app.focused)}
            for _ in range(3):
                await pilot.press("tab"); seen.add(id(app.focused))
            assert len(seen) == 3
        await pilot.press("escape")
        assert s.counts() == {"queue": 3, "yes": 0, "maybe": 0, "no": 0}


async def test_alt_n_and_alt_p_move_the_cursor_up_and_down():
    app = NymApp(store(4), "t")
    async with app.run_test(size=(140, 40)) as pilot:
        await pilot.pause()
        assert app.cur["key"] == "extras/app1"
        await pilot.press("alt+n", "alt+n")              # next, next
        assert app.cur["key"] == "extras/app3"
        await pilot.press("alt+p")                        # previous
        assert app.cur["key"] == "extras/app2"
        await pilot.press("s", "alt+n", "enter")          # sort dialog: down one -> Title A→Z
        assert app.store.view.sort == "title"


async def test_key_probe_reports_keys():
    from nym.keys import KeyProbe
    app = KeyProbe()
    async with app.run_test() as pilot:
        await pilot.press("alt+n", "x")
        lines = [str(l.text) for l in app.query_one("#log").lines]
        assert "key='alt+n'" in lines[0] and "key='x'" in lines[1]


@pytest.mark.parametrize("down,up", [("alt+n", "alt+p"), ("ctrl+n", "ctrl+p")])   # n = next, p = previous
async def test_cursor_keys_work_on_main_screen_and_in_dialogs(up, down):
    app = NymApp(store(4), "t")
    async with app.run_test(size=(140, 40)) as pilot:
        await pilot.pause()
        await pilot.press(down, down)
        assert app.cur["key"] == "extras/app3"
        await pilot.press(up)
        assert app.cur["key"] == "extras/app2"
        await pilot.press("s", down, "enter")             # inside a dialog
        assert app.store.view.sort == "title"
        assert app.store.counts()["queue"] == 4           # nothing was sorted by accident


async def test_ctrl_p_opens_no_command_palette_and_escape_closes_dialogs():
    app = NymApp(store(2), "t")
    async with app.run_test(size=(140, 40)) as pilot:
        await pilot.press("ctrl+p")
        assert not app.screen.is_modal
        await pilot.press("f", "escape")
        assert not app.screen.is_modal
