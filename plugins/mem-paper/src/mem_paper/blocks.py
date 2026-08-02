"""Deterministic Marker-tree to mem.blocks.v1 conversion."""
import hashlib
import json
import re

from mem_paper.models import MarkerBlock


def stable_block_id(block: MarkerBlock, ordinal: int) -> str:
    locator = json.dumps(
        [block.page, block.bbox, block.section_path, block.block_type, block.text],
        ensure_ascii=False,
        separators=(",", ":"),
    )
    digest = hashlib.sha256(locator.encode()).hexdigest()[:16]
    return f"b{ordinal:05d}-{digest}"


def blocks_jsonl(blocks: list[MarkerBlock]) -> str:
    lines = []
    for ordinal, block in enumerate(blocks):
        record = {
            "id": stable_block_id(block, ordinal),
            "text": block.text,
            "section_path": block.section_path,
            "page": block.page,
        }
        if block.bbox is not None:
            record["bbox"] = block.bbox
        lines.append(json.dumps(record, ensure_ascii=False, separators=(",", ":")))
    return "\n".join(lines) + ("\n" if lines else "")


def markdown_blocks(markdown: str) -> list[MarkerBlock]:
    """Deterministic fallback when Marker does not expose its internal tree."""
    sections: list[str] = []
    blocks: list[MarkerBlock] = []
    for chunk in re.split(r"\n\s*\n", markdown):
        text = chunk.strip()
        if not text:
            continue
        heading = re.match(r"^(#{1,6})\s+(.+)$", text)
        if heading:
            level = len(heading.group(1))
            sections = [*sections[: level - 1], heading.group(2).strip()]
        blocks.append(
            MarkerBlock(
                block_type="Heading" if heading else "Text",
                text=text, section_path=list(sections),
            )
        )
    return blocks
