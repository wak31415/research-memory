"""init/serve/status/sync/reindex commands. init/serve act directly on a
local vault path; status/sync/reindex are HTTP calls via the CLI client, guarded
by cli_guard. ``out`` is imported lazily so admin.py stays import-order-safe."""
from enum import Enum
from pathlib import Path

import typer
import uvicorn

from mem.cli.client import CliError, api_client, cli_guard, request
from mem.errors import MemError
from mem.server.app import create_app
from mem.server.auth import validate_bind
from mem.service import MemService
from mem.vault import Vault

_SYNC_FIELDS = ("added", "updated", "removed", "unmanaged", "errors")
_ERROR_WIDTH = 120  # `jobs list` error summaries are elided past this
_TYPE_HELP = ("Only jobs of this type; an action name matches the 'action.' jobs "
              "'mem action invoke' enqueues.")

class JobStatus(str, Enum):  # renders as --status [queued|running|failed|done]
    queued = "queued"
    running = "running"
    failed = "failed"
    done = "done"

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
def jobs_list(ctx: typer.Context,
              limit: int = typer.Option(
                  50, "--limit", help="Newest jobs to return; default 50."),
              status: JobStatus | None = typer.Option(
                  None, "--status", help="Only jobs in this state (filtered server-side)."),
              job_type: str | None = typer.Option(
                  None, "--type", help=_TYPE_HELP)) -> None:
    from mem.cli.main import out
    params: dict[str, object] = {"limit": limit}
    if status is not None:
        params["status"] = status.value
    if job_type is not None:
        params["type"] = job_type
    resp = request(api_client(ctx.obj.settings), "GET", "/admin/jobs", params=params)
    out(ctx, resp.json(), _jobs_human)

def _jobs_human(data: list[dict]) -> str:
    if not data:
        return "(no jobs)"
    return "\n".join(  # one line per job: scannable when hundreds are in flight
        f"{j['id']} {j['type']} {j['status']} attempts={j['attempts']}"
        + (f" error={summary}" if (summary := _error_summary(j.get('last_error'))) else "")
        for j in data)

def _error_summary(error: str | None) -> str:
    """One line for the list: the raise site (a stored traceback's last line), elided.
    ``mem jobs show`` carries the full trace."""
    lines = [ln.strip() for ln in (error or "").strip().splitlines() if ln.strip()]
    if not lines:
        return ""
    return lines[-1][:_ERROR_WIDTH - 1] + "…" if len(lines[-1]) > _ERROR_WIDTH else lines[-1]

@cli_guard
def jobs_show(ctx: typer.Context, job_id: int = typer.Argument(...)) -> None:
    from mem.cli.main import out
    resp = request(api_client(ctx.obj.settings), "GET", f"/admin/jobs/{job_id}")
    out(ctx, resp.json(), _job_human)

def _job_human(d: dict) -> str:
    lines = [f"{d['id']} {d['type']} {d['status']} attempts={d['attempts']}",
             f"result: {d['result']}"]
    if d.get("last_error"):  # the full traceback lives here, not in `jobs list`
        lines.append(f"error: {d['last_error'].rstrip()}")
    return "\n".join(lines)

@cli_guard
def jobs_retry(ctx: typer.Context, job_id: int | None = typer.Argument(None),
               failed: bool = typer.Option(False, "--failed",
                                           help="Requeue every failed job instead of one id."),
               job_type: str | None = typer.Option(
                   None, "--type", help=f"With --failed. {_TYPE_HELP}"),
               force: bool = typer.Option(False, "--force",
                                          help="Also requeue a job stuck in running "
                                               "(only when the worker holding it is dead).")
               ) -> None:
    from mem.cli.main import out
    client = api_client(ctx.obj.settings)
    if failed:
        if job_id is not None:
            raise CliError(1, "error: pass a job id or --failed, not both")
        if force:
            raise CliError(1, "error: --force applies to one running job id, not --failed")
        resp = request(client, "POST", "/admin/jobs/retry-failed", json_body={"type": job_type})
        out(ctx, resp.json(), _retry_failed_human)
        return
    if job_id is None:
        raise CliError(1, "error: pass a job id, or --failed to requeue all failed jobs")
    if job_type is not None:
        raise CliError(1, "error: --type only applies with --failed")
    resp = request(client, "POST", f"/admin/jobs/{job_id}/retry", params={"force": force})
    out(ctx, resp.json(), lambda d: f"job {d['id']}: {d['status']}")

def _retry_failed_human(data: dict) -> str:
    plural = "" if data["count"] == 1 else "s"
    ids = ": " + " ".join(str(i) for i in data["ids"]) if data["ids"] else ""
    return f"requeued {data['count']} failed job{plural}{ids}"
