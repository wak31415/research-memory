import importlib
from types import SimpleNamespace

import pytest
from mem.errors import MemError, RevisionMismatchError
from pydantic import ValidationError

from mem_paper.ingest import ingest
from mem_paper.models import ConversionResult, MarkerBlock, PaperIngestInput, ResolvedPaper

ingest_module = importlib.import_module("mem_paper.ingest")


class Store:
    def __init__(self):
        self.items = {}

    def put(self, ref, content, media_type):
        self.items[ref] = content
        return SimpleNamespace(ref=ref, revision="rev", media_type=media_type)


def test_ingest_stores_outputs_and_emits(monkeypatch):
    monkeypatch.setattr(ingest_module, "resolve_source", lambda *a: ResolvedPaper(
        pdf=b"%PDF", title="Resolved", doi="10/test",
    ))
    monkeypatch.setattr(ingest_module, "convert_pdf", lambda *a, **k: ConversionResult(
        markdown="# Paper\n\n![Plot](figures/plot.png)", blocks=[MarkerBlock(text="body", page=1)],
        figures={"plot.png": b"png"},
    ))
    saves = []
    def save(**kwargs):
        saves.append(kwargs)
        return SimpleNamespace(
            id="paper_1", revision=f"r{len(saves)}", path="papers/paper.md")
    attached, emitted, presented = [], [], []
    ctx = SimpleNamespace(
        entities=SimpleNamespace(
            list=lambda **k: [], save=save,
            read=lambda id: SimpleNamespace(
                id=id, revision=f"r{len(saves)}", frontmatter={}),
        ),
        presentation=SimpleNamespace(put=lambda id, **k: (
            presented.append((id, k)) or SimpleNamespace(markdown_url="notion://plot")
        )),
        artifacts=SimpleNamespace(attach=lambda id, **k: (
            attached.append(k["artifact"]) or SimpleNamespace(revision=f"r{len(attached) + 1}")
        )),
        artifact_store=Store(),
        events=SimpleNamespace(emit=lambda name, payload: emitted.append((name, payload))),
    )
    output = ingest(PaperIngestInput(source="ignored", collection="tests"), ctx)
    assert output.paper_id == "paper_1"
    assert output.digest_status == "disabled"
    assert {a.id for a in attached} >= {"source-pdf", "full-text", "blocks"}
    assert len(ctx.artifact_store.items) == 4
    assert presented[0][1]["content"] == b"png"
    assert "# Paper\n\n![Plot](notion://plot)" in saves[1]["body"]
    assert "<!-- mem:figures:start -->\n![plot.png](notion://plot)" in saves[1]["body"]
    assert any(a.role == "figure" and a.uri.startswith("artifact:") for a in attached)
    assert emitted[0][0] == "paper.ingested"


def test_ingest_reports_conversion_warnings_to_the_digest_author(monkeypatch):
    """A table Marker could not render is only knowable by diffing PDF vs text."""
    monkeypatch.setattr(ingest_module, "resolve_source", lambda *a: ResolvedPaper(
        pdf=b"%PDF", title="Resolved", doi="10/test",
    ))
    monkeypatch.setattr(ingest_module, "convert_pdf", lambda *a, **k: ConversionResult(
        markdown="# Paper", blocks=[MarkerBlock(text="body", page=1)],
        warnings=["Marker rendered no table body for Table 2."],
    ))
    emitted = []
    ctx = _ctx_for_ocr({}, saves=[])
    ctx.events = SimpleNamespace(emit=lambda name, payload: emitted.append(payload))
    output = ingest(PaperIngestInput(source="ignored"), ctx)
    assert output.warnings == ["Marker rendered no table body for Table 2."]
    assert emitted[0]["warnings"] == output.warnings


def test_ingest_rewrites_html_figure_reference(monkeypatch):
    assert ingest_module._rewrite_figure_refs(
        '<img alt="plot" src="_page_1_plot.png">',
        {"_page_1_plot.png": "https://notion.example/plot"},
    ) == '<img alt="plot" src="https://notion.example/plot">'


def test_invalid_api_digest_config_fails_before_source_or_marker(monkeypatch):
    monkeypatch.setattr(
        ingest_module, "resolve_source",
        lambda *args: (_ for _ in ()).throw(AssertionError("must validate first")),
    )
    ctx = SimpleNamespace(
        secrets=SimpleNamespace(get=lambda key, default=None: (
            {"mode": "api", "provider": "openai"} if key == "digest" else default
        ))
    )
    with pytest.raises(MemError, match="model"):
        ingest(PaperIngestInput(source="ignored"), ctx)


def _ctx_for_ocr(marker_config, saves):
    def save(**kwargs):
        saves.append(kwargs)
        return SimpleNamespace(id="paper_1", revision=f"r{len(saves)}", path="papers/paper.md")

    return SimpleNamespace(
        entities=SimpleNamespace(
            list=lambda **k: [], save=save,
            read=lambda id: SimpleNamespace(
                id=id, revision=f"r{len(saves)}", frontmatter={}),
        ),
        presentation=SimpleNamespace(
            put=lambda id, **k: SimpleNamespace(markdown_url="notion://plot")
        ),
        artifacts=SimpleNamespace(
            attach=lambda id, **k: SimpleNamespace(revision="r2")
        ),
        artifact_store=Store(),
        events=SimpleNamespace(emit=lambda name, payload: None),
        secrets=SimpleNamespace(
            get=lambda key, default=None: marker_config if key == "marker" else default
        ),
    )


