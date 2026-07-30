import pytest
from mem.errors import MemError

from mem_notion.workspace import plan_reconciliation
from mem_notion.workspace_blocks import (
    block_resource,
    callout_block,
    caption_block,
    divider_block,
    heading_block,
)


def test_frame_blocks_carry_their_icons_colors_and_emphasis():
    assert callout_block("Agents write here.", icon="🧠", color="blue_background") == {
        "type": "callout",
        "callout": {
            "rich_text": [{"type": "text", "text": {"content": "Agents write here."}}],
            "icon": {"type": "emoji", "emoji": "🧠"},
            "color": "blue_background",
        },
    }
    assert heading_block("⚡ Needs your decision")["heading_2"]["rich_text"] == [
        {"type": "text", "text": {"content": "⚡ Needs your decision"}}
    ]
    # Gray italic, so a caption reads as a subtitle for the view below it.
    assert caption_block("Clear these first.")["paragraph"]["rich_text"][0][
        "annotations"
    ] == {"italic": True, "color": "gray"}
    assert divider_block() == {"type": "divider", "divider": {}}


def test_block_resource_records_its_parent_page_for_creation():
    resource = block_resource("home.intro", "page-1", divider_block())

    assert (resource.key, resource.kind, resource.parent_id) == (
        "home.intro",
        "block",
        "page-1",
    )
    assert resource.create_payload == resource.update_payload == divider_block()


def _tracked(kind: str, version: int) -> dict:
    resources = {"home.intro": {"id": "b1", "kind": kind, "version": version}}
    return {"workspace": {"version": 1, "resources": resources}}


def test_blocks_reconcile_by_tracked_id_like_every_other_kind():
    resource = block_resource("home.intro", "page-1", divider_block(), version=2)

    assert [a.operation for a in plan_reconciliation({}, [resource])] == ["create"]
    assert plan_reconciliation(_tracked("block", 2), [resource]) == []
    assert [a.operation for a in plan_reconciliation(_tracked("block", 1), [resource])] == [
        "update"
    ]
    with pytest.raises(MemError, match="changed kind"):
        plan_reconciliation(_tracked("view", 2), [resource])
