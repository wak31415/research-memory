"""Ordered page layouts: what appears on Home, in what order, and why.

Notion offers no way to hide an inline database's title, so a heading above a
view would duplicate it. Each block's only label is therefore its container
title, and related views become tabs on one container rather than separate
stacked blocks. Explanation lives in two places instead of per-section captions:
one intro callout, and the per-category description Notion stores on the shared
data source.
"""
from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field

from .schema import CATEGORY_ICONS
from .workspace import ManagedResource
from .workspace_blocks import (
    block_resource,
    callout_block,
    caption_block,
    divider_block,
)
from .workspace_views import (
    descending,
    linked_view,
    project_scoped,
    status_group_by,
    status_is,
)

HOME_INTRO = (
    "Written by your agents as they work. Needs your decision and Blockers are "
    "your queue — clear those first; the rest is for browsing. Edit any page's "
    "text freely, properties stay in sync."
)
TABLES_INTRO = (
    "Every mem record lives in one of these tables. Browse and filter freely, "
    "but you normally work from Home."
)
TABLES_FOOTER = "Raw category tables — rarely needed:"

CATEGORY_TITLES = {
    "project": "Projects",
    "experiment": "Experiments",
    "hypothesis": "Hypotheses",
    "problem": "Problems",
    "bug": "Bugs",
    "paper": "Papers",
    "dataset": "Datasets",
}
CATEGORY_BLURBS = {
    "project": "One page per research project; the narrative lives here.",
    "experiment": "Runs, sweeps, and their outcomes.",
    "hypothesis": "Claims being tested, with support or refutation.",
    "problem": "Obstacles and how they were resolved.",
    "bug": "Defects in the code or pipeline.",
    "paper": "Ingested literature with digests.",
    "dataset": "Data sources and their provenance.",
}


@dataclass(frozen=True)
class View:
    """One tab. The first view of a block also names the block."""

    key: str
    name: str
    category: str
    properties: tuple[str, ...]
    filter: Mapping[str, object] | None = None
    sorts: Sequence[Mapping[str, object]] = field(default_factory=list)
    kind: str = "table"
    group_by_status: bool = False


@dataclass(frozen=True)
class Block:
    """One linked-database block: a title, an icon, and its view tabs."""

    key: str
    title: str
    icon: str
    views: tuple[View, ...]

    @property
    def category(self) -> str:
        return self.views[0].category


HOME_BLOCKS: tuple[Block, ...] = (
    Block(
        key="needs-input",
        title="Needs your decision",
        icon="⚡",
        views=(
            View(
                key="needs-input",
                name="Awaiting you",
                category="experiment",
                properties=("Title", "Projects", "Est. impact", "Updated"),
                filter=status_is("need-input"),
                sorts=descending("Updated"),
            ),
        ),
    ),
    Block(
        key="blockers",
        title="Blockers",
        icon="🧱",
        views=(
            View(
                key="open",
                name="Open problems",
                category="problem",
                properties=("Title", "Projects", "Updated"),
                filter=status_is("open"),
                sorts=descending("Updated"),
            ),
        ),
    ),
    Block(
        key="experiments",
        title="Experiments",
        icon="🧪",
        views=(
            View(
                key="running",
                name="Running now",
                category="experiment",
                properties=("Title", "Projects", "Updated"),
                filter=status_is("running"),
                sorts=descending("Updated"),
            ),
            View(
                key="landed",
                name="Recently landed",
                category="experiment",
                properties=("Title", "Outcome", "Updated"),
                filter=status_is("done"),
                sorts=descending("Updated"),
            ),
            View(
                key="inbox",
                name="Inbox",
                category="experiment",
                properties=("Title", "Est. impact", "Created"),
                filter={
                    "and": [
                        {"property": "Project Keys", "rich_text": {"equals": "[]"}},
                        status_is("open"),
                    ]
                },
                sorts=descending("Created"),
            ),
        ),
    ),
    Block(
        key="projects",
        title="Projects",
        icon="🗂",
        views=(
            View(
                key="active",
                name="Active",
                category="project",
                properties=("Title", "Status"),
                filter=status_is("active"),
                sorts=descending("Updated"),
                kind="gallery",
            ),
        ),
    ),
    Block(
        key="papers",
        title="Papers",
        icon="📚",
        views=(
            View(
                key="newest",
                name="Newest",
                category="paper",
                properties=("Title", "Authors", "Created"),
                sorts=descending("Created"),
            ),
        ),
    ),
)

