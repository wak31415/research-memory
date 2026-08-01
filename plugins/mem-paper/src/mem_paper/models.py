"""Public action models and internal conversion records."""
from typing import Literal, get_args

from pydantic import BaseModel, Field

# Marker 2.0's layout/OCR modes. "balanced" is Marker's LOCAL VLM path (VLM
# layout model + full-page OCR); "fast" uses lightweight CPU detectors. Marker
# picks by device when unset, so None means "let Marker decide".
MarkerMode = Literal["fast", "balanced"]
MARKER_MODES: tuple[str, ...] = get_args(MarkerMode)


class PaperIngestInput(BaseModel):
    source: str
    title: str | None = None
    doi: str | None = None
    arxiv_id: str | None = None
    project: str | None = None
    tags: list[str] = Field(default_factory=list)
    authors: list[str] | None = None
    collection: str | None = None
    force: bool = False
    marker_mode: MarkerMode | None = None
    ocr: bool | None = None
    vlm: bool | None = None  # shorthand: True -> "balanced", False -> "fast"


class PaperIngestOutput(BaseModel):
    paper_id: str
    title: str
    doi: str | None = None
    arxiv_id: str | None = None
    pdf_artifact_id: str = "source-pdf"
    collection: str | None = None
    digest_status: Literal["disabled", "action_required", "queued", "complete", "failed"] = (
        "disabled"
    )
    digest_job_id: int | None = None
    next_action: str | None = None
    # Content this conversion could not extract (e.g. dropped table bodies), so a
    # digest author learns about it without diffing the PDF against the Markdown.
    warnings: list[str] = Field(default_factory=list)


class ResolvedPaper(BaseModel):
    pdf: bytes
    title: str | None = None
    doi: str | None = None
    arxiv_id: str | None = None
    source_url: str | None = None
    authors: list[str] = Field(default_factory=list)


class DigestSaveInput(BaseModel):
    paper_id: str
    digest: str


class DigestSaveOutput(BaseModel):
    paper_id: str
    digest_status: Literal["complete"] = "complete"


class DigestGenerateInput(BaseModel):
    paper_id: str


class DigestGenerateOutput(BaseModel):
    paper_id: str
    digest_status: Literal["complete", "failed"]
    next_action: str | None = None


class MarkerBlock(BaseModel):
    block_type: str = "Text"
    text: str = ""
    page: int | None = None
    bbox: list[float] | None = None
    section_path: list[str] = Field(default_factory=list)


class ConversionResult(BaseModel):
    markdown: str
    blocks: list[MarkerBlock] = Field(default_factory=list)
    figures: dict[str, bytes] = Field(default_factory=dict)
    warnings: list[str] = Field(default_factory=list)
