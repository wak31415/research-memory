"""`mem plugin install|list|update|remove`: LOCAL-ONLY, like `category add` -- no HTTP round trip."""
from pathlib import Path

import typer

from mem.cli.client import cli_guard
from mem.plugins import install as core

_VAULT = typer.Option(Path("."), "--vault")

@cli_guard
def plugin_install(ctx: typer.Context, source: str = typer.Argument(...), vault: Path = _VAULT) -> None:
    from mem.cli.main import out
    out(ctx, core.install(vault, source), lambda d: f"installed {d['name']} {d['version']}; {d['hint']}")

@cli_guard
def plugin_update(ctx: typer.Context, name: str = typer.Argument(...), vault: Path = _VAULT) -> None:
    from mem.cli.main import out
    out(ctx, core.update(vault, name), lambda d: f"updated {d['name']} to {d['version']}; {d['hint']}")

@cli_guard
def plugin_remove(ctx: typer.Context, name: str = typer.Argument(...), vault: Path = _VAULT) -> None:
    from mem.cli.main import out
    out(ctx, core.remove(vault, name), lambda d: f"removed {d['name']}; {d['hint']}")

@cli_guard
def plugin_list(ctx: typer.Context, vault: Path = _VAULT) -> None:
    from mem.cli.main import out
    out(ctx, core.list_plugins(vault), lambda rs: "\n".join(
        f"{r['name']:<20} {r['version'] or '-':<10} loaded={r['loaded']} {r['source'] or ''}"
        for r in rs) or "(no plugins)")
