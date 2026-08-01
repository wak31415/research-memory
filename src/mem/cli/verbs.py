"""save/search/list/read verbs: HTTP calls through the CLI client, each guarded by
cli_guard. Body precedence -m > --file > piped stdin > omitted; an omitted body is
never sent so a replace keeps it. --project defaults from context on save and is the
filter default on search/list unless --all-projects or an explicit --project wins.
read also accepts the `<category>/<slug>` identifier list/search print, checking the
category against the entity it resolves to."""
import json
import sys
from pathlib import Path

import typer

from mem.cli.client import CliError, api_client, cli_guard, request
from mem.revision import REVISION_PREFIX_MIN

_OMIT: object = object()  # body not sent -> server keep-on-replace / empty-on-create

def _rev(revision: str) -> str:
    """Print exactly the shortest prefix the server accepts back, so it round-trips."""
    return revision[:REVISION_PREFIX_MIN]

def _call(ctx, method, path, human, **kw):
    from mem.cli.main import out
    out(ctx, request(api_client(ctx.obj.settings), method, path, **kw).json(), human)

def _q(**kw) -> dict:  # httpx encodes None params as "" instead of dropping them
    return {k: v for k, v in kw.items() if v is not None}

def _proj(ctx, project, all_projects):
    return None if all_projects else (project or ctx.obj.settings.project)

def _body(message, file):
    if message is not None:
        return message
    if file is not None:
        return file.read_text(encoding="utf-8")
    if not sys.stdin.isatty() and (piped := sys.stdin.read()):  # empty pipe == omitted
        return piped
    return _OMIT

def _link(spec):
    target, _, reltype = spec.partition(":")  # first ':' only; ids/slugs hold none
    return [target, reltype or "relates-to"]

def _split_ref(ref: str) -> tuple[str | None, str]:
    """Accept back the ``<category>/<slug>`` identifier ``list``/``search`` print.
    Ids and slugs never hold a '/', so a slash can only be a category qualifier."""
    category, sep, slug = ref.partition("/")
    return (category, slug) if sep and slug else (None, ref)

def _read_human(d):
    if "block" in d:
        b, loc = d["block"], d["locator"]
        ctx = "".join(f"\n  ~ {s['text']}" for s in d.get("context") or [])
        return f"{loc['entity_id']}/{loc['artifact_id']}#{b['block_id']}\n{b['text']}{ctx}"
    if "media_type" in d:
        return f"{d['path']} ({d['media_type']}) rev {_rev(d['revision'])}\n{d['text']}"
    links = "".join(f"\nlink: {e['type']} -> {e['target']}" for e in d.get("links") or [])
    return (f"{d['id']} {d['category']}/{d['slug']} rev {_rev(d['revision'])}\n"
            f"{d['title']}{links}\n\n{d['body']}")

@cli_guard
def save(ctx: typer.Context, category: str = typer.Option(None, "--category"),
         title: str = typer.Option(None, "--title"),
         project: list[str] = typer.Option([], "--project"),
         project_key: str = typer.Option(None, "--project-key"),
         tag: list[str] = typer.Option([], "--tag"), link: list[str] = typer.Option([], "--link"),
         message: str = typer.Option(None, "-m"), file: Path = typer.Option(None, "--file"),
         id: str = typer.Option(None, "--id"), append: bool = typer.Option(False, "--append"),
         if_revision: str = typer.Option(None, "--if-revision"),
         status: str = typer.Option(None, "--status"),
         outcome: str = typer.Option(None, "--outcome"),
         estimated_gpu_hours: float = typer.Option(None, "--estimated-gpu-hours"),
         estimated_impact: str = typer.Option(None, "--estimated-impact"),
         clear: list[str] = typer.Option([], "--clear"),
         fields: str = typer.Option(None, "--fields"),
         idempotency_key: str = typer.Option(None, "--idempotency-key")) -> None:
    projects = project or (
        [ctx.obj.settings.project] if id is None and ctx.obj.settings.project else []
    )
    payload = {
        "category": category, "title": title, "id": id, "append": append, "status": status,
        "projects": projects, "project_key": project_key, "tags": tag,
        "outcome": outcome, "estimated_gpu_hours": estimated_gpu_hours,
        "estimated_impact": estimated_impact, "links": [_link(x) for x in link],
    }
    payload = {
        k: v for k, v in payload.items()
        if v is not None and v != [] and v is not False
    }
    clear_names = {
        "projects": ("projects", []), "status": ("status", None),
        "outcome": ("outcome", None),
        "estimated-gpu-hours": ("estimated_gpu_hours", None),
        "estimated-impact": ("estimated_impact", None),
    }
    for name in clear:
        if name not in clear_names:
            raise CliError(1, f"invalid --clear field '{name}'")
        key, value = clear_names[name]
        if key in payload:
            raise CliError(1, f"cannot set and clear '{name}' together")
        payload[key] = value
    if (body := _body(message, file)) is not _OMIT:
        payload["body"] = body
    if fields is not None:  # --fields JSON -> namespaced frontmatter tables (server: set_fields)
        try:
            payload["fields"] = json.loads(fields)
        except json.JSONDecodeError as exc:
            raise CliError(1, f"invalid --fields JSON: {exc}") from exc
    headers = _q(**{"If-Match": f'"{if_revision}"' if if_revision else None,
                    "Idempotency-Key": idempotency_key})
    _call(ctx, "POST", "/entities", lambda d: f"{d['id']} {d['slug']} rev {_rev(d['revision'])}",
          json_body=payload, headers=headers)


