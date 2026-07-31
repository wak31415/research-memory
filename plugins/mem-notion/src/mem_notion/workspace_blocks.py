"""Frame blocks — the headings, captions, and callouts that explain each view."""
from __future__ import annotations

from collections.abc import Mapping

from .workspace import ManagedResource


def _rich_text(value: str, annotations: Mapping[str, object] | None = None) -> list[dict]:
    item: dict = {"type": "text", "text": {"content": value}}
    if annotations:
        item["annotations"] = dict(annotations)
    return [item]


def callout_block(text: str, *, icon: str, color: str = "gray_background") -> dict:
    return {
        "type": "callout",
        "callout": {
            "rich_text": _rich_text(text),
            "icon": {"type": "emoji", "emoji": icon},
            "color": color,
        },
    }


def caption_block(text: str) -> dict:
    """A gray italic paragraph, so it reads as a subtitle for the view below it."""
    return {
        "type": "paragraph",
        "paragraph": {
            "rich_text": _rich_text(text, {"italic": True, "color": "gray"}),
            "color": "default",
        },
    }


def divider_block() -> dict:
    return {"type": "divider", "divider": {}}


def block_resource(
    key: str, parent_page_id: str, payload: Mapping[str, object], *, version: int = 1
) -> ManagedResource:
    return ManagedResource(
        key=key,
        kind="block",
        version=version,
        create_payload=payload,
        update_payload=payload,
        parent_id=parent_page_id,
    )
