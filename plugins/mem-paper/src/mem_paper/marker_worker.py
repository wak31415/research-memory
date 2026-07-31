"""Marker 2.0 worker executable. This module is only imported in its subprocess."""
import argparse
import json
from pathlib import Path
from typing import Any

from mem_paper.blocks import markdown_blocks
from mem_paper.models import MARKER_MODES, MarkerBlock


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
    return config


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
    output.write_text(json.dumps({"markdown": markdown, "blocks": blocks}), encoding="utf-8")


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
