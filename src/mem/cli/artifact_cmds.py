"""Commands that explicitly choose linked artifacts or canonical inline images."""
import base64
import mimetypes
from pathlib import Path

import typer

from mem.cli.client import cli_guard
from mem.cli.verbs import _call, _rev


def _headers(revision: str) -> dict[str, str]:
    return {"If-Match": f'"{revision}"'}


@cli_guard
def link(ctx: typer.Context, entity: str = typer.Argument(...),
         id: str = typer.Option(..., "--id"), role: str = typer.Option(..., "--role"),
         path: str = typer.Option(None, "--path"), uri: str = typer.Option(None, "--uri"),
         kind: str = typer.Option("file", "--kind"),
         media_type: str = typer.Option("application/octet-stream", "--media-type"),
         revision: str = typer.Option(None, "--artifact-revision"),
         if_revision: str = typer.Option(..., "--if-revision")) -> None:
    payload = {"id": id, "role": role, "path": path, "uri": uri, "kind": kind,
               "media_type": media_type, "revision": revision}
    _call(ctx, "POST", f"/entities/{entity}/artifacts",
          lambda d: f"{d['id']} rev {_rev(d['revision'])}",
          json_body={k: v for k, v in payload.items() if v is not None},
          headers=_headers(if_revision))


@cli_guard
def include_image(ctx: typer.Context, entity: str = typer.Argument(...),
                  file: Path = typer.Option(..., "--file"),
                  alt: str = typer.Option("", "--alt"),
                  if_revision: str = typer.Option(..., "--if-revision")) -> None:
    payload = {
        "name": file.name, "alt": alt,
        "media_type": mimetypes.guess_type(file.name)[0] or "application/octet-stream",
        "content_base64": base64.b64encode(file.read_bytes()).decode(),
    }
    _call(ctx, "POST", f"/entities/{entity}/images",
          lambda d: f"{d['id']} rev {_rev(d['revision'])}",
          json_body=payload, headers=_headers(if_revision))