PROJECT_BLOCKS: tuple[Block, ...] = (
    Block(
        key="needs-input",
        title="Needs your decision",
        icon="⚡",
        views=(
            View(
                key="needs-input",
                name="Awaiting you",
                category="experiment",
                properties=("Title", "Est. impact", "Updated"),
                filter=status_is("need-input"),
                sorts=descending("Updated"),
            ),
        ),
    ),
    Block(
        key="experiments",
        title="Experiments",
        icon="🧪",
        views=(
            View(
                key="current",
                name="Current work",
                category="experiment",
                properties=("Title", "Est. impact", "Updated"),
                filter={"property": "Status", "select": {"does_not_equal": "done"}},
                sorts=descending("Updated"),
                group_by_status=True,
            ),
            View(
                key="results",
                name="Results",
                category="experiment",
                properties=("Title", "Outcome", "Est. GPU hours", "Updated"),
                filter=status_is("done"),
                sorts=descending("Updated"),
            ),
        ),
    ),
    Block(
        key="hypotheses",
        title="Hypotheses",
        icon="💡",
        views=(
            View(
                key="open",
                name="Being tested",
                category="hypothesis",
                properties=("Title", "Status", "Updated"),
                filter={"or": [status_is("untested"), status_is("testing")]},
                sorts=descending("Updated"),
            ),
        ),
    ),
    Block(
        key="problems",
        title="Open problems",
        icon="🧱",
        views=(
            View(
                key="open",
                name="Open",
                category="problem",
                properties=("Title", "Updated"),
                filter=status_is("open"),
                sorts=descending("Updated"),
            ),
        ),
    ),
    Block(
        key="references",
        title="Key references",
        icon="📚",
        views=(
            View(
                key="linked",
                name="Linked",
                category="paper",
                properties=("Title", "Authors", "Updated"),
                sorts=descending("Updated"),
            ),
        ),
    ),
)


def _block_resources(
    block: Block,
    *,
    prefix: str,
    page_id: str,
    sources: Mapping[str, str],
    project_page_id: str | None,
    status_property_id: str,
) -> list[ManagedResource]:
    """The block's first view creates the container; the rest become its tabs."""
    resources: list[ManagedResource] = []
    primary_key = f"{prefix}.view.{block.key}"
    for view in block.views:
        source_id = sources.get(view.category)
        if not source_id:
            continue
        if view.group_by_status and not status_property_id:
            continue
        filter_ = (
            project_scoped(project_page_id, view.filter)
            if project_page_id
            else view.filter
        )
        first = not resources
        resources.append(
            linked_view(
                key=primary_key if first else f"{primary_key}.{view.key}",
                name=view.name,
                source_id=source_id,
                properties=view.properties,
                parent_page_id=page_id if first else None,
                container_key=None if first else primary_key,
                container_title=block.title if first else "",
                icon=block.icon if first else "",
                filter_=filter_,
                sorts=view.sorts,
                kind=view.kind,
                group_by=(
                    status_group_by(status_property_id) if view.group_by_status else None
                ),
            )
        )
    return resources


def _blocks(
    blocks: Sequence[Block],
    *,
    prefix: str,
    page_id: str,
    sources: Mapping[str, str],
    project_page_id: str | None = None,
    status_property_id: str = "",
) -> list[ManagedResource]:
    resources: list[ManagedResource] = []
    for block in blocks:
        resources.extend(
            _block_resources(
                block,
                prefix=prefix,
                page_id=page_id,
                sources=sources,
                project_page_id=project_page_id,
                status_property_id=status_property_id,
            )
        )
    return resources


def home_layout(
    parent_page_id: str, sources: Mapping[str, str]
) -> list[ManagedResource]:
    return [
        block_resource(
            "home.intro",
            parent_page_id,
            callout_block(HOME_INTRO, icon="🧠", color="blue_background"),
        ),
        *_blocks(
            HOME_BLOCKS, prefix="home", page_id=parent_page_id, sources=sources
        ),
        block_resource("home.divider", parent_page_id, divider_block()),
        block_resource("home.footer", parent_page_id, caption_block(TABLES_FOOTER)),
    ]


def project_layout(
    project_key: str,
    project_page_id: str,
    sources: Mapping[str, str],
    *,
    status_property_id: str,
) -> list[ManagedResource]:
    return _blocks(
        PROJECT_BLOCKS,
        prefix=f"project.{project_key}",
        page_id=project_page_id,
        sources=sources,
        project_page_id=project_page_id,
        status_property_id=status_property_id,
    )


def tables_layout(data_page_id: str, categories: Sequence[str]) -> list[ManagedResource]:
    """Just an intro. Each table carries its own description, so no legend."""
    return [
        block_resource(
            "tables.intro",
            data_page_id,
            callout_block(TABLES_INTRO, icon="🗄", color="gray_background"),
        )
    ]


def category_database_title(category: str) -> dict[str, object]:
    """Human title and icon for a canonical category table."""
    name = CATEGORY_TITLES.get(category, category.replace("-", " ").title())
    icon = CATEGORY_ICONS.get(category, "📄")
    return {
        "title": [{"type": "text", "text": {"content": name}}],
        "icon": {"type": "emoji", "emoji": icon},
        "description": [
            {"type": "text", "text": {"content": CATEGORY_BLURBS.get(category, "")}}
        ],
    }


def layout_fingerprint(resources: Sequence[ManagedResource]) -> str:
    """Hash the whole desired layout so a rebuild happens only when it changes."""
    payload = [
        {
            "key": resource.key,
            "kind": resource.kind,
            "version": resource.version,
            "create": resource.create_payload,
            "container": resource.container,
            "container_key": resource.container_key,
        }
        for resource in resources
    ]
    return hashlib.sha256(
        json.dumps(payload, sort_keys=True, default=str).encode()
    ).hexdigest()
