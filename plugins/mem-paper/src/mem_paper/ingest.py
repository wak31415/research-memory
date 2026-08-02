"""The paper.ingest job implementation."""
import hashlib
import mimetypes
import re
from pathlib import PurePosixPath
from typing import Any
from urllib.parse import unquote, urlsplit

import httpx
from mem.entity import ArtifactDecl
from mem.errors import MemError

from mem_paper.blocks import blocks_jsonl
from mem_paper.content import current_digest, paper_body
from mem_paper.digest import digest_config
from mem_paper.models import MARKER_MODES, PaperIngestInput, PaperIngestOutput
from mem_paper.sources import resolve_source
from mem_paper.worker import convert_pdf


CORE_ARTIFACT_IDS = frozenset({"source-pdf", "full-text", "blocks"})
# Written by the save that opens an ingest: an attempt can die anywhere after it,
# so the field must not look like a state the pipeline decided.
DIGEST_PENDING = "pending"


def _norm(value: str | None) -> str | None:
    return value.strip().lower() if value else None


def _paper_fields(entity) -> dict[str, Any]:
    value = entity.frontmatter.get("paper", {})
    return value if isinstance(value, dict) else {}


def _fully_ingested(entity) -> bool:
    """True when a previous attempt attached this paper's whole core artifact set.

    The core artifacts attach last, so their presence also means every figure
    landed. Anything less is a partial attempt whose unstored conversion output is
    gone, so the retry must redo the work instead of deduping against it.
    """
    declared = entity.frontmatter.get("artifacts", [])
    declared = declared if isinstance(declared, list) else []
    return CORE_ARTIFACT_IDS <= {a.get("id") for a in declared if isinstance(a, dict)}


def _finalize_digest(ctx, paper_id: str, digest: dict[str, Any], *,
                     has_digest: bool) -> tuple[str, int | None, str | None]:
    """Decide, persist, and report the digest state against the CURRENT config.

    Every path ends here -- fresh ingest, resumed attempt, duplicate -- so no paper
    keeps the pending marker or a status its config disagrees with. States that
    already own work stand: re-queueing would run the model twice.
    """
    current = ctx.entities.read(paper_id)
    status = _paper_fields(current).get("digest_status")
    job_id = next_action = None
    if has_digest:
        decided = "complete"
    elif status in {"complete", "failed"}:
        decided = status
    elif digest["mode"] == "subscription":
        decided = "action_required"
        next_action = f"research-digest-paper {paper_id}"  # skill name; agents add their own prefix
    elif digest["mode"] == "api":
        decided = "queued"
        if status != "queued":  # an already-queued paper owns a digest job
            job_id = ctx.jobs.enqueue("action.paper.digest.generate", {"paper_id": paper_id})
    else:
        decided = "disabled"
    if decided != status:
        ctx.entities.save(
            id=current.id, if_revision=current.revision,
            set_fields={"paper": {**_paper_fields(current), "digest_status": decided}},
            actor="paper",
        )
    return decided, job_id, next_action


def _find_existing(ctx, doi: str | None, arxiv_id: str | None,
                   pdf_hash: str) -> Any | None:
    """Deduplicate strictly in DOI, arXiv, then source-hash order."""
    entities = [ctx.entities.read(row.id) for row in ctx.entities.list(category="paper", limit=10000)]
    for key, wanted in (("doi", _norm(doi)), ("arxiv_id", _norm(arxiv_id)),
                        ("pdf_sha256", pdf_hash)):
        if not wanted:
            continue
        for entity in entities:
            if _norm(_paper_fields(entity).get(key)) == wanted:
                return entity
    return None


def _marker_mode(inp: PaperIngestInput, marker: dict[str, Any]) -> str | None:
    """Resolve Marker's layout mode; None defers to Marker's device default.

    First setting wins: per-ingest `marker_mode`, per-ingest `vlm`, configured
    `mode`, configured `vlm`. `vlm` is a shorthand for the LOCAL VLM path
    (`balanced`) versus the lightweight CPU path (`fast`) — never a cloud LLM.
    """
    def vlm_mode(flag):
        return None if flag is None else ("balanced" if flag else "fast")

    for value in (inp.marker_mode, vlm_mode(inp.vlm),
                  marker.get("mode"), vlm_mode(marker.get("vlm"))):
        if value is None:
            continue
        if value not in MARKER_MODES:
            raise MemError(
                f"unknown Marker mode {value!r}; use one of {', '.join(MARKER_MODES)}")
        return value
    return None


