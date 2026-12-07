"""Command line: nym import | nym run | nym lists | nym profile | nym draft | nym export."""
from __future__ import annotations

import importlib.resources as res
import json
import sys
from pathlib import Path

import click

from . import llm, sources
from . import profile as P
from .store import Store, config_dir, existing_lists, list_path, slug


def find_profile(ref: str) -> str:
    """A profile by user-config name, bundled name, or file path -> TOML text."""
    cand = config_dir() / "profiles" / f"{ref}.toml"
    if cand.is_file():
        return cand.read_text()
    bundled = res.files("nym.profiles").joinpath(f"{ref}.toml")
    if bundled.is_file():
        return bundled.read_text()
    p = Path(ref).expanduser()
    if p.is_file():
        return p.read_text()
    raise click.ClickException(f"no profile '{ref}' (see: nym profiles)")


def open_store(name: str, must_exist: bool = True) -> Store:
    path = list_path(name)
    if must_exist and not path.exists():
        have = ", ".join(existing_lists()) or "none yet"
        raise click.ClickException(f"no list '{name}' (have: {have}). Create one with: nym import {name} <source> ...")
    try:
        return Store(path)
    except P.ProfileError as e:
        raise click.ClickException(str(e))


class Group(click.Group):
    """`nym mylist` is shorthand for `nym run mylist`."""
    def resolve_command(self, ctx, args):
        if args and args[0] not in self.commands and slug(args[0]) in existing_lists():
            return "run", self.commands["run"], args
        return super().resolve_command(ctx, args)


@click.group(cls=Group, invoke_without_command=True, context_settings={"help_option_names": ["-h", "--help"]})
@click.pass_context
def main(ctx):
    """Sort any list into buckets, one item at a time."""
    if ctx.invoked_subcommand is None:
        if not existing_lists():
            click.echo(ctx.get_help())
            click.echo("\nNo lists yet. Try:  nym import mylist lines items.txt")
        else:
            show_lists()


def show_lists() -> None:
    for n in existing_lists():
        s = Store(list_path(n))
        c = s.counts()
        click.echo(f"{n:24} round {s.round:<3} " + "  ".join(f"{k} {v}" for k, v in c.items()))
        s.close()


@main.command("lists")
def lists_cmd():
    """List your lists."""
    show_lists()


@main.command("run")
@click.argument("name")
def run_cmd(name):
    """Open a list for sorting."""
    from .app import NymApp
    store = open_store(name)
    try:
        NymApp(store, slug(name)).run()
    finally:
        store.close()


@main.command("import", context_settings={"ignore_unknown_options": True})
@click.argument("name")
@click.argument("source")
@click.argument("args", nargs=-1, type=click.UNPROCESSED)
@click.option("-p", "--profile", "profile_ref", help="Profile (name or file) to use; sets it for the list.")
def import_cmd(name, source, args, profile_ref):
    """Add items to a list (created if new).

    \b
    SOURCE is one of: lines, csv, json, bookmarks, scoop, clip (plus any in ~/.config/nym/sources).
    Examples:
      nym import apps scoop /mnt/c/Users/me/scoop/buckets/main /mnt/c/Users/me/scoop/buckets/extras -p scoop
      nym import links bookmarks bookmarks.html -p keep-trash
      nym import books lines books.txt
      pbpaste | nym import things lines -
    Re-importing is safe: new items join the queue, your decisions and notes are kept.
    """
    ptext = None
    if profile_ref:                       # validate everything before touching disk
        ptext = find_profile(profile_ref)
        try:
            P.loads(ptext)
        except P.ProfileError as e:
            raise click.ClickException(f"profile: {e}")
    try:
        items = sources.run(source, list(args))
    except (sources.SourceError, OSError) as e:
        raise click.ClickException(str(e))
    if not items:
        raise click.ClickException("the source produced no items")
    path = list_path(name)
    is_new = not path.exists()
    store = Store(path)
    try:
        if ptext:
            store.set_profile_text(ptext)
        added, updated = store.upsert(items)
    finally:
        store.close()
    click.echo(f"{'Created' if is_new else 'Updated'} '{slug(name)}': {added} new, {updated} refreshed.")
    click.echo(f"Sort with:  nym {slug(name)}")


