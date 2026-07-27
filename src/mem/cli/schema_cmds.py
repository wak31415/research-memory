"""Portable/backend schema reconciliation commands."""
import json

import typer

from mem.cli.client import api_client, cli_guard, request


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