@cli_guard
def project_add(ctx: typer.Context, key: str = typer.Argument(...),
                title: str = typer.Option(..., "--title"),
                message: str = typer.Option(None, "-m"),
                idempotency_key: str = typer.Option(None, "--idempotency-key")) -> None:
    payload = {
        "category": "project", "title": title, "project_key": key,
        "status": "active",
    }
    if message is not None:
        payload["body"] = message
    headers = _q(**{"Idempotency-Key": idempotency_key})
    _call(ctx, "POST", "/entities", lambda d: f"{d['id']} {d['slug']} rev {_rev(d['revision'])}",
          json_body=payload, headers=headers)

@cli_guard
def project_list(ctx: typer.Context, limit: int = typer.Option(200, "--limit")) -> None:
    from mem.cli.main import out
    # every project, never narrowed by the context project: a project entity is
    # not a member of itself, so the default project filter would hide them all
    rows = request(api_client(ctx.obj.settings), "GET", "/entities",
                   params=_q(category="project", all_projects=True, limit=limit)).json()
    out(ctx, [{"key": r["project_key"], "title": r["title"], "status": r["status"],
               "slug": r["slug"]} for r in rows], _projects_human)

def _projects_human(data: list[dict]) -> str:
    if not data:
        return "(no projects)"
    return "\n".join(f"{p['key'] or p['slug']} {p['status'] or '-'} {p['title']}" for p in data)

@cli_guard
def search(ctx: typer.Context, query: str = typer.Argument(...),
           category: str = typer.Option(None, "--category"),
           tag: list[str] = typer.Option([], "--tag"),
           project: str = typer.Option(None, "--project"),
           all_projects: bool = typer.Option(False, "--all-projects"),
           status: str = typer.Option(None, "--status"),
           linked_to: str = typer.Option(None, "--linked-to"), rel: str = typer.Option(None, "--rel"),
           since: str = typer.Option(None, "--since"), limit: int = typer.Option(None, "--limit")) -> None:
    params = _q(q=query, category=category.split(",") if category else None, tag=tag or None,
                project=_proj(ctx, project, all_projects), all_projects=all_projects or None,
                status=status, linked_to=linked_to, rel=rel, since=since, limit=limit)
    _call(ctx, "GET", "/search", lambda hs: "\n".join(
        f"{h['score']:.3f} {h['category']}/{h['slug']} {h['title']}  {h['snippet']}" for h in hs),
        params=params)

@cli_guard
def list_(ctx: typer.Context, category: str = typer.Argument(None),
          project: str = typer.Option(None, "--project"),
          all_projects: bool = typer.Option(False, "--all-projects"),
          tag: list[str] = typer.Option([], "--tag"), status: str = typer.Option(None, "--status"),
          since: str = typer.Option(None, "--since"),
          limit: int = typer.Option(50, "--limit",
                                    help="Maximum entities to return; default 50.")) -> None:
    params = _q(category=category, tag=tag or None, project=_proj(ctx, project, all_projects),
                all_projects=all_projects or None, status=status, since=since, limit=limit)
    _call(ctx, "GET", "/entities", lambda rs: _list_human(rs, limit), params=params)

def _list_human(rows: list[dict], limit: int) -> str:
    """A full page means rows were probably cut off -- say so instead of looking complete."""
    lines = [f"{e['updated']} {e['category']}/{e['slug']} {e['title']}" for e in rows]
    if len(rows) >= limit:
        lines.append(f"… ({limit} shown; raise --limit)")
    return "\n".join(lines)

@cli_guard
def read(ctx: typer.Context, id_or_slug: str = typer.Argument(...),
         with_links: bool = typer.Option(False, "--with-links"),
         direction: str = typer.Option("both", "--direction"), rel: str = typer.Option(None, "--rel"),
         depth: int = typer.Option(1, "--depth"),
         artifact: str = typer.Option(None, "--artifact"),
         block: str = typer.Option(None, "--block"), context: int = typer.Option(0, "--context")) -> None:
    from mem.cli.main import out
    if block and not artifact:
        raise typer.BadParameter("--block requires --artifact", param_hint="--block")
    qualifier, ref = _split_ref(id_or_slug)  # `<category>/<slug>` -> slug + a category to check
    if artifact and block:
        path, params = f"/entities/{ref}/artifacts/{artifact}/blocks/{block}", {"context": context}
    elif artifact:
        path, params = f"/entities/{ref}/artifacts/{artifact}", {}
    else:
        path = f"/entities/{ref}"
        params = _q(with_links=with_links or None, direction=direction, rel=rel, depth=depth)
    data = request(api_client(ctx.obj.settings), "GET", path, params=params).json()
    # only the entity read carries a category; artifact/block payloads have none to check
    if qualifier is not None and (found := data.get("category")) not in (None, qualifier):
        raise CliError(1, f"error: '{id_or_slug}' not found: '{ref}' is a {found}, "
                          f"not a {qualifier}")
    out(ctx, data, _read_human)
