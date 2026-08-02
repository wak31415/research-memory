"""Marker 2.0 worker executable. This module is only imported in its subprocess."""
import argparse
import json
import re
from pathlib import Path
from typing import Any

from mem_paper.blocks import markdown_blocks
from mem_paper.models import MARKER_MODES, MarkerBlock

# Marker's `TableProcessor` rebuilds a digital table from the PDF text layer and
# throws the reconstruction away below `min_recon_score` (0.75 in balanced mode,
# 0.5 in fast), expecting `run_ocr_fallback` to re-OCR the table crop instead.
# `disable_ocr` returns early from that fallback, so a rejected table keeps NO
# body at all -- only its caption, a separate block, survives. `disable_ocr` also
# routes layout through Marker's fast detector (`LayoutBuilder.use_fast_layout`),
# so an OCR-less run is on the fast path regardless of the requested mode: adopt
# the fast path's floor and keep the reconstruction we have.
TABLE_RECON_FLOOR = 0.5

# A caption opens a line, optionally behind Marker's anchor spans or Markdown
# markers; the trailing "1:"/"1." is what separates it from a prose reference
# ("as shown in Table 3" / "in Table [3.](#page-8-0)").
_TABLE_CAPTION = re.compile(r"(?:\A|\n)(?:[\s*_#>]|<[^>\n]*>)*Table\s+(\d+[A-Za-z]?)\s*[.:]\s")


def marker_config(mode: str | None, ocr: bool | None) -> dict:
    """Build a Marker 2.0 config.

    `mode=None` omits the key so Marker resolves its own device-appropriate
    default ("balanced" on CUDA, "fast" on CPU/MPS). `use_llm` is deliberately
    never set: it would route Marker to its default cloud `GoogleGeminiService`.
    mem-paper only ever runs Marker's local models, and "balanced" *is* the
    local VLM layout/OCR path.

    Fast mode pins `pdftext_workers=1` to keep text extraction single-process
    inside the job worker. Marker's `--disable_multiprocessing` CLI flag is only
    sugar for exactly this (`marker/config/parser.py` maps it to
    `pdftext_workers = 1`); as a raw converter config key it is inert, since
    `PdfProvider` reads `pdftext_workers` and nothing reads the flag.
    """
    config: dict = {"output_format": "markdown"}
    if mode is not None:
        config["mode"] = mode
    if mode == "fast":
        config["pdftext_workers"] = 1
    if ocr is True:
        config["force_ocr"] = True
    elif ocr is False:
        config["disable_ocr"] = True
        config["min_recon_score"] = TABLE_RECON_FLOOR
    return config


def _table_body_offsets(markdown: str) -> list[int]:
    """Offset of each rendered table body: a Markdown pipe grid or HTML table."""
    offsets, inside, position = [], False, 0
    for line in markdown.splitlines(keepends=True):
        stripped = line.strip()
        is_row = stripped.startswith("|") or "<table" in stripped.lower()
        if is_row and not inside:
            offsets.append(position)
        inside, position = is_row, position + len(line)
    return offsets


def dropped_tables(markdown: str) -> list[str]:
    """Name the tables whose caption survived conversion but whose body did not.

    A body can render above or below its caption, so pair each body with the
    nearest caption that has not already claimed one; the captions still unpaired
    are the tables whose numbers this conversion lost.
    """
    captions = [(m.start(), f"Table {m.group(1)}") for m in _TABLE_CAPTION.finditer(markdown)]
    paired: set[int] = set()
    used: set[int] = set()
    for _, body, caption in sorted(
        (abs(offset - start), body, caption)
        for body, offset in enumerate(_table_body_offsets(markdown))
        for caption, (start, _label) in enumerate(captions)
    ):
        if body not in used and caption not in paired:
            used.add(body)
            paired.add(caption)
    return [label for caption, (_, label) in enumerate(captions) if caption not in paired]


def conversion_warnings(markdown: str) -> list[str]:
    """Per-paper warnings a digest author would otherwise only find by diffing."""
    dropped = dropped_tables(markdown)
    if not dropped:
        return []
    return [
        f"Marker rendered no table body for {', '.join(dropped)}: the caption is in "
        "the extracted text but the table's contents are not. Read those tables "
        "from the source PDF."
    ]


def _walk(node: Any, sections: tuple[str, ...] = ()):
    """Flatten Marker's rendered/document tree while retaining locators."""
    if isinstance(node, dict):
        block_type = str(node.get("block_type") or node.get("type") or "Text")
        text = str(node.get("text") or node.get("html") or "").strip()
        next_sections = sections
        if block_type.lower() in {"sectionheader", "heading", "title"} and text:
            level = int(node.get("heading_level") or 1)
            next_sections = (*sections[: max(0, level - 1)], text)
        if text:
            yield MarkerBlock(
                block_type=block_type, text=text, page=node.get("page_id", node.get("page")),
                bbox=node.get("bbox"), section_path=list(next_sections),
            )
        for child in node.get("children", []):
            yield from _walk(child, next_sections)
    elif isinstance(node, list):
        for child in node:
            yield from _walk(child, sections)


def run(source: Path, output: Path, *, mode: str | None, ocr: bool | None) -> None:
    try:
        from marker.converters.pdf import PdfConverter
        from marker.models import create_model_dict
        from marker.output import text_from_rendered
    except ImportError as exc:
        raise RuntimeError("install mem-paper[marker] to run conversion") from exc

    config = marker_config(mode, ocr)
    rendered = PdfConverter(artifact_dict=create_model_dict(), config=config)(str(source))
    markdown, _, images = text_from_rendered(rendered)
    figure_dir = output.parent / "figures"
    figure_dir.mkdir()
    for name, image in images.items():
        image.save(figure_dir / Path(name).name)
    tree = getattr(rendered, "children", None) or getattr(rendered, "model_dump", dict)()
    blocks = [block.model_dump() for block in _walk(tree)]
    if not blocks:
        blocks = [block.model_dump() for block in markdown_blocks(markdown)]
    output.write_text(
        json.dumps({"markdown": markdown, "blocks": blocks,
                    "warnings": conversion_warnings(markdown)}),
        encoding="utf-8",
    )


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser()
    parser.add_argument("source", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--mode", choices=MARKER_MODES, default=None)
    parser.add_argument("--ocr", choices=["true", "false"])
    return parser


def main() -> None:
    args = _parser().parse_args()
    run(args.source, args.output, mode=args.mode,
        ocr=None if args.ocr is None else args.ocr == "true")


if __name__ == "__main__":
    main()
