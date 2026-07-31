"""Portable/backend schema reconciliation commands."""
import json
import re
import tomllib
from pathlib import Path

import typer

from mem.cli.client import api_client, cli_guard, request
from mem.cli.client import CliError

_SLUG = re.compile(r"^[a-z0-9][a-z0-9-]*$")


def _emit(ctx: typer.Context, data: dict) -> None:
    typer.echo(json.dumps(data, indent=None if ctx.obj.json else 2, sort_keys=True))


@cli_guard
def diff(ctx: typer.Context) -> None:
    _emit(ctx, request(api_client(ctx.obj.settings), "GET", "/admin/schema/diff").json())


@cli_guard
def apply(ctx: typer.Context) -> None:
    _emit(ctx, request(api_client(ctx.obj.settings), "POST", "/admin/schema/apply").json())


@cli_guard
def import_(ctx: typer.Context) -> None:
    _emit(ctx, request(api_client(ctx.obj.settings), "POST", "/admin/schema/import").json())


@cli_guard
def repair(ctx: typer.Context, confirm: bool = typer.Option(False, "--confirm")) -> None:
    _emit(ctx, request(api_client(ctx.obj.settings), "POST", "/admin/schema/repair",
                       json_body={"confirmed": confirm}).json())


def relation_add(
    type: str = typer.Argument(...), source: str = typer.Option(..., "--from"),
    target: str = typer.Option(..., "--to"), vault: Path = typer.Option(Path("."), "--vault"),
) -> None:
    if not all(_SLUG.fullmatch(value) for value in (type, source, target)):
        raise CliError(1, "error: relation type and categories must be slug tokens")
    path = vault / ".mem" / "config.toml"
    if not path.exists():
        raise CliError(1, f"error: no vault at {vault}; run 'mem init' first")
    current = path.read_text()
    item = {"type": type, "source": source, "target": target}
    if item in tomllib.loads(current).get("relations", {}).get("declared", []):
        raise CliError(1, "error: relation shape is already declared")
    addition = (f'\n[[relations.declared]]\ntype = "{type}"\n'
                f'source = "{source}"\ntarget = "{target}"\n')
    tomllib.loads(current + addition)
    with path.open("a", encoding="utf-8") as stream:
        stream.write(addition)
    typer.echo(f"declared {type}: {source} -> {target}; restart the server to apply")
