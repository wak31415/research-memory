"""Mapping between stable project keys and Notion page IDs."""
from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from typing import Any

from .property_codecs import property_text


def project_page_maps(
    pages: Iterable[Mapping[str, Any]],
) -> tuple[dict[str, str], dict[str, str]]:
    """Build key→page and page→key maps, rejecting ambiguous project keys."""
    by_key: dict[str, str] = {}
    by_page: dict[str, str] = {}
    for page in pages:
        page_id = str(page["id"])
        key = property_text(page.get("properties", {}).get("Project Key", {}))
        if not key:
            continue
        if key in by_key and by_key[key] != page_id:
            raise ValueError(f"duplicate Notion project key: {key}")
        by_key[key] = page_id
        by_page[page_id] = key
    return by_key, by_page


def relation_value(keys: Sequence[str], pages_by_key: Mapping[str, str]) -> dict[str, Any]:
    """Resolve known project keys without discarding unresolved canonical keys."""
    return {"relation": [{"id": pages_by_key[key]} for key in keys if key in pages_by_key]}


def keys_from_relation(
    prop: Mapping[str, Any], keys_by_page: Mapping[str, str]
) -> list[str]:
    return [
        keys_by_page[item["id"]]
        for item in prop.get("relation", [])
        if item.get("id") in keys_by_page
    ]
