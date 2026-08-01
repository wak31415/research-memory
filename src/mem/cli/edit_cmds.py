"""edit/link/forget: revision-guarded server routes, errors verbatim; category add is LOCAL-ONLY."""
import re
import tomllib
from pathlib import Path

import typer

from mem.cli.client import CliError, api_client, cli_guard, request
from mem.cli.verbs import _call, _q, _rev
from mem.config import load_config

_SLUG = re.compile(r"^[a-z0-9][a-z0-9-]*$")  # name/folder/status tokens: safe to splice into TOML

@cli_guard
def edit(ctx: typer.Context, id: str = typer.Argument(...),
         replace: tuple[str, str] = typer.Option((None, None), "--replace"),
         if_revision: str = typer.Option(None, "--if-revision"),
         idempotency_key: str = typer.Option(None, "--idempotency-key")) -> None:
    old, new = replace
    headers = _q(**{"If-Match": f'"{if_revision}"' if if_revision else None,
                    "Idempotency-Key": idempotency_key})
    _call(ctx, "PATCH", f"/entities/{id}", lambda d: f"{d['id']} rev {_rev(d['revision'])}",
          json_body={"old_string": old, "new_string": new}, headers=headers)

def _source_revision(client, ref: str) -> str:
    """Current revision of the link source, read straight from the server."""
    return request(client, "GET", f"/entities/{ref}").json()["revision"]

@cli_guard
def link(ctx: typer.Context, a: str = typer.Argument(...), b: str = typer.Argument(...),
         type: str = typer.Option("relates-to", "--type"),
         remove: bool = typer.Option(False, "--remove"),
         if_revision: str = typer.Option(None, "--if-revision"),
         idempotency_key: str = typer.Option(None, "--idempotency-key")) -> None:
    """Link is the one bulk write agents fan out, and a link append is commutative on
    the source's link list, so without --if-revision the CLI fetches the source
    revision itself and retries once when it loses a race. --if-revision stays the
    explicit override: a stale one still fails instead of retrying."""
    from mem.cli.main import out
    client = api_client(ctx.obj.settings)
    body = {"source": a, "target": b, "type": type, "remove": remove}
    def post(revision: str):
        headers = _q(**{"If-Match": f'"{revision}"', "Idempotency-Key": idempotency_key})
        return request(client, "POST", "/relations", json_body=body, headers=headers)
    try:
        resp = post(if_revision or _source_revision(client, a))
    except CliError as exc:
        if if_revision is not None or exc.status != 412:
            raise
        resp = post(_source_revision(client, a))  # lost race: re-read, retry once
    out(ctx, resp.json(), lambda d: f"{d['id']} rev {_rev(d['revision'])}")

@cli_guard
def forget(ctx: typer.Context, id: str = typer.Argument(...),
          if_revision: str = typer.Option(None, "--if-revision"),
          idempotency_key: str = typer.Option(None, "--idempotency-key")) -> None:
    headers = _q(**{"If-Match": f'"{if_revision}"' if if_revision else None,
                    "Idempotency-Key": idempotency_key})
    _call(ctx, "DELETE", f"/entities/{id}", lambda d: f"{d['id']} deleted={d['deleted']}",
          headers=headers)

@cli_guard
def category_list(ctx: typer.Context) -> None:
    _call(ctx, "GET", "/categories", lambda cs: "\n".join(
        f"{c['name']:<12} {c['folder']:<14} dated={c['dated']} external={c['external']} "
        f"status={','.join(c['status'] or [])}" for c in cs))

@cli_guard
def category_add(ctx: typer.Context, name: str = typer.Argument(...),
                 status: str = typer.Option(None, "--status"),
                 dated: bool = typer.Option(False, "--dated"),
                 external: bool = typer.Option(False, "--external"),
                 folder: str = typer.Option(None, "--folder"),
                 vault: Path = typer.Option(Path("."), "--vault")) -> None:
    from mem.cli.main import out
    config_path = vault / ".mem" / "config.toml"
    if not config_path.exists():
        raise CliError(1, f"error: no vault at {vault}; run 'mem init' first")
    if not name or not _SLUG.match(name):  # unconditional: never fall through on a falsy/bad name
        raise CliError(1, f"error: invalid category token '{name}' (slug chars only)")
    tokens = [folder, *(status.split(",") if status else [])]  # optional: "t and" filter is fine here
    if (bad := next((t for t in tokens if t and not _SLUG.match(t)), None)):
        raise CliError(1, f"error: invalid category token '{bad}' (slug chars only)")
    existing = config_path.read_text()
    if name in tomllib.loads(existing).get("categories", {}):
        raise CliError(1, f"error: Category '{name}' is already declared")
    traits = {"folder": folder and f'"{folder}"', "dated": dated and "true", "external": external and "true",
             "status": status and "[" + ", ".join(f'"{s}"' for s in status.split(",")) + "]"}
    body = "".join(f"{k} = {v}\n" for k, v in traits.items() if v)
    addition = f"\n[categories.{name}]\n{body}"
    try:
        tomllib.loads(existing + addition)  # validate in memory BEFORE any write lands
    except tomllib.TOMLDecodeError as exc:
        raise CliError(1, f"error: assembled category TOML is invalid: {exc}") from exc
    with config_path.open("a", encoding="utf-8") as f:
        f.write(addition)
    load_config(vault)  # belt-and-braces: unreachable once the guards above hold
    out(ctx, {"name": name, "added": True, "hint": "restart the server to pick it up"},
       lambda d: f"added category '{d['name']}'; {d['hint']}")
