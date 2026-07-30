"""Managed Notion property schemas, specialized by mem category."""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

EXPERIMENT_STATUSES = ("open", "thinking", "running", "need-input", "done")
PROJECT_STATUSES = ("active", "paused", "archived")
OUTCOMES = ("promising", "negative", "inconclusive")
IMPACTS = ("high", "medium", "low")

# Uncolored options all render identical gray, which is most of why the
# workspace reads as undifferentiated. Presets get meaningful colors;
# categories declared in user config keep Notion's defaults.
STATUS_COLORS: dict[str, dict[str, str]] = {
    "experiment": {
        "open": "gray", "thinking": "yellow", "running": "blue",
        "need-input": "red", "done": "green",
    },
    "project": {"active": "green", "paused": "yellow", "archived": "gray"},
    "problem": {"open": "red", "resolved": "green"},
    "bug": {"open": "red", "fixed": "green"},
    "hypothesis": {
        "untested": "gray", "testing": "blue",
        "supported": "green", "refuted": "red",
    },
}
OUTCOME_COLORS = {"promising": "green", "negative": "red", "inconclusive": "yellow"}
IMPACT_COLORS = {"high": "red", "medium": "yellow", "low": "gray"}

CATEGORY_ICONS = {
    "project": "🗂", "experiment": "🧪", "hypothesis": "💡", "problem": "🧱",
    "bug": "🐞", "paper": "📚", "dataset": "📦",
}
FALLBACK_ICON = "📄"


def category_icon(category: str) -> dict[str, Any]:
    """Emoji icon for a record page, so rows are distinguishable at a glance."""
    return {"type": "emoji", "emoji": CATEGORY_ICONS.get(category, FALLBACK_ICON)}

BASE_PROPERTIES: dict[str, dict[str, Any]] = {
    "Title": {"title": {}},
    "Authors": {"rich_text": {}},
    "Mem ID": {"rich_text": {}},
    "Project Keys": {"rich_text": {}},
    "Tags": {"multi_select": {"options": []}},
    "Status": {"select": {"options": []}},
    "Created": {"date": {}},
    "Updated": {"date": {}},
    "Writer": {"rich_text": {}},
    "Source": {"rich_text": {}},
    "Revision": {"rich_text": {}},
    "Artifact Files": {"files": {}},
    "Mem Manifest": {"rich_text": {}},
}

HIDDEN_PROPERTIES = frozenset(
    {"Mem ID", "Mem Manifest", "Project Keys", "Revision", "Writer"}
)


def _select(
    options: Sequence[str], colors: Mapping[str, str] | None = None
) -> dict[str, Any]:
    resolved = []
    for name in options:
        color = (colors or {}).get(name)
        resolved.append({"name": name, **({"color": color} if color else {})})
    return {"select": {"options": resolved}}


def _configured_statuses(
    category: str, categories: Mapping[str, Mapping[str, Any]] | None
) -> Sequence[str]:
    if category == "experiment":
        return EXPERIMENT_STATUSES
    if category == "project":
        return PROJECT_STATUSES
    configured = (categories or {}).get(category, {}).get("status", ())
    return configured if isinstance(configured, (list, tuple)) else ()


def desired_properties(
    category: str,
    *,
    categories: Mapping[str, Mapping[str, Any]] | None = None,
    project_source_id: str | None = None,
) -> dict[str, dict[str, Any]]:
    """Return the complete managed schema for one category.

    ``Status`` is deliberately an ordinary select, never Notion's native status
    property. The Projects relation is emitted only after the projects source is
    known; Project Keys remains the lossless representation during partial setup.
    """
    properties = {name: dict(shape) for name, shape in BASE_PROPERTIES.items()}
    properties["Status"] = _select(
        _configured_statuses(category, categories), STATUS_COLORS.get(category)
    )
    if category == "project":
        properties["Project Key"] = {"rich_text": {}}
        properties.pop("Project Keys")
    else:
        if project_source_id:
            properties["Projects"] = {
                "relation": {
                    "data_source_id": project_source_id,
                    "dual_property": {},
                }
            }
    if category == "experiment":
        properties.update(
            {
                "Outcome": _select(OUTCOMES, OUTCOME_COLORS),
                "Est. GPU hours": {"number": {"format": "number"}},
                "Est. impact": _select(IMPACTS, IMPACT_COLORS),
            }
        )
    return properties


def property_type(shape: Mapping[str, Any]) -> str:
    """Return a property schema's Notion type."""
    return next(iter(shape))


def missing_or_incompatible(
    actual: Mapping[str, Mapping[str, Any]], desired: Mapping[str, Mapping[str, Any]]
) -> tuple[list[str], list[str]]:
    missing = sorted(set(desired) - set(actual))
    incompatible = sorted(
        name
        for name in set(actual) & set(desired)
        if (
            actual[name].get("type")
            or (property_type(actual[name]) if actual[name] else property_type(desired[name]))
        )
        != property_type(desired[name])
    )
    return missing, incompatible


def select_option_additions(
    actual: Mapping[str, Any], desired: Mapping[str, Any]
) -> list[dict[str, str]]:
    """Return desired select options absent from an otherwise compatible property."""
    if property_type(desired) != "select" or actual.get("type", "select") != "select":
        return []
    existing = {
        option.get("name")
        for option in actual.get("select", {}).get("options", [])
        if option.get("name")
    }
    return [
        {k: v for k, v in option.items() if k in {"name", "color"}}
        for option in desired["select"].get("options", [])
        if option["name"] not in existing
    ]


def select_option_updates(
    actual: Mapping[str, Any], desired: Mapping[str, Any]
) -> list[dict[str, str]] | None:
    """Return the complete option list to PATCH, or None when already in sync.

    Notion replaces the option set wholesale, so existing options are echoed
    back by ID — recoloring them in place — and missing ones are appended.
    Options the user added that mem does not know about are preserved as-is.
    """
    if property_type(desired) != "select" or actual.get("type", "select") != "select":
        return None
    existing = actual.get("select", {}).get("options", [])
    wanted = {
        option["name"]: option.get("color")
        for option in desired["select"].get("options", [])
    }
    options, changed = [], False
    for option in existing:
        name = option.get("name")
        entry = {"name": name}
        if option.get("id"):
            entry["id"] = option["id"]
        color = wanted.get(name)
        if color and option.get("color") != color:
            entry["color"] = color
            changed = True
        options.append(entry)
    present = {option.get("name") for option in existing}
    for name, color in wanted.items():
        if name in present:
            continue
        options.append({"name": name, **({"color": color} if color else {})})
        changed = True
    return options if changed else None
