import json

from mem_paper.blocks import blocks_jsonl, markdown_blocks, stable_block_id
from mem_paper.models import MarkerBlock


def test_blocks_are_stable_and_keep_locators():
    block = MarkerBlock(
        text="Energy is conserved.", page=3, bbox=[1, 2, 9, 10],
        section_path=["Results", "Energy"],
    )
    assert stable_block_id(block, 4) == stable_block_id(block, 4)
    record = json.loads(blocks_jsonl([block]))
    assert record["id"].startswith("b00000-")
    assert record["page"] == 3
    assert record["bbox"] == [1.0, 2.0, 9.0, 10.0]
    assert record["section_path"] == ["Results", "Energy"]


def test_markdown_fallback_tracks_heading_sections():
    blocks = markdown_blocks("# Intro\n\nFirst paragraph.\n\n## Method\n\nDetails.")
    assert [block.section_path for block in blocks] == [
        ["Intro"], ["Intro"], ["Intro", "Method"], ["Intro", "Method"],
    ]
    assert blocks[-1].text == "Details."
