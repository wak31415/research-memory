"""init/serve/status/sync/reindex commands. init/serve act directly on a
local vault path; status/sync/reindex are HTTP calls via the CLI client, guarded
by cli_guard. ``out`` is imported lazily so admin.py stays import-order-safe."""
from pathlib import Path

import typer
import uvicorn

from mem.cli.client import api_client, cli_guard, request
from mem.errors import MemError
from mem.server.app import create_app
from mem.server.auth import validate_bind
from mem.service import MemService
from mem.vault import Vault

_SYNC_FIELDS = ("added", "updated", "removed", "unmanaged", "errors")

def init(ctx: typer.Context, path: Path = typer.Argument(Path("."))) -> None:
    from mem.cli.main import out
    vault = Vault.init(path)
    out(ctx, {"vault_root": str(vault.root)}, lambda d: d["vault_root"])

def serve(host: str | None = typer.Option(None, "--host"),
         port: int | None = typer.Option(None, "--port"),
         vault: Path = typer.Option(Path("."), "--vault")) -> None:
    svc = MemService(vault)
    try:
        bind_host = host or svc.vault.config.server.host
        bind_port = port or svc.vault.config.server.port
        validate_bind(bind_host, svc.vault.config.server.token)
        uvicorn.run(create_app(svc, start_worker=True), host=bind_host, port=bind_port)
    except MemError as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(code=1) from exc
    finally:
        svc.close()

@cli_guard
def status(ctx: typer.Context) -> None:
    from mem.cli.main import out
    resp = request(api_client(ctx.obj.settings), "GET", "/status")
    out(ctx, resp.json(), lambda d: "\n".join(f"{k}: {v}" for k, v in d.items()))

@cli_guard
def sync(ctx: typer.Context, rebuild: bool = typer.Option(False, "--rebuild")) -> None:
    from mem.cli.main import out
    resp = request(api_client(ctx.obj.settings), "POST", "/admin/sync",
                   json_body={"rebuild": rebuild})
    out(ctx, resp.json(), _sync_human)

@cli_guard
def reindex(ctx: typer.Context, embeddings: bool = typer.Option(False, "--embeddings")) -> None:
    from mem.cli.main import out
    resp = request(api_client(ctx.obj.settings), "POST", "/admin/reindex",
                   json_body={"embeddings": embeddings})
    out(ctx, resp.json(), _sync_human)

def _sync_human(data: dict) -> str:
    s = data["sync"]
    return "\n".join(f"{k}: {len(s[k])}" for k in _SYNC_FIELDS)

@cli_guard
def events_list(ctx: typer.Context, limit: int = typer.Option(50, "--limit")) -> None:
    from mem.cli.main import out
    resp = request(api_client(ctx.obj.settings), "GET", "/admin/events", params={"limit": limit})
    out(ctx, resp.json(), _events_human)

def _events_human(data: list[dict]) -> str:
    if not data:
        return "(no events)"
    return "\n".join(f"{e['ts']} {e['name']} handler={e['handler']} outcome={e['outcome']}"
                     for e in data)

@cli_guard
def jobs_list(ctx: typer.Context, limit: int = typer.Option(50, "--limit")) -> None:
    from mem.cli.main import out
    resp = request(api_client(ctx.obj.settings), "GET", "/admin/jobs", params={"limit": limit})
    out(ctx, resp.json(), _jobs_human)

def _jobs_human(data: list[dict]) -> str:
    if not data:
        return "(no jobs)"
    lines = [f"{j['id']} {j['type']} {j['status']} attempts={j['attempts']}" for j in data]
    return "\n".join(
        f"{line}\n  error: {j['last_error']}" if j.get("last_error") else line
        for line, j in zip(lines, data, strict=True))

@cli_guard
def jobs_show(ctx: typer.Context, job_id: int = typer.Argument(...)) -> None:
    from mem.cli.main import out
    resp = request(api_client(ctx.obj.settings), "GET", f"/admin/jobs/{job_id}")
    out(ctx, resp.json(), lambda d: (
        f"{d['id']} {d['type']} {d['status']} attempts={d['attempts']}\n"
        f"result: {d['result']}"
    ))

@cli_guard
def jobs_retry(ctx: typer.Context, job_id: int = typer.Argument(...)) -> None:
    from mem.cli.main import out
    resp = request(api_client(ctx.obj.settings), "POST", f"/admin/jobs/{job_id}/retry")
    out(ctx, resp.json(), lambda d: f"job {d['id']}: {d['status']}")