@main.command("keys")
def keys_cmd():
    """Show which key events your terminal sends (to debug key bindings)."""
    from .keys import KeyProbe
    KeyProbe().run()


@main.command("profiles")
def profiles_cmd():
    """List available profiles."""
    names = {f.name[:-5] for f in res.files("nym.profiles").iterdir() if f.name.endswith(".toml")}
    mine = config_dir() / "profiles"
    mine_names = {p.stem for p in mine.glob("*.toml")} if mine.is_dir() else set()
    for n in sorted(names | mine_names):
        click.echo(f"{n:16} {'(yours)' if n in mine_names else '(bundled)'}")


@main.command("profile")
@click.argument("name")
@click.option("--set", "ref", help="Switch the list to this profile (name or file).")
def profile_cmd(name, ref):
    """Show a list's profile, or switch it with --set."""
    store = open_store(name)
    try:
        if ref:
            try:
                store.set_profile_text(find_profile(ref))
            except P.ProfileError as e:
                raise click.ClickException(str(e))
            click.echo(f"'{slug(name)}' now uses profile '{store.profile.name}'.")
        else:
            click.echo(store.profile_text)
    finally:
        store.close()


@main.command("export")
@click.argument("name")
@click.option("-o", "--output", type=click.Path(dir_okay=False), help="Write to a file instead of stdout.")
def export_cmd(name, output):
    """Dump a list (decisions, notes, tags, status) as JSON."""
    store = open_store(name)
    try:
        text = json.dumps(store.export(), indent=2, ensure_ascii=False)
    finally:
        store.close()
    if output:
        Path(output).write_text(text + "\n", encoding="utf-8")
        click.echo(f"Wrote {output}")
    else:
        click.echo(text)


@main.command("draft")
@click.argument("name")
@click.argument("description")
@click.option("--save-as", help="Also save the profile to ~/.config/nym/profiles/<name>.toml")
@click.option("-y", "--yes", is_flag=True, help="Apply without asking (still prints the draft).")
def draft_cmd(name, description, save_as, yes):
    """Have an LLM draft a profile for a list from a description, then review it.

    \b
      nym draft apps "Windows apps from Scoop; I want to install the ones I pick"
    The backend comes from ~/.config/nym/config.toml or NYM_LLM_* variables
    (ollama, openrouter or gemini).  Nothing the model proposes runs until
    you press an action's key in the app.
    """
    store = open_store(name)
    try:
        try:
            cfg = llm.load_config()
            samples = [{"key": k, "title": t, "details": d} for k, t, d in list(store.keys_and_titles())[:6]]
            click.echo(f"Asking {cfg.provider} ({cfg.model}) ...", err=True)
            text, prof = llm.draft_profile(cfg, description, samples)
        except llm.LLMError as e:
            raise click.ClickException(str(e))
        click.echo(text)
        click.echo("")
        if prof.actions:
            click.secho("Review the commands above: these will run on your machine when you press their keys.",
                        fg="yellow", err=True)
        if yes or click.confirm(f"Apply this profile to '{slug(name)}'?", default=False):
            store.set_profile_text(text)
            click.echo(f"Applied. Items in removed buckets went back to the queue.")
            if save_as:
                d = config_dir() / "profiles"
                d.mkdir(parents=True, exist_ok=True)
                (d / f"{slug(save_as)}.toml").write_text(text + "\n")
                click.echo(f"Saved profile '{slug(save_as)}'.")
        else:
            click.echo("Not applied.")
    finally:
        store.close()


if __name__ == "__main__":
    main()
