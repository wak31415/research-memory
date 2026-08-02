"""mem-zotero: files papers into Zotero on ``paper.ingested`` (mem spec §12).

Exposes the ``mem.plugins`` entry point ``plugin``. ``register`` wires a
write-path event handler AND a job type: on ``paper.ingested`` the handler
(label ``zotero.file``) only validates cheaply and enqueues a ``zotero.file``
job -- a synchronous write from an event handler would re-enter mem's single-
writer lock and be refused, so ALL Zotero HTTP, the ``zotero:`` key write-back,
the ``zotero.item.added`` emit, and the blobs log run in ``file_job`` (jobs may
write freely). Dedupe is by DOI/arXiv id; missing collections are created.

Tests inject an ``httpx.MockTransport`` via the module-level ``plugin_transport``
hook (mirroring mem's ``mem.cli.client.TRANSPORT_OVERRIDE``) so no real Zotero
HTTP happens under the harness.
"""
from pathlib import Path, PurePosixPath
import time

import httpx

from mem.errors import MemError, PermanentJobError

from mem_zotero.web import ZoteroWebClient
from mem_zotero.webdav import ZoteroWebDAV

plugin_transport: httpx.BaseTransport | None = None  # tests inject a MockTransport
webdav_transport: httpx.BaseTransport | None = None

# 408/429 are the client errors Zotero DOES want replayed; every other 4xx is a
# bad key, a wrong library, or a malformed request -- the same answer every time.
TRANSIENT_STATUSES = frozenset({408, 429})


def _secrets(ctx) -> tuple[str, str]:
    """Resolve (api_key, library_id) from ctx.secrets, raising a clear MemError when
    either is missing. Cheap (config + env only) -- safe to call on the write path."""
    api_key_env = ctx.secrets.get("api_key_env")
    library_id = ctx.secrets.get("library_id")
    api_key = ctx.secrets.env(api_key_env) if api_key_env else None
    if not api_key or not library_id:
        raise MemError(
            "zotero plugin misconfigured: set [plugin.zotero].api_key_env to the name "
            "of a populated env var and library_id to your Zotero library id")
    # Zotero user/group library ids are numeric; the username sits right next to the
    # API key on the settings page, and filing with it only fails as an opaque 400.
    if not str(library_id).isdigit():
        raise MemError(
            f"zotero plugin misconfigured: [plugin.zotero].library_id is "
            f"'{library_id}', which is not a Zotero library id -- those are numeric. "
            "Your numeric user id is shown at zotero.org/settings/keys as 'Your "
            "userID for use in API calls' (a group library id is the number in its "
            "group URL), not your Zotero username")
    return api_key, library_id


def _permanent(exc: httpx.HTTPStatusError) -> PermanentJobError | None:
    """Classify a Zotero HTTP error: a permanent client error becomes a
    PermanentJobError (the jobs layer fails it at once), anything else -- 5xx,
    408/429, and every network error, which never reaches here -- stays retryable."""
    status = exc.response.status_code
    if not 400 <= status < 500 or status in TRANSIENT_STATUSES:
        return None
    return PermanentJobError(
        f"Zotero rejected this request with HTTP {status} ({exc.request.method} "
        f"{exc.request.url}); retrying cannot change that. Check "
        "[plugin.zotero].api_key_env names a valid key with library read/write "
        "access, and that library_id is the numeric id from zotero.org/settings/keys")


def _client(api_key: str, library_id: str) -> ZoteroWebClient:
    # Only hand in a client when a test transport must be injected; otherwise let
    # ZoteroWebClient build its own, so DEFAULT_TIMEOUT applies instead of httpx's 5s.
    if plugin_transport is None:
        return ZoteroWebClient(api_key, library_id)
    return ZoteroWebClient(api_key, library_id,
                           client=httpx.Client(transport=plugin_transport))


def _pdf_attachment_settings(ctx) -> dict:
    backend = ctx.secrets.get("pdf_attachment_backend", "zotero")
    if backend == "zotero":
        return {"backend": backend}
    if backend != "webdav":
        raise MemError("zotero pdf_attachment_backend must be 'zotero' or 'webdav'")
    names = {
        key: ctx.secrets.get(key)
        for key in ("webdav_url_env", "webdav_username_env", "webdav_password_env")
    }
    values = {key: ctx.secrets.env(name) if name else None for key, name in names.items()}
    if not all(values.values()):
        raise MemError(
            "zotero WebDAV requires webdav_url_env, webdav_username_env, and "
            "webdav_password_env to name populated environment variables")
    return {
        "backend": backend,
        "url": values["webdav_url_env"],
        "username": values["webdav_username_env"],
        "password": values["webdav_password_env"],
        "auth": ctx.secrets.get("webdav_auth", "basic"),
    }


def _webdav(settings: dict) -> ZoteroWebDAV:
    # As in _client: a real run gets ZoteroWebDAV's own generous timeout, which a
    # multi-megabyte PDF PUT needs far more than an api.zotero.org call does.
    override = (
        {"client": httpx.Client(transport=webdav_transport)}
        if webdav_transport is not None else {}
    )
    return ZoteroWebDAV(
        settings["url"], settings["username"], settings["password"],
        auth=settings["auth"], **override,
    )


