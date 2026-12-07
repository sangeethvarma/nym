import json
import pytest

from nym import profile as P, runner, sources
from nym.store import Item, Store, View


def make(n=5, profile=None):
    s = Store(":memory:", profile)
    s.upsert([Item.make(f"i{k}", details={"n": k}) for k in range(1, n + 1)])
    return s


def keys(rows):
    return [r["key"] for r in rows]


# ------------------------------------------------------------------ store
def test_move_and_counts():
    s = make()
    s.move("i1", "yes")
    s.move("i2", "no")
    assert s.counts() == {"queue": 3, "yes": 1, "maybe": 0, "no": 1}


def test_skip_goes_to_back_and_queue_never_empties_by_skipping():
    s = make(3)
    s.skip("i1")
    assert keys(s.queue()) == ["i2", "i3", "i1"]
    for k in ("i2", "i3", "i1"):
        s.skip(k)
    assert s.counts()["queue"] == 3 and s.round == 1


def test_skip_sinks_even_under_title_sort():
    s = make(3)
    s.skip("i1")
    v = View(sort="title")
    assert keys(s.queue(v)) == ["i2", "i3", "i1"]


def test_round_advances_when_queue_empties_and_maybes_return():
    s = make(3)
    s.move("i1", "yes")
    s.move("i2", "maybe")
    assert s.round == 1
    r = s.move("i3", "no")
    assert [a["key"] for a in r["advanced"]] == ["i2"]
    assert s.round == 2
    assert keys(s.queue()) == ["i2"]
    assert s.counts()["maybe"] == 0


def test_loop_ends_when_maybe_empty():
    s = make(2)
    s.move("i1", "maybe"); s.move("i2", "maybe")      # -> round 2, both back
    assert s.round == 2 and s.counts()["queue"] == 2
    s.move("i1", "yes"); s.move("i2", "no")
    assert s.round == 2 and s.counts()["queue"] == 0   # nothing to recycle


def test_undo_move_skip_and_round_advance():
    s = make(2)
    s.move("i1", "maybe")
    s.move("i2", "maybe")          # triggers round 2
    assert s.round == 2
    ev = s.undo()                  # undoes the move AND the round advance
    assert ev["key"] == "i2" and s.round == 1
    assert keys(s.queue()) == ["i2"] and keys(s.bucket("maybe")) == ["i1"]
    s.skip("i2"); s.undo()
    assert s.get("i2")["skips"] == 0
    s.undo()
    assert keys(s.queue()) == ["i1", "i2"]
    assert s.undo() is None


def test_undo_restores_original_position():
    s = make(3)
    s.move("i1", "yes")
    s.undo()
    assert keys(s.queue()) == ["i1", "i2", "i3"]


def test_recall_from_bucket_goes_to_back_of_queue():
    s = make(3)
    s.move("i1", "no")
    s.move("i1", "queue")
    assert keys(s.queue()) == ["i2", "i3", "i1"]


def test_reimport_preserves_decisions_notes_tags():
    s = make(2)
    s.move("i1", "yes"); s.set_notes("i1", "hello"); s.set_tags("i1", ["B", "a", "a"])
    added, updated = s.upsert([Item.make("i1", "New title", {"x": 1}), Item.make("i9")])
    assert (added, updated) == (1, 1)
    it = s.get("i1")
    assert it["bucket"] == "yes" and it["notes"] == "hello" and it["tags"] == ["a", "b"]
    assert it["title"] == "New title" and it["details"] == {"x": 1}


def test_filters_and_sorts():
    s = make(4)
    s.set_status("i1", "installed"); s.set_status("i2", "not installed")
    s.set_status("i3", "not installed"); s.set_tags("i3", ["cli"]); s.set_tags("i4", ["zzz"])
    assert keys(s.queue(View(statuses=["not installed"]))) == ["i2", "i3"]
    assert keys(s.queue(View(tags=["cli"]))) == ["i3"]
    assert keys(s.queue(View(text="I4"))) == ["i4"]
    assert keys(s.queue(View(sort="title_desc"))) == ["i4", "i3", "i2", "i1"]
    assert keys(s.queue(View(sort="tag")))[:2] == ["i3", "i4"]          # untagged last
    assert keys(s.queue(View(sort="status")))[:1] == ["i1"]             # 'installed' < 'not installed'
    assert s.queue(View(statuses=[])) == []


def test_derived_status_never_overwrites_user_status():
    s = make(2)
    s.set_status("i1", "mine", "user")
    s.apply_statuses({"i1": "installed", "i2": "installed"})
    assert s.get("i1")["status"] == "mine" and s.get("i2")["status"] == "installed"


def test_view_and_notes_persist(tmp_path):
    p = tmp_path / "x.db"
    s = Store(p); s.upsert([Item.make("a")]); s.set_notes("a", "n"); s.view = View(sort="title", tags=["x"]); s.close()
    s = Store(p)
    assert s.get("a")["notes"] == "n" and s.view.sort == "title" and s.view.tags == ["x"]


def test_changing_profile_rehomes_orphaned_items():
    s = make(2)
    s.move("i1", "no")
    s.set_profile_text(P.loads(P.DEFAULT_TOML.replace('name = "no"', 'name = "nope"')) and
                       P.DEFAULT_TOML.replace('name = "no"', 'name = "nope"'))
    assert s.get("i1")["bucket"] == "queue"


