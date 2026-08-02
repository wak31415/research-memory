"""`mem action list|describe|invoke`: discover and run plugin actions over the
HTTP API (GET /actions, POST /actions/{name}), guarded by cli_guard. describe
filters the list client-side; invoke reads its JSON payload from --input or stdin."""
import json as _json

import typer

from mem.cli.client import api_client, cli_guard, request


@cli_guard
def action_list(ctx: typer.Context) -> None:
    from mem.cli.main import out
    resp = request(api_client(ctx.obj.settings), "GET", "/actions")
    out(ctx, resp.json(), lambda d: "\n".join(
        f"{a['name']} ({a['mode']}) {a['description']}" for a in d) or "(no actions)")


@cli_guard
def action_describe(ctx: typer.Context, name: str = typer.Argument(...)) -> None:
    from mem.cli.main import out
    actions = request(api_client(ctx.obj.settings), "GET", "/actions").json()
    match = next((a for a in actions if a["name"] == name), None)
    if match is None:
        typer.echo(f"error: action '{name}' not found", err=True)
        raise typer.Exit(1)
    out(ctx, match, lambda d: _json.dumps(d["input_schema"], indent=2))


@cli_guard
def action_invoke(ctx: typer.Context, name: str = typer.Argument(...),
                  input_: str | None = typer.Option(None, "--input", help="JSON payload (else stdin)"),
                  idempotency_key: str | None = typer.Option(None, "--idempotency-key")) -> None:
    from mem.cli.main import out
    raw = input_ if input_ is not None else typer.get_text_stream("stdin").read()
    payload = _json.loads(raw) if raw and raw.strip() else {}
    headers = {"Idempotency-Key": idempotency_key} if idempotency_key else None
    resp = request(api_client(ctx.obj.settings), "POST", f"/actions/{name}",
                   json_body=payload, headers=headers)
    out(ctx, resp.json(), _json.dumps)
