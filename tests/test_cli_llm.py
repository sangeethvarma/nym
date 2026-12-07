import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest
from click.testing import CliRunner

from nym import llm
from nym import profile as P
from nym.cli import main
from nym.store import Store, list_path

GOOD = '''Here you go:
```toml
name = "tools"
description = "tools to try"
recycle = "maybe"

[[buckets]]
name = "try"
key = "y"
colour = "green"

[[buckets]]
name = "maybe"
key = "m"
colour = "yellow"

[[buckets]]
name = "never"
key = "n"
colour = "red"

[[actions]]
name = "Install"
key = "i"
run = ["echo", "{title}"]
confirm = true
```'''
BAD = 'name = "x"\n[[buckets]]\nname = "a"\nkey = "u"\n'      # 'u' is reserved


class Fake(BaseHTTPRequestHandler):
    replies: list = []
    seen: list = []

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        Fake.seen.append((self.path, self.headers.get("Authorization"), body))
        code, content = Fake.replies.pop(0)
        self.send_response(code); self.send_header("Content-Type", "application/json"); self.end_headers()
        self.wfile.write(json.dumps({"choices": [{"message": {"content": content}}]} if code == 200
                                    else {"error": content}).encode())

    def log_message(self, *a):
        pass


@pytest.fixture
def server():
    srv = HTTPServer(("127.0.0.1", 0), Fake)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    Fake.replies, Fake.seen = [], []
    yield f"http://127.0.0.1:{srv.server_port}"
    srv.shutdown()


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setenv("NYM_DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("NYM_CONFIG_DIR", str(tmp_path / "conf"))
    for k in ("NYM_LLM_PROVIDER", "NYM_LLM_MODEL", "NYM_LLM_BASE_URL", "OPENROUTER_API_KEY", "GEMINI_API_KEY"):
        monkeypatch.delenv(k, raising=False)


# --------------------------------------------------------------------- llm
def test_draft_valid_first_time(server):
    Fake.replies = [(200, GOOD)]
    cfg = llm.Config("ollama", "m", server, None)
    text, prof = llm.draft_profile(cfg, "tools", [{"key": "a"}])
    assert prof.bucket_names == ["yes" if False else "try", "maybe", "never"] and prof.actions[0].confirm
    assert Fake.seen[0][0] == "/chat/completions" and Fake.seen[0][1] is None


def test_draft_invalid_is_fed_back_once_then_fixed(server):
    Fake.replies = [(200, BAD), (200, GOOD)]
    _, prof = llm.draft_profile(llm.Config("ollama", "m", server, None), "x", [])
    assert prof.name == "tools"
    retry = Fake.seen[1][2]["messages"]
    assert "reserved" in retry[-1]["content"] and retry[-2]["role"] == "assistant"


def test_draft_gives_up_after_two_bad_replies(server):
    Fake.replies = [(200, BAD), (200, BAD)]
    with pytest.raises(llm.LLMError, match="valid profile"):
        llm.draft_profile(llm.Config("ollama", "m", server, None), "x", [])


def test_http_error_and_unreachable_are_clear(server):
    Fake.replies = [(401, "bad key")]
    with pytest.raises(llm.LLMError, match="HTTP 401"):
        llm.chat(llm.Config("openrouter", "m", server, "k"), [])
    with pytest.raises(llm.LLMError, match="Is Ollama running|cannot reach"):
        llm.chat(llm.Config("ollama", "m", "http://127.0.0.1:9", None), [], timeout=2)


def test_config_providers(monkeypatch):
    assert llm.load_config({}).provider == "ollama"
    with pytest.raises(llm.LLMError, match="OPENROUTER_API_KEY"):
        llm.load_config({"NYM_LLM_PROVIDER": "openrouter"})
    c = llm.load_config({"NYM_LLM_PROVIDER": "gemini", "GEMINI_API_KEY": "k", "NYM_LLM_MODEL": "g"})
    assert c.base_url.endswith("/v1beta/openai") and c.api_key == "k" and c.model == "g"
    with pytest.raises(llm.LLMError, match="unknown provider"):
        llm.load_config({"NYM_LLM_PROVIDER": "skynet"})


def test_config_file_and_bearer_header(server, tmp_path, monkeypatch):
    (tmp_path / "conf").mkdir()
    (tmp_path / "conf" / "config.toml").write_text(f'[llm]\nprovider="openrouter"\nmodel="x/y"\nbase_url="{server}"\n')
    monkeypatch.setenv("OPENROUTER_API_KEY", "sekret")
    Fake.replies = [(200, "hi")]
    cfg = llm.load_config()
    assert cfg.model == "x/y" and llm.chat(cfg, [{"role": "user", "content": "hi"}]) == "hi"
    assert Fake.seen[0][1] == "Bearer sekret"


# --------------------------------------------------------------------- cli
def run(*args, **kw):
    return CliRunner().invoke(main, list(args), **kw)


def test_import_run_export_roundtrip(tmp_path):
    f = tmp_path / "a.txt"
    f.write_text("alpha :: first\nbeta\n")
    r = run("import", "things", "lines", str(f))
    assert r.exit_code == 0 and "2 new" in r.output
    assert "0 new, 2 refreshed" in run("import", "things", "lines", str(f)).output
    s = Store(list_path("things")); s.move("alpha", "yes"); s.close()
    out = json.loads(run("export", "things").output)
    assert {i["key"]: i["bucket"] for i in out["items"]} == {"alpha": "yes", "beta": "queue"}
    assert "things" in run().output and "yes 1" in run().output


def test_import_with_bundled_profile_and_switch(tmp_path):
    f = tmp_path / "a.txt"; f.write_text("x\n")
    assert run("import", "l", "lines", str(f), "-p", "keep-trash").exit_code == 0
    assert Store(list_path("l")).profile.bucket_names == ["keep", "later", "trash"]
    assert run("profile", "l", "--set", "scoop").exit_code == 0
    assert "scoop" in run("profile", "l").output
    assert "keep-trash" in run("profiles").output


def test_friendly_errors(tmp_path):
    r = run("import", "l", "lines", "/no/such")
    assert r.exit_code == 1 and "cannot read" in r.output and "Traceback" not in r.output
    assert "no list 'zzz'" in run("export", "zzz").output
    assert "no profile" in run("import", "l", "lines", str(tmp_path), "-p", "nope").output
    assert "l" not in __import__("nym.store", fromlist=["x"]).existing_lists()   # nothing left behind


def test_draft_command_confirms_before_applying(server, monkeypatch, tmp_path):
    f = tmp_path / "a.txt"; f.write_text("x\n"); run("import", "l", "lines", str(f))
    monkeypatch.setenv("NYM_LLM_BASE_URL", server)
    Fake.replies = [(200, GOOD)]
    r = run("draft", "l", "tools", input="n\n")
    assert "Not applied" in r.output and "will run on your machine" in r.output
    assert Store(list_path("l")).profile.name == "default"
    Fake.replies = [(200, GOOD)]
    r = run("draft", "l", "tools", "--save-as", "mytools", "-y")
    assert "Applied" in r.output and Store(list_path("l")).profile.name == "tools"
    assert (tmp_path / "conf" / "profiles" / "mytools.toml").exists()