# ---------------------------------------------------------------- profile
def test_profile_rejects_reserved_and_duplicate_keys():
    base = P.DEFAULT_TOML
    with pytest.raises(P.ProfileError, match="reserved"):
        P.loads(base.replace('key = "y"', 'key = "u"'))
    with pytest.raises(P.ProfileError, match="twice"):
        P.loads(base.replace('key = "y"', 'key = "m"'))
    with pytest.raises(P.ProfileError, match="colour"):
        P.loads(base.replace('"green"', '"puce"'))
    with pytest.raises(P.ProfileError, match="TOML"):
        P.loads("[[buckets")


def test_action_then_move_must_name_a_bucket():
    t = P.DEFAULT_TOML + '\n[[actions]]\nname="x"\nkey="z"\nrun="echo hi"\nthen_move="nowhere"\n'
    with pytest.raises(P.ProfileError, match="then_move"):
        P.loads(t)


def test_bundled_profiles_load():
    import importlib.resources as r
    for f in r.files("nym.profiles").iterdir():
        if f.name.endswith(".toml"):
            P.loads(f.read_text())


def test_render_and_dig():
    item = {"key": "k", "title": "T", "details": {"a": {"b": [10, 20]}}}
    assert P.render("{title}-{details.a.b.1}-{details.zip}-{nope}", item) == "T-20--"


# ---------------------------------------------------------------- runner
def test_unsafe_values_are_refused_not_executed(tmp_path):
    marker = tmp_path / "pwned"
    item = {"title": f"x; touch {marker}", "details": {}}
    res = runner.run_argv(["sh", "-c", "echo {title}"], item)
    assert not res.ok and "unsafe" in res.output and not marker.exists()


def test_run_argv_ok_and_missing_command():
    assert runner.run_argv(["echo", "{title}"], {"title": "hi"}) == runner.Result(True, "hi")
    assert "not found" in runner.run_argv(["definitely-not-a-cmd"], {}).output


def test_derive_statuses_with_regex():
    prof = P.loads(P.DEFAULT_TOML + '''
[status]
list_command = ["printf", "Name Version\\nripgrep 14.1\\nfd 9.0\\n"]
key_regex = '^([a-z]+)\\s+[\\d.]+$'
''')
    out = runner.derive_statuses(prof, [("a/ripgrep", "ripgrep", {}), ("a/bat", "bat", {})])
    assert out == {"a/ripgrep": "installed", "a/bat": "not installed"}


def test_failing_status_command_raises_rather_than_marking_all_absent():
    prof = P.loads(P.DEFAULT_TOML + '\n[status]\nlist_command = ["false"]\n')
    with pytest.raises(runner.RunError):
        runner.derive_statuses(prof, [("a", "a", {})])


# ---------------------------------------------------------------- sources
def test_lines_source(tmp_path):
    f = tmp_path / "l.txt"
    f.write_text("# c\nfoo\nbar :: a bar\n\nfoo\nbaz\tthe baz\n")
    items = sources.run("lines", [str(f)])
    assert [i.key for i in items] == ["foo", "bar", "baz"]
    assert items[1].details == {"description": "a bar"}


def test_json_source_shapes(tmp_path):
    f = tmp_path / "d.json"
    f.write_text(json.dumps({"a": "plain", "b": {"x": {"y": 1}}}))
    a, b = sources.run("json", [str(f)])
    assert a.details == {"description": "plain"} and b.details == {"x": {"y": 1}}
    f.write_text(json.dumps([{"name": "n", "u": 1}, "s"]))
    assert [i.key for i in sources.run("json", [str(f)])] == ["n", "s"]
    f.write_text("{oops")
    with pytest.raises(sources.SourceError, match="invalid JSON"):
        sources.run("json", [str(f)])


def test_csv_source(tmp_path):
    f = tmp_path / "d.csv"
    f.write_text("name,url,why\nA,http://a,\nB,http://b,because\n")
    a, b = sources.run("csv", [str(f)])
    assert a.details == {"url": "http://a"} and b.details["why"] == "because"


def test_bookmarks_source(tmp_path):
    f = tmp_path / "b.html"
    f.write_text('''<DL><p><DT><H3>Dev</H3><DL><p><DT><A HREF="https://a.example/x" ADD_DATE="5">Alpha</A>
    <DT><H3>Sub</H3><DL><DT><A HREF="https://b.example">Beta</A></DL></DL><DT><A HREF="https://c.example">Gamma</A></DL>''')
    items = sources.run("bookmarks", [str(f)])
    assert [(i.title, i.details.get("folder")) for i in items] == [
        ("Alpha", "Dev"), ("Beta", "Dev/Sub"), ("Gamma", None)]


def test_scoop_source_handles_both_layouts_and_arm64(tmp_path):
    for layout in ("bucket", ""):
        root = tmp_path / ("main" if layout else "extras")
        d = root / layout if layout else root
        d.mkdir(parents=True)
        (d / "ripgrep.json").write_text(json.dumps(
            {"version": "14", "homepage": "https://x", "license": {"identifier": "MIT"},
             "description": "grep", "architecture": {"64bit": {}, "arm64": {}}}))
        (d / "old.json").write_text(json.dumps({"version": "1", "architecture": {"32bit": {}}}))
        (d / "broken.json").write_text("{")
    items = sources.run("scoop", [str(tmp_path / "main"), str(tmp_path / "extras")])
    assert [i.key for i in items] == ["main/old", "main/ripgrep", "extras/old", "extras/ripgrep"]
    rg = items[1]
    assert rg.title == "ripgrep" and rg.details["arm64"] == "native" and rg.details["license"] == "MIT"
    assert items[0].details["arm64"] == "x86 only"


def test_unknown_source_and_missing_file():
    with pytest.raises(sources.SourceError, match="unknown source"):
        sources.run("nope", [])
    with pytest.raises(sources.SourceError, match="cannot read"):
        sources.run("lines", ["/no/such/file"])
