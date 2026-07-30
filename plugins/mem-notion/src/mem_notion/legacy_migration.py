"""Pure planning helpers for the confirmed legacy ``Project`` migration."""
from __future__ import annotations

from dataclasses import dataclass
from collections.abc import Mapping, Sequence
from typing import Any

from .project_mapping import project_page_maps
from .property_codecs import property_text


@dataclass(frozen=True)
class ProjectBackfill:
    category: str
    page_id: str
    project_key: str


@dataclass(frozen=True)
class LegacyRename:
    category: str
    property_id: str
    new_name: str = "Legacy Project"


@dataclass(frozen=True)
class LegacyMigrationPlan:
    missing_project_keys: tuple[str, ...]
    backfills: tuple[ProjectBackfill, ...]
    renames: tuple[LegacyRename, ...]


def completed_pages(state: Mapping[str, Any]) -> frozenset[str]:
    values = state.get("completed_pages", [])
    if not isinstance(values, list) or not all(isinstance(value, str) for value in values):
        raise ValueError("invalid legacy project migration checkpoint")
    return frozenset(values)


def mark_completed(state: Mapping[str, Any], page_id: str) -> dict[str, Any]:
    result = dict(state)
    result["completed_pages"] = sorted(completed_pages(state) | {page_id})
    result["version"] = 1
    return result


def plan_legacy_project_migration(
    *,
    sources: Mapping[str, Mapping[str, Any]],
    pages: Sequence[Mapping[str, Any]],
    project_pages: Sequence[Mapping[str, Any]],
    state: Mapping[str, Any] | None = None,
) -> LegacyMigrationPlan:
    """Preflight all inputs and return an idempotent, legacy-retaining plan.

    The caller must create ``missing_project_keys`` first, apply each pending
    backfill, persist ``mark_completed``, and only then execute ``renames``.
    Planning performs no writes, so any validation failure is zero-write.
    """
    checkpoint = completed_pages(state or {})
    projects_by_key, _ = project_page_maps(project_pages)
    source_legacy: dict[str, str] = {}
    for category, source in sources.items():
        prop = source.get("properties", {}).get("Project")
        if not prop:
            continue
        if prop.get("type") not in {None, "rich_text"}:
            raise ValueError(f"{category}.Project must be rich_text before migration")
        property_id = prop.get("id")
        if not isinstance(property_id, str) or not property_id:
            raise ValueError(f"{category}.Project is missing its property id")
        source_legacy[category] = property_id

    all_backfills: list[ProjectBackfill] = []
    seen_pages: set[str] = set()
    for page in pages:
        page_id = str(page.get("id", ""))
        category = str(page.get("category", ""))
        if not page_id or page_id in seen_pages:
            raise ValueError("legacy migration pages require unique non-empty ids")
        seen_pages.add(page_id)
        if category not in source_legacy:
            continue
        key = property_text(page.get("properties", {}).get("Project", {}))
        if key:
            all_backfills.append(ProjectBackfill(category, page_id, key))

    required_keys = {item.project_key for item in all_backfills}
    missing = tuple(sorted(required_keys - set(projects_by_key)))
    pending = tuple(item for item in all_backfills if item.page_id not in checkpoint)
    complete = not missing and all(item.page_id in checkpoint for item in all_backfills)
    renames = (
        tuple(
            LegacyRename(category, property_id)
            for category, property_id in sorted(source_legacy.items())
        )
        if complete
        else ()
    )
    return LegacyMigrationPlan(missing, pending, renames)