def handle(payload: dict, ctx) -> None:
    """Write-path event handler: validate cheaply, then hand the filing to a job.
    No network and no entity write happen here -- a synchronous write would re-enter
    the single-writer lock; the event bus logs any raise as this handler's outcome.

    A vault with no [plugin.zotero] table at all means Zotero filing was never
    opted into -- silently no-op rather than raising on every paper.ingested. A
    table that IS present but missing/broken keys is a configuration mistake and
    must keep raising loudly (see _secrets)."""
    if not ctx.secrets.configured:
        return
    if not payload.get("paper_id"):
        raise MemError("paper.ingested payload missing required 'paper_id'")
    _secrets(ctx)  # fail loud on the event before enqueuing an unfileable job
    _pdf_attachment_settings(ctx)
    ctx.jobs.enqueue("zotero.file", payload)


def _artifact_pdf(payload: dict, ctx) -> tuple[bytes, str] | None:
    artifact_id = payload.get("pdf_artifact_id")
    if not artifact_id:
        return None
    paper = ctx.entities.read(payload["paper_id"])
    declarations = paper.frontmatter.get("artifacts", [])
    declaration = next((item for item in declarations if item.get("id") == artifact_id), None)
    if declaration is None:
        raise MemError(f"paper does not declare artifact '{artifact_id}'")
    uri = declaration.get("uri", "")
    if not uri.startswith("artifact:"):
        raise MemError(f"artifact '{artifact_id}' is not stored in the configured ArtifactStore")
    ref = uri.removeprefix("artifact:")
    with ctx.artifacts.open(ref) as stream:
        content = stream.read()
    filename = payload.get("pdf_filename") or PurePosixPath(ref).name
    if not filename.lower().endswith(".pdf"):
        filename += ".pdf"
    return content, filename


def _resolve_item(payload: dict, ctx, client) -> str:
    """Resolve this paper's Zotero item, checkpointing the key onto the paper
    entity the moment it exists.

    ``create_item`` is not idempotent and a paper carrying neither a DOI nor an
    arXiv id has no dedupe key of its own, so a job that died after the create
    (jobs retry up to three times) would otherwise file a second item for the
    same paper on every attempt. The checkpoint IS that paper's dedupe key."""
    paper_id = payload["paper_id"]
    # Frontmatter is user-editable Markdown, so treat anything that is not the
    # mapping we write as "not filed yet" rather than crashing the job on it.
    filed = ctx.entities.read(paper_id).frontmatter.get("zotero")
    if isinstance(filed, dict) and filed.get("key"):
        return str(filed["key"])  # an earlier attempt already resolved it
    found = client.find_by_doi_or_arxiv(doi=payload.get("doi"),
                                        arxiv_id=payload.get("arxiv_id"))
    if found is not None:
        item_key = found["key"]  # dedupe hit -> reuse, never create
    else:
        metadata = {"itemType": "journalArticle", "title": payload.get("title")}
        if payload.get("doi"):  # only-present fields -> no "DOI": None in the payload
            metadata["DOI"] = payload["doi"]
        if payload.get("arxiv_id"):
            metadata["extra"] = f"arXiv: {payload['arxiv_id']}"
        item_key = client.create_item(metadata)
    current = ctx.entities.read(paper_id)  # re-read: the HTTP above is not instant
    ctx.entities.save(id=paper_id, if_revision=current.revision,
                      set_fields={"zotero": {"key": item_key}})
    return item_key


def file_job(payload: dict, ctx) -> None:
    """Run the filing, translating a permanent Zotero client error into the jobs
    layer's non-retryable failure so the misconfiguration surfaces on attempt 1."""
    try:
        _file(payload, ctx)
    except httpx.HTTPStatusError as exc:
        if (permanent := _permanent(exc)) is None:
            raise
        raise permanent from exc


def _file(payload: dict, ctx) -> None:
    """Off the write path (jobs may write freely): create-or-find the Zotero item
    and write its key back, attach the PDF, file it into a collection, emit
    ``zotero.item.added``, and append a cursor line to the blobs log."""
    paper_id = payload["paper_id"]
    api_key, library_id = _secrets(ctx)
    attachment_settings = _pdf_attachment_settings(ctx)
    with _client(api_key, library_id) as client:  # closes the httpx pool on the way out
        item_key = _resolve_item(payload, ctx, client)
        artifact_pdf = _artifact_pdf(payload, ctx)
        if artifact_pdf is not None:
            if attachment_settings["backend"] == "zotero":
                client.attach_pdf_bytes(item_key, *artifact_pdf)
            else:
                content, filename = artifact_pdf
                mtime = time.time_ns() // 1_000_000
                attachment_key = client.create_webdav_attachment(
                    item_key, content, filename, mtime=mtime)
                if attachment_key:
                    with _webdav(attachment_settings) as store:
                        store.upload(
                            attachment_key, content, filename, mtime=mtime)
        elif payload.get("pdf_path"):  # one-release compatibility path
            client.attach_pdf(item_key, Path(payload["pdf_path"]))
        collection = payload.get("collection") or ctx.secrets.get("default_collection", "mem")
        client.add_to_collection(item_key, client.ensure_collection(collection))

    ctx.events.emit("zotero.item.added", {"paper_id": paper_id, "key": item_key})
    with (ctx.blobs / "filed.log").open("a", encoding="utf-8") as log:  # tiny cursor/log line
        log.write(f"{paper_id}\t{item_key}\t{collection}\n")


class ZoteroPlugin:
    name = "zotero"

    def register(self, registry) -> None:
        registry.on_event("paper.ingested", handle, "zotero.file")
        registry.add_job_type("zotero.file", file_job)


plugin = ZoteroPlugin()

__all__ = ["file_job", "handle", "plugin"]
