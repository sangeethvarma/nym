"""Optional LLM help: draft a profile from a description of the list.

One OpenAI-compatible chat client covers all three backends:

    ollama      http://localhost:11434/v1               (no key)
    openrouter  https://openrouter.ai/api/v1            (OPENROUTER_API_KEY)
    gemini      https://generativelanguage.googleapis.com/v1beta/openai/   (GEMINI_API_KEY)

Configure in ~/.config/nym/config.toml:

    [llm]
    provider = "openrouter"
    model = "..."
    # base_url = "..."      # override, e.g. Ollama running on the Windows side
    # api_key_env = "..."

or per-run with NYM_LLM_PROVIDER / NYM_LLM_MODEL / NYM_LLM_BASE_URL.

The model only ever *drafts* TOML.  The draft is validated by the same parser
as hand-written profiles and shown to the user before it is saved; nothing it
proposes runs until the user presses that action's key.
"""
from __future__ import annotations

import json
import os
import re
import tomllib
import urllib.error
import urllib.request
from dataclasses import dataclass

from . import profile as P
from .store import config_dir

PROVIDERS = {
    "ollama": {"base_url": "http://localhost:11434/v1", "key_env": None, "model": "llama3.2"},
    "openrouter": {"base_url": "https://openrouter.ai/api/v1", "key_env": "OPENROUTER_API_KEY",
                   "model": "openrouter/auto"},
    "gemini": {"base_url": "https://generativelanguage.googleapis.com/v1beta/openai",
               "key_env": "GEMINI_API_KEY", "model": "gemini-2.5-flash"},
}


class LLMError(RuntimeError):
    pass


@dataclass
class Config:
    provider: str
    model: str
    base_url: str
    api_key: str | None


def load_config(env: dict | None = None) -> Config:
    env = os.environ if env is None else env
    conf: dict = {}
    f = config_dir() / "config.toml"
    if f.exists():
        try:
            conf = tomllib.loads(f.read_text()).get("llm", {})
        except tomllib.TOMLDecodeError as e:
            raise LLMError(f"{f}: {e}") from e
    provider = env.get("NYM_LLM_PROVIDER") or conf.get("provider") or "ollama"
    if provider not in PROVIDERS:
        raise LLMError(f"unknown provider '{provider}' (use one of: {', '.join(PROVIDERS)})")
    d = PROVIDERS[provider]
    key_env = conf.get("api_key_env") or d["key_env"]
    key = env.get(key_env) if key_env else None
    if d["key_env"] and not key:
        raise LLMError(f"{provider} needs an API key: set {key_env} in the environment")
    return Config(provider,
                  env.get("NYM_LLM_MODEL") or conf.get("model") or d["model"],
                  (env.get("NYM_LLM_BASE_URL") or conf.get("base_url") or d["base_url"]).rstrip("/"),
                  key)


def chat(cfg: Config, messages: list[dict], timeout: int = 180) -> str:
    body = json.dumps({"model": cfg.model, "messages": messages, "temperature": 0.2}).encode()
    req = urllib.request.Request(cfg.base_url + "/chat/completions", data=body, method="POST",
                                 headers={"Content-Type": "application/json"})
    if cfg.api_key:
        req.add_header("Authorization", f"Bearer {cfg.api_key}")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            data = json.loads(r.read())
    except urllib.error.HTTPError as e:
        detail = e.read().decode("utf-8", "replace")[:300]
        raise LLMError(f"{cfg.provider} returned HTTP {e.code}: {detail}") from e
    except urllib.error.URLError as e:
        hint = ""
        if cfg.provider == "ollama":
            hint = " (is Ollama running? Under WSL, set NYM_LLM_BASE_URL to the Windows host's address)"
        raise LLMError(f"cannot reach {cfg.base_url}: {e.reason}{hint}") from e
    except (TimeoutError, json.JSONDecodeError) as e:
        raise LLMError(f"bad or slow response from {cfg.provider}: {e}") from e
    try:
        return data["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError) as e:
        raise LLMError(f"unexpected response shape: {str(data)[:200]}") from e


SPEC = """\
You design a "profile" for nym, a terminal app that sorts a list of items into buckets one at a time.
Reply with ONE TOML document only (optionally inside a ```toml fence), no commentary.

Schema:
name = "short-name"
description = "one line"
recycle = "<bucket name>"        # the 'maybe-like' bucket whose items return to the queue when it empties

[[buckets]]                      # 2-5 buckets, the decisions the user makes
name = "yes"                     # lowercase word
key = "y"                        # one lowercase letter, unique across buckets AND actions
colour = "green"                 # one of: green red yellow blue magenta cyan white orange purple
label = "Yes"                    # optional display name

[card]
title = "{title}"
summary = "description"          # dotted path into the item's details; optional
[[card.fields]]
label = "Homepage"
path = "homepage"                # dotted path into details
link = true                      # true if the value is a URL

[status]                         # OPTIONAL; only if the items have an external state worth checking
list_command = ["cmd", "arg"]    # prints one identifier per line; items whose {title} appears are 'present'
present = "installed"
absent = "not installed"

[[actions]]                      # OPTIONAL extra commands the user can trigger per item
name = "Install"
key = "i"
run = ["cmd", "{title}"]         # argv list. Placeholders: {key} {title} {status} {details.path.to.field}
when_status = ["not installed"]  # show only for these statuses; omit for always
confirm = true                   # true for anything that installs, deletes or modifies things
then_move = "yes"                # optional bucket to move the item to on success

Rules: never use these keys (reserved): space l u e t f s o r R H q.
Use only fields that exist in the sample items' details.  Do not invent commands you are unsure of;
prefer fewer, correct actions.  If the list is plain text, a card with no fields is fine.
"""


def extract_toml(reply: str) -> str:
    m = re.search(r"```(?:toml)?\s*\n(.*?)```", reply, re.S)
    return (m.group(1) if m else reply).strip()


def draft_profile(cfg: Config, description: str, samples: list[dict], tries: int = 2) -> tuple[str, P.Profile]:
    """Ask the model for a profile; on a validation error feed it back once."""
    sample_txt = json.dumps(samples[:6], indent=1, default=str)[:4000]
    msgs = [{"role": "system", "content": SPEC},
            {"role": "user", "content": f"The list: {description}\n\nSample items (key, title, details):\n{sample_txt}"}]
    err = ""
    for _ in range(tries):
        reply = chat(cfg, msgs)
        text = extract_toml(reply)
        try:
            return text, P.loads(text)
        except P.ProfileError as e:
            err = str(e)
            msgs += [{"role": "assistant", "content": reply},
                     {"role": "user", "content": f"That profile is invalid: {err}\nFix it and reply with the full TOML again."}]
    raise LLMError(f"model could not produce a valid profile: {err}")
