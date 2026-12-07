# nym

Sort any list into buckets, one item at a time, in the terminal. Yes / no / maybe by default;
the buckets, the card and the commands you can run on an item are all configurable per list.

```
┌ Queue · 2969 ┐┌ tool0041 ────────────[not installed]─┐┌ Yes · 12 ────┐
│ ▶ tool0041   ││ Tool number 41                        ││ tool0001     │
│   tool0042   ││ Homepage: https://…  (click / o)      │├ Maybe · 7 ───┤
│   …          ││ Notes (e to edit) …                   ││ …            │
│              ││ y Yes  m Maybe  n No  space Later  i Install │├ No · 3 ──┤
└──────────────┘└───────────────────────────────────────┘└──────────────┘
```

## Install

```bash
uv tool install .        # or: pipx install .
```

Pure Python (>=3.11), so it runs anywhere Textual does, including ARM64 Linux under WSL.

## Use

```bash
nym import apps scoop /mnt/c/Users/<you>/scoop/buckets/main /mnt/c/Users/<you>/scoop/buckets/extras -p scoop
nym import links bookmarks bookmarks.html -p keep-trash
nym import books lines books.txt          # "title :: details" per line, or just titles
nym apps                                   # sort (also: nym run apps)
nym                                        # list your lists
nym export apps -o apps.json
```

Re-importing is safe: new items join the queue; decisions, notes, tags and status are kept.
State is saved on every keypress in `~/.local/share/nym/<list>.db` (SQLite; `$NYM_DATA_DIR` to move it).

### Keys

| | |
|---|---|
| bucket keys (`y` `m` `n` by default) | move the item |
| `ctrl+n` / `ctrl+p` | cursor down / up in the focused list (`alt+n` / `alt+p` too, where the terminal sends Alt) |
| `space` / `l` | later: send to the back of the queue |
| `u` | undo (moves, skips, and the round change they caused) |
| `e` / `t` | edit notes / tags |
| `f` / `s` | filter (status, tags, text) / sort |
| `o` | open the item's link (also clickable) |
| `r` | re-queue an item from a bucket (focus a bucket with `tab`) |
| `R` / `H` | refresh status / history |
| profile action keys | e.g. `i` install, shown only when the item's status allows it |

**Rounds.** When the queue empties, the recycle bucket (Maybe by default) becomes the queue and
the round counter goes up. This repeats until nothing is left in it. History (`H`) shows every
move grouped by round.

## Profiles

A profile is a TOML file saying what a list type looks like: buckets, card fields, how status is
derived, and which commands are offered. See `src/nym/profiles/` for `scoop`, `keep-trash` and `read`.
Put your own in `~/.config/nym/profiles/` and use them with `-p name`, or switch a list with
`nym profile <list> --set <name>`.

Commands are argv lists with `{key}`, `{title}`, `{status}`, `{details.a.b}` placeholders. They never
go through a shell, and values containing shell metacharacters are refused, because profiles often
wrap commands in `powershell -Command "..."` and imported item names are untrusted.

## Sources

`lines`, `csv`, `json` (dict / list / nested), `bookmarks` (browser export), `scoop`, `clip`.
Add your own: drop a module in `~/.config/nym/sources/` defining `SOURCES = {"name": fn}` where
`fn(args) -> Iterable[nym.store.Item]`. De-duplication and cleaning are shared.

## Drafting a profile with an LLM (optional)

```bash
nym draft apps "Windows apps from Scoop; I install the ones I pick"
```

Shows the drafted profile and asks before applying it. The model only writes TOML, which is
validated like a hand-written one; its commands run only when you press their key.
Configure in `~/.config/nym/config.toml`:

```toml
[llm]
provider = "ollama"            # or "openrouter" (OPENROUTER_API_KEY) or "gemini" (GEMINI_API_KEY)
model = "llama3.2"
# base_url = "http://<windows-host>:11434/v1"   # Ollama on the Windows side, from WSL
```

## Development

```bash
uv sync && uv run pytest
```
