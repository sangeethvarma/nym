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
