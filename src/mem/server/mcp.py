"""MCP transport (spec §9): the seven core verbs as FastMCP tools over the SAME
MemService the HTTP routes use. Each returns the full new revision; a MemError
surfaces as a ToolError with str(exc) verbatim (canonical EditMatchError text reaches
the caller). Optional save/replace fields default to None = omitted -> not forwarded,
preserving _UNSET keep-on-replace. Tools run on the loop (run_in_thread=False)."""
import functools

from fastmcp import FastMCP
from fastmcp.exceptions import ToolError

from mem.errors import MemError
from mem.search import SearchFilters
from mem.service import MemService


def build_mcp(service: MemService) -> FastMCP:
    """A FastMCP server exposing save/search/list/read/edit/link/forget."""
    mcp = FastMCP("mem")

    def tool(fn=None, **kw):  # run on the loop; MemError -> ToolError with the message verbatim
        def register(f):
            @functools.wraps(f)
            def wrapper(*a, **k):
                try:
                    return f(*a, **k)
                except MemError as exc:
                    raise ToolError(str(exc)) from exc
            return mcp.tool(wrapper, run_in_thread=False, **kw)
        return register(fn) if fn else register
    @tool
    def save(category: str | None = None, title: str | None = None, body: str | None = None,
             project: str | None = None, projects: list[str] | None = None,
             project_key: str | None = None, tags: list[str] | None = None,
             links: list[tuple[str, str]] | None = None, status: str | None = None,
             outcome: str | None = None, estimated_gpu_hours: float | None = None,
             estimated_impact: str | None = None, clear_fields: list[str] | None = None,
             id: str | None = None, if_revision: str | None = None, append: bool = False,
             fields: dict | None = None, idempotency_key: str | None = None) -> dict:
        """Create an entity, or update one by id (replace with if_revision, or append=True);
        omitted fields keep their value on replace; links [[target, reltype], ...] are create-only;
        fields {namespace: table} writes namespaced frontmatter tables (a null table deletes it)."""
        opt = {
            "title": title, "body": body, "project": project, "projects": projects,
            "project_key": project_key, "tags": tags, "status": status, "outcome": outcome,
            "estimated_gpu_hours": estimated_gpu_hours,
            "estimated_impact": estimated_impact, "links": links, "set_fields": fields,
        }
        clearable = {
            "projects", "status", "outcome", "estimated_gpu_hours", "estimated_impact",
        }
        for field in clear_fields or []:
            if field not in clearable:
                raise MemError(f"field '{field}' cannot be cleared")
            opt[field] = [] if field == "projects" else None
        kwargs = {k: v for k, v in opt.items() if v is not None}
        for field in (clear_fields or []):
            if field != "projects":
                kwargs[field] = None
        return service.save(category=category, id=id, if_revision=if_revision, append=append,
                            idempotency_key=idempotency_key, **kwargs).model_dump()
    @tool
    def search(query: str, categories: list[str] | None = None, tags: list[str] | None = None,
               project: str | None = None, all_projects: bool = False, status: str | None = None,
               linked_to: str | None = None, rel: str | None = None, since: str | None = None,
               limit: int = 20) -> list[dict]:
        """Hybrid keyword+vector search; ranked hits, each with an evidence locator."""
        f = SearchFilters(categories=categories or [], tags=tags or [], project=project,
                          all_projects=all_projects, status=status, linked_to=linked_to,
                          rel=rel, since=since)
        return [r.model_dump() for r in service.search(query, filters=f, limit=limit)]
    @tool(name="list")
    def list_(category: str | None = None, project: str | None = None, all_projects: bool = False,
              tags: list[str] | None = None, status: str | None = None, since: str | None = None,
              limit: int = 50) -> list[dict]:
        """Recent-first entities filtered like search (a bare call lists everything)."""
        return [r.model_dump() for r in service.list(
            category=category, project=project, all_projects=all_projects, tags=tags or [],
            status=status, since=since, limit=limit)]
    @tool
    def read(id_or_slug: str, with_links: bool = False, direction: str = "both",
             rel: str | None = None, depth: int = 1) -> dict:
        """Read an entity's full current revision (frontmatter + body), optionally with links."""
        return service.read(id_or_slug, with_links=with_links, direction=direction,
                            rel=rel, depth=depth).model_dump()
    @tool
    def edit(id_or_slug: str, old_string: str, new_string: str, if_revision: str,
             idempotency_key: str | None = None) -> dict:
        """str_replace a unique occurrence in the body (revision-guarded); full new revision."""
        return service.edit(id_or_slug, old_string, new_string, if_revision=if_revision,
                            idempotency_key=idempotency_key).model_dump()
    @tool
    def link(source: str, target: str, reltype: str = "relates-to", remove: bool = False,
             *, if_revision: str, idempotency_key: str | None = None) -> dict:
        """Add or remove a typed relation on source (revision-guarded); full new revision."""
        return service.link(source, target, reltype=reltype, remove=remove,
                            if_revision=if_revision, idempotency_key=idempotency_key).model_dump()
    @tool
    def forget(id_or_slug: str, if_revision: str, idempotency_key: str | None = None) -> dict:
        """Revision-guarded hard delete of an entity."""
        return service.forget(id_or_slug, if_revision=if_revision, idempotency_key=idempotency_key)
    @tool(name="action_list")
    def action_list() -> list[dict]:
        """List registered plugin actions with their input/output JSON Schemas."""
        return service.actions.all()
    @tool(name="action_describe")
    def action_describe(name: str) -> dict:
        """Describe one action: mode, cli_path, and input/output JSON Schemas."""
        return service.actions.describe(name)
    @tool(name="action_invoke")
    def action_invoke(name: str, input: dict | None = None,
                      idempotency_key: str | None = None) -> dict:
        """Invoke an action: inline output, or a {job_id} handle for job-mode actions."""
        return service.actions.invoke(name, input or {}, idempotency_key=idempotency_key)

    @tool(name="schema_diff")
    def schema_diff() -> dict:
        """Read-only structured diff between portable and backend schema."""
        return service.schema_diff()

    @tool(name="schema_apply")
    def schema_apply() -> dict:
        """Create missing managed backend structures without destructive changes."""
        return service.schema_apply()

    @tool(name="schema_import")
    def schema_import() -> dict:
        """Adopt representable backend structures into the portable schema."""
        return service.schema_import()

    @tool(name="schema_repair")
    def schema_repair(confirmed: bool = False) -> dict:
        """Repair incompatible managed schema; requires explicit confirmation."""
        return service.schema_repair(confirmed=confirmed)

    @tool(name="schema_category_add")
    def schema_category_add(name: str, folder: str | None = None,
                            dated: bool = False, external: bool = False,
                            status: list[str] | None = None) -> dict:
        """Declare a portable category."""
        return service.schema_category_add(
            name, folder=folder, dated=dated, external=external,
            status=status or ())

    @tool(name="schema_relation_add")
    def schema_relation_add(type: str, source: str, target: str) -> dict:
        """Declare an allowed typed category-pair relation."""
        return service.schema_relation_add(type, source=source, target=target)

    @tool(name="backend_migrate")
    def backend_migrate(to: str, copy: bool = False, verify: bool = False,
                        cutover: bool = False) -> dict:
        """Copy, verify, and cut over canonical storage."""
        return service.backend_migrate(
            to=to, copy=copy, verify=verify, cutover=cutover)

    @tool(name="backend_cleanup")
    def backend_cleanup(migration: str, source: bool = False,
                        confirm: str = "") -> dict:
        """Delete a verified migration source with exact workspace confirmation."""
        return service.backend_cleanup(
            migration=migration, source=source, confirm=confirm)

    return mcp
