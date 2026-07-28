"""Public action models and internal conversion records."""
from typing import Literal

from pydantic import BaseModel, Field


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
    marker_mode: Literal["fast", "accurate"] = "fast"
    ocr: bool | None = None
    vlm: bool | None = None
    summary_agent: str | None = None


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