def _artifact_store(ctx):
    artifacts = getattr(ctx, "artifacts", None)
    store = artifacts if hasattr(artifacts, "put") else getattr(ctx, "artifact_store", None)
    if store is None:  # Compatibility with mem before the public plugin accessor.
        store = getattr(getattr(ctx, "_service", None), "artifact_store", None)
    if store is None:
        raise MemError("mem runtime does not expose its configured ArtifactStore")
    return store


def _put(store, ref: str, content: bytes, media_type: str) -> ArtifactDecl:
    info = store.put(ref, content, media_type)
    return ArtifactDecl(
        id=ref.rsplit("/", 1)[-1], role="derived", uri=f"artifact:{info.ref}",
        media_type=info.media_type, revision=info.revision,
    )


def _figure_name(url: str) -> str:
    return PurePosixPath(unquote(urlsplit(url.strip("<>")).path)).name


def _rewrite_figure_refs(markdown: str, urls: dict[str, str]) -> str:
    """Replace Marker-local image targets with canonical-backend presentation URLs."""
    def markdown_image(match: re.Match[str]) -> str:
        url = match.group("url")
        return (
            f"{match.group('prefix')}{urls.get(_figure_name(url), url)}"
            f"{match.group('suffix')}"
        )

    def html_image(match: re.Match[str]) -> str:
        url = match.group("url")
        return (
            f"{match.group('prefix')}{urls.get(_figure_name(url), url)}"
            f"{match.group('suffix')}"
        )

    markdown = re.sub(
        r"(?P<prefix>!\[[^\]]*\]\()(?P<url>[^)\s]+)(?P<suffix>\))",
        markdown_image,
        markdown,
    )
    return re.sub(
        r"(?P<prefix><img\b[^>]*?\bsrc=[\"'])(?P<url>[^\"']+)(?P<suffix>[\"'])",
        html_image,
        markdown,
        flags=re.IGNORECASE,
    )


