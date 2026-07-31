"""Portable/backend schema reconciliation commands."""
import json
import re
import tomllib
from pathlib import Path

import typer

from mem.categories import CategoryRegistry
from mem.cli.client import api_client, cli_guard, request
from mem.cli.client import CliError
from mem.config import load_config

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


def _vault_config(vault: Path):
    """The vault's config, read where ``relation add`` writes it (LOCAL-ONLY: no server)."""
    if not (vault / ".mem" / "config.toml").exists():
        raise CliError(1, f"error: no vault at {vault}; run 'mem init' first")
    return load_config(vault)


@cli_guard
def relation_list(ctx: typer.Context, vault: Path = typer.Option(Path("."), "--vault")) -> None:
    """The effective relation surface: the suggested vocabulary (usable between any two
    categories, so rendered per type -- not as its cross-product) plus declared extras."""
    from mem.cli.main import out
    config = _vault_config(vault)
    relations = config.relations
    categories = sorted(spec.name for spec in CategoryRegistry.from_config(config).all())
    covered = {(kind, source, target) for kind in relations.suggested
               for source in categories for target in categories}
    extra = [shape.model_dump() for shape in relations.shapes(categories)
             if (shape.type, shape.source, shape.target) not in covered]
    out(ctx, {"categories": categories, "vocabulary": list(relations.suggested),
              "declared": extra, "shapes": len(covered) + len(extra)},
        lambda d: "\n".join(_relation_lines(d)))


def _relation_lines(d: dict) -> list[str]:
    any_of = f"vocabulary (any of {', '.join(d['categories']) or 'no categories'})"
    lines = [f"{kind:<12} {any_of}" for kind in d["vocabulary"]]
    lines += [f"{s['type']:<12} declared ({s['source']} -> {s['target']})" for s in d["declared"]]
    tail = f", plus {len(d['declared'])} declared" if d["declared"] else ""
    return lines + [f"total shapes: {d['shapes']} ({len(d['vocabulary'])} vocabulary types "
                    f"across {len(d['categories'])} categories{tail})"]


@cli_guard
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