@pytest.mark.parametrize(
    "marker_config, input_ocr, expected_ocr",
    [
        ({}, None, False),  # default: no config, no input -> OCR disabled
        ({"ocr": True}, None, True),  # config enables OCR
        ({"ocr": True}, False, False),  # explicit input overrides config off
        ({}, True, True),  # explicit input overrides default on
    ],
)
def test_ingest_resolves_ocr_precedence(monkeypatch, marker_config, input_ocr, expected_ocr):
    monkeypatch.setattr(ingest_module, "resolve_source", lambda *a: ResolvedPaper(
        pdf=b"%PDF", title="Resolved", doi="10/test",
    ))
    calls = []

    def convert_pdf(*args, **kwargs):
        calls.append(kwargs.get("ocr"))
        return ConversionResult(markdown="# Paper", blocks=[MarkerBlock(text="body", page=1)])

    monkeypatch.setattr(ingest_module, "convert_pdf", convert_pdf)
    ctx = _ctx_for_ocr(marker_config, saves=[])
    ingest(PaperIngestInput(source="ignored", ocr=input_ocr), ctx)
    assert calls == [expected_ocr]


@pytest.mark.parametrize(
    "marker_config, ingest_input, expected_mode",
    [
        ({}, {}, None),  # nothing set -> defer to Marker's device default
        ({"vlm": True}, {}, "balanced"),  # config vlm means the LOCAL VLM path
        ({"vlm": False}, {}, "fast"),
        ({"mode": "balanced"}, {}, "balanced"),
        ({"mode": "fast", "vlm": True}, {}, "fast"),  # explicit mode beats vlm shorthand
        ({"vlm": True}, {"vlm": False}, "fast"),  # per-ingest input overrides config
        ({"mode": "fast"}, {"marker_mode": "balanced"}, "balanced"),
        ({"mode": "balanced"}, {"vlm": False}, "fast"),
    ],
)
def test_ingest_resolves_marker_mode_precedence(
    monkeypatch, marker_config, ingest_input, expected_mode
):
    monkeypatch.setattr(ingest_module, "resolve_source", lambda *a: ResolvedPaper(pdf=b"%PDF"))
    calls = []

    def convert_pdf(*args, **kwargs):
        calls.append(kwargs.get("mode"))
        assert "vlm" not in kwargs  # never a cloud-LLM toggle
        return ConversionResult(markdown="# Paper")

    monkeypatch.setattr(ingest_module, "convert_pdf", convert_pdf)
    ctx = _ctx_for_ocr(marker_config, saves=[])
    ingest(PaperIngestInput(source="ignored", **ingest_input), ctx)
    assert calls == [expected_mode]


def test_ingest_rejects_stale_marker_mode_from_config(monkeypatch):
    monkeypatch.setattr(ingest_module, "resolve_source", lambda *a: ResolvedPaper(pdf=b"%PDF"))
    monkeypatch.setattr(ingest_module, "convert_pdf", lambda *a, **k: (_ for _ in ()).throw(
        AssertionError("must not convert")))
    ctx = _ctx_for_ocr({"mode": "accurate"}, saves=[])
    with pytest.raises(MemError, match="fast.*balanced"):
        ingest(PaperIngestInput(source="ignored"), ctx)


def test_paper_ingest_input_rejects_stale_accurate_mode():
    with pytest.raises(ValidationError):
        PaperIngestInput(source="ignored", marker_mode="accurate")
    assert PaperIngestInput(source="ignored").marker_mode is None
    assert PaperIngestInput(source="ignored", marker_mode="balanced").marker_mode == "balanced"


def _declared(*ids):
    return [{"id": id, "uri": f"artifact:papers/paper.md::{id}"} for id in ids]


def test_dedupe_recomputes_digest_state_against_current_config(monkeypatch):
    """A fully ingested duplicate never re-converts, but its digest state is still
    resolved against the config in force now -- and reported as next_action."""
    monkeypatch.setattr(ingest_module, "resolve_source", lambda *a: ResolvedPaper(
        pdf=b"%PDF", doi="10/test"))
    monkeypatch.setattr(ingest_module, "convert_pdf", lambda *a, **k: (_ for _ in ()).throw(
        AssertionError("must not convert")))
    existing = SimpleNamespace(
        id="paper_1", title="Existing", revision="r1",
        frontmatter={"paper": {"doi": "10/test", "digest_status": "disabled"},
                     "artifacts": _declared("source-pdf", "full-text", "blocks")})
    saves, emitted = [], []
    ctx = SimpleNamespace(
        entities=SimpleNamespace(
            list=lambda **k: [SimpleNamespace(id="paper_1")], read=lambda id: existing,
            save=lambda **k: saves.append(k)),
        events=SimpleNamespace(emit=lambda name, payload: emitted.append((name, payload))),
        secrets=SimpleNamespace(get=lambda key, default=None: (
            {"mode": "subscription"} if key == "digest" else default)),
    )
    output = ingest(PaperIngestInput(source="ignored"), ctx)
    assert output.digest_status == "action_required"
    assert output.next_action == "research-digest-paper paper_1"
    assert saves[0]["set_fields"]["paper"]["digest_status"] == "action_required"
    assert emitted[0][0] == "paper.ingested"


