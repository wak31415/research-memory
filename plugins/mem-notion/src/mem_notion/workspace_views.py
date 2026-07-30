"""Linked database views: headers, capped columns, and named containers."""
from __future__ import annotations

from collections.abc import Mapping, Sequence

from .workspace import ManagedResource

# A container left untitled makes Notion fall back to the source data source
# name, so Home showed "mem · experiment" repeatedly and the sidebar showed
# nameless tables. Every container is therefore named and iconified.
TABLE_DEFAULTS: dict[str, object] = {
    "wrap_cells": True,
    "frozen_column_index": 1,
    "show_vertical_lines": False,
}
TITLE_WIDTH = 420
COLUMN_WIDTH = 140
RELATIVE_DATES = frozenset({"Created", "Updated"})
VIEW_VERSION = 3


def _title(value: str) -> list[dict]:
    return [{"type": "text", "text": {"content": value}}]


def page_resources(parent_page_id: str) -> list[ManagedResource]:
    """The single low-prominence page hosting the canonical category tables."""
    return [
        ManagedResource(
            key="page.data",
            kind="page",
            version=2,
            create_payload={
                "parent": {"type": "page_id", "page_id": parent_page_id},
                "icon": {"type": "emoji", "emoji": "🗄"},
                "properties": {"title": {"title": _title("Raw tables")}},
            },
            update_payload={
                "icon": {"type": "emoji", "emoji": "🗄"},
                "properties": {"title": {"title": _title("Raw tables")}},
            },
        )
    ]


def view_properties(names: Sequence[str], *, table: bool) -> list[dict]:
    """At most a handful of columns, sized so the title has room to breathe."""
    properties = []
    for name in names:
        item: dict[str, object] = {"property_id": name, "visible": True, "wrap": True}
        if table:
            item["width"] = TITLE_WIDTH if name == "Title" else COLUMN_WIDTH
        if name in RELATIVE_DATES:
            item.update({"date_format": "relative", "time_format": "hidden"})
        properties.append(item)
    return properties


def _configuration(
    kind: str, properties: Sequence[str], group_by: Mapping[str, object] | None
) -> dict[str, object]:
    if kind == "gallery":
        return {
            "type": "gallery",
            "properties": view_properties(properties, table=False),
            "cover": {"type": "page_content"},
            "cover_size": "small",
            "cover_aspect": "cover",
            "card_layout": "compact",
        }
    config: dict[str, object] = {
        "type": "table",
        "properties": view_properties(properties, table=True),
        **TABLE_DEFAULTS,
    }
    if group_by:
        config["group_by"] = dict(group_by)
    return config


def status_group_by(property_id: str) -> dict[str, object]:
    """Group headers plus column headers — strictly more legible than a board."""
    return {
        "type": "select",
        "property_id": property_id,
        "sort": {"type": "manual"},
        "hide_empty_groups": True,
    }


def linked_view(
    *,
    key: str,
    name: str,
    source_id: str,
    properties: Sequence[str],
    parent_page_id: str | None = None,
    container_key: str | None = None,
    container_title: str = "",
    icon: str = "",
    filter_: Mapping[str, object] | None = None,
    sorts: Sequence[Mapping[str, object]] | None = None,
    kind: str = "table",
    group_by: Mapping[str, object] | None = None,
    quick_filters: Mapping[str, object] | None = None,
) -> ManagedResource:
    """A view. With ``container_key`` it becomes an extra tab on that container.

    Notion has no API for hiding an inline database's title, so the container
    title is the block's only label — a heading above it would duplicate it.
    ``description`` is deliberately not set here: Notion stores it on the shared
    data source, so a per-block caption would overwrite every sibling's. The
    per-category description is set once, on the canonical table.
    """
    common: dict[str, object] = {
        "name": name,
        "configuration": _configuration(kind, properties, group_by),
    }
    if filter_:
        common["filter"] = dict(filter_)
    if sorts:
        common["sorts"] = [dict(sort) for sort in sorts]
    if quick_filters:
        common["quick_filters"] = dict(quick_filters)
    create: dict[str, object] = {**common, "type": kind, "data_source_id": source_id}
    container = None
    if container_key is None:
        create["create_database"] = {
            "parent": {"type": "page_id", "page_id": parent_page_id}
        }
        container = {
            "title": _title(container_title or name),
            **({"icon": {"type": "emoji", "emoji": icon}} if icon else {}),
        }
    return ManagedResource(
        key=key,
        kind="view",
        version=VIEW_VERSION,
        create_payload=create,
        update_payload=common,
        container=container,
        container_key=container_key,
    )


def descending(property_name: str) -> list[dict[str, object]]:
    return [{"property": property_name, "direction": "descending"}]


def status_is(value: str) -> dict[str, object]:
    return {"property": "Status", "select": {"equals": value}}


def project_scoped(project_page_id: str, extra: Mapping[str, object] | None = None) -> dict:
    conditions: list[Mapping[str, object]] = [
        {"property": "Projects", "relation": {"contains": project_page_id}}
    ]
    if extra:
        conditions.append(extra)
    return {"and": conditions}