def ingest(inp: PaperIngestInput, ctx, *, client: httpx.Client | None = None) -> PaperIngestOutput:
    digest = digest_config(ctx, validate_api=True)
    resolved = resolve_source(inp, client)
    pdf_hash = hashlib.sha256(resolved.pdf).hexdigest()
    existing = _find_existing(ctx, resolved.doi, resolved.arxiv_id, pdf_hash)
    title = inp.title or resolved.title or f"Paper {pdf_hash[:8]}"
    if existing is not None and not inp.force and _fully_ingested(existing):
        # Nothing was lost, so never re-convert: settle the digest state and report it.
        digest_status, digest_job_id, next_action = _finalize_digest(
            ctx, existing.id, digest, has_digest=False)
        output = PaperIngestOutput(
            paper_id=existing.id, title=existing.title,
            doi=resolved.doi, arxiv_id=resolved.arxiv_id, collection=inp.collection,
            digest_status=digest_status, digest_job_id=digest_job_id, next_action=next_action,
        )
        ctx.events.emit("paper.ingested", output.model_dump())
        return output

    secrets = getattr(ctx, "secrets", None)
    marker = secrets.get("marker", {}) if secrets is not None else {}
    marker = marker if isinstance(marker, dict) else {}
    configured_ocr = marker.get("ocr", False)
    converted = convert_pdf(
        resolved.pdf, mode=_marker_mode(inp, marker),
        ocr=configured_ocr if inp.ocr is None else inp.ocr,
    )
    # A fresh ingest has no digest -- the digest pipeline owns that -- but resuming or
    # forcing rebuilds the body from this conversion, so carry over what it already has.
    digest_text = current_digest(existing.body) if existing is not None else ""
    canonical_body = paper_body(converted.markdown, digest=digest_text)
    paper_fields = {
        # Keep what other actors added to the namespace (bibtex, citation_key, venue).
        **(_paper_fields(existing) if existing is not None else {}),
        "doi": resolved.doi, "arxiv_id": resolved.arxiv_id, "pdf_sha256": pdf_hash,
        "source_url": resolved.source_url, "digest_status": DIGEST_PENDING,
    }
    authors = inp.authors if inp.authors is not None else resolved.authors
    set_fields = {"paper": paper_fields, "authors": authors}
    if existing is None:
        saved = ctx.entities.save(
            category="paper", title=title, body=canonical_body, project=inp.project,
            tags=inp.tags, set_fields=set_fields, actor="paper",
        )
    else:
        saved = ctx.entities.save(
            id=existing.id, title=title, body=canonical_body, project=inp.project,
            tags=inp.tags, if_revision=existing.revision,
            set_fields=set_fields, actor="paper",
        )

    presentation_urls = {}
    for name, content in converted.figures.items():
        media_type = mimetypes.guess_type(name)[0] or "application/octet-stream"
        asset = ctx.presentation.put(
            saved.id, name=PurePosixPath(name).name, content=content, media_type=media_type)
        presentation_urls[PurePosixPath(name).name] = asset.markdown_url
    figure_blocks = "\n\n".join(
        f"![{name}]({url})" for name, url in presentation_urls.items()
    )
    rendered_body = paper_body(
        _rewrite_figure_refs(converted.markdown, presentation_urls),
        digest=digest_text, figures=figure_blocks,
    )
    if rendered_body != canonical_body:
        # Uploading the figures above can move the entity's revision on its own:
        # a provider-backed store rewrites inline references to the uploads it
        # now holds, so what a read canonicalizes changed without an entity
        # write. Re-read rather than reusing the pre-upload revision.
        current = ctx.entities.read(saved.id)
        saved = ctx.entities.save(
            id=saved.id, body=rendered_body, if_revision=current.revision, actor="paper")

    # The owner-qualified shape works for every store and lets remote providers
    # attach uploads to the canonical entity without maintaining a second lookup.
    store, prefix = _artifact_store(ctx), f"{saved.path}::"
    pdf = _put(store, f"{prefix}source-pdf", resolved.pdf, "application/pdf").model_copy(
        update={"id": "source-pdf", "role": "source"})
    blocks = _put(
        store, f"{prefix}mem.blocks.v1.jsonl", blocks_jsonl(converted.blocks).encode(),
        "application/x-ndjson").model_copy(update={"id": "blocks", "role": "blocks"})
    full_text = _put(
        store, f"{prefix}full-text.md", converted.markdown.encode(),
        "text/markdown").model_copy(
            update={"id": "full-text", "role": "full-text", "blocks": blocks.uri})
    artifacts = []
    for name, content in converted.figures.items():
        media_type = mimetypes.guess_type(name)[0] or "application/octet-stream"
        artifacts.append(
            _put(store, f"{prefix}figures/{name}", content, media_type).model_copy(
                update={"id": f"figure-{hashlib.sha256(name.encode()).hexdigest()[:12]}",
                        "role": "figure"}
            )
        )
    # The core set attaches LAST: _fully_ingested reads it as the sentinel for a
    # finished ingest, so it must not appear until the figures already have.
    artifacts += [blocks, full_text, pdf]
    # Rendering the figures can settle the stored page somewhere the write that
    # triggered it could not predict, so start the attach chain from what the
    # store reports now rather than from the revision that write handed back.
    revision = ctx.entities.read(saved.id).revision
    for artifact in artifacts:
        attached = ctx.artifacts.attach(saved.id, artifact=artifact, if_revision=revision,
                                        actor="paper")
        revision = attached.revision
    digest_status, digest_job_id, next_action = _finalize_digest(
        ctx, saved.id, digest, has_digest=bool(digest_text))
    output = PaperIngestOutput(
        paper_id=saved.id, title=title, doi=resolved.doi, arxiv_id=resolved.arxiv_id,
        collection=inp.collection, digest_status=digest_status,
        digest_job_id=digest_job_id, next_action=next_action,
        warnings=converted.warnings,
    )
    ctx.events.emit("paper.ingested", output.model_dump())
    return output