def test_reingest_keeps_a_digest_the_paper_already_carries(monkeypatch):
    """Resuming or forcing rebuilds the body from a fresh conversion, so the digest
    region has to be carried over rather than blanked."""
    monkeypatch.setattr(ingest_module, "resolve_source", lambda *a: ResolvedPaper(
        pdf=b"%PDF", doi="10/test"))
    monkeypatch.setattr(ingest_module, "convert_pdf", lambda *a, **k: ConversionResult(
        markdown="# Paper"))
    existing = SimpleNamespace(
        id="paper_1", title="Existing", revision="r1",
        body="<!-- mem:digest:start -->\nKept digest.\n<!-- mem:digest:end -->",
        frontmatter={"paper": {"doi": "10/test", "digest_status": "complete"}})
    saves = []
    ctx = _ctx_for_ocr({}, saves)
    ctx.entities.list = lambda **k: [SimpleNamespace(id="paper_1")]
    ctx.entities.read = lambda id: existing
    output = ingest(PaperIngestInput(source="ignored", force=True), ctx)
    assert "Kept digest." in saves[0]["body"]
    assert output.digest_status == "complete"


def test_dedupe_skips_marker_without_force(monkeypatch):
    monkeypatch.setattr(ingest_module, "resolve_source", lambda *a: ResolvedPaper(
        pdf=b"%PDF", title="Resolved", doi="10/test",
    ))
    monkeypatch.setattr(
        ingest_module, "convert_pdf",
        lambda *a, **k: (_ for _ in ()).throw(AssertionError("must not convert")),
    )
    existing = SimpleNamespace(
        id="paper_1", title="Existing", revision="r1",
        frontmatter={"paper": {"doi": "10/test", "digest_status": "disabled"},
                     "artifacts": _declared("source-pdf", "full-text", "blocks")},
    )
    emitted = []
    ctx = SimpleNamespace(
        entities=SimpleNamespace(
            list=lambda **k: [SimpleNamespace(id="paper_1")], read=lambda id: existing,
        ),
        events=SimpleNamespace(emit=lambda name, payload: emitted.append((name, payload))),
    )
    assert ingest(PaperIngestInput(source="ignored"), ctx).paper_id == "paper_1"
    assert emitted[0][0] == "paper.ingested"


def test_uploading_figures_invalidates_the_revision_held_for_the_figure_save(monkeypatch):
    """A provider-backed store can change a page's canonical content when an
    inline asset is uploaded -- the Notion backend restores stable upload refs
    on read, so ``presentation.put`` moves the revision without an entity write.
    Ingest must therefore re-read before the figure-carrying save instead of
    reusing the revision it captured before the uploads."""
    monkeypatch.setattr(ingest_module, "resolve_source", lambda *a: ResolvedPaper(
        pdf=b"%PDF", title="Resolved",
    ))
    monkeypatch.setattr(ingest_module, "convert_pdf", lambda *a, **k: ConversionResult(
        markdown="# Paper\n\n![Plot](plot.png)", blocks=[MarkerBlock(text="body", page=1)],
        figures={"plot.png": b"png"},
    ))
    state = {"revision": "r0"}

    def _bump(suffix):
        state["revision"] = state["revision"] + suffix
        return state["revision"]

    def _guard(expected):
        if expected is not None and expected != state["revision"]:
            raise RevisionMismatchError(expected, state["revision"])

    def save(**kwargs):
        _guard(kwargs.get("if_revision"))
        returned = _bump("s")
        if "notion://plot" in (kwargs.get("body") or ""):
            # Rendering the figures settles the stored page somewhere the write
            # itself could not predict, so the revision it handed back is stale.
            _bump("x")
        return SimpleNamespace(id="paper_1", revision=returned, path="papers/paper.md")

    def put_inline(id, **k):
        _bump("u")  # the upload alone changes what a later read canonicalizes
        return SimpleNamespace(markdown_url="notion://plot")

    def attach(id, **k):
        _guard(k.get("if_revision"))
        return SimpleNamespace(revision=_bump("a"))

    ctx = SimpleNamespace(
        entities=SimpleNamespace(
            list=lambda **k: [], save=save,
            read=lambda id: SimpleNamespace(
                id=id, revision=state["revision"], frontmatter={}),
        ),
        presentation=SimpleNamespace(put=put_inline),
        artifacts=SimpleNamespace(attach=attach),
        artifact_store=Store(),
        events=SimpleNamespace(emit=lambda name, payload: None),
    )

    output = ingest(PaperIngestInput(source="ignored"), ctx)
    assert output.paper_id == "paper_1"
