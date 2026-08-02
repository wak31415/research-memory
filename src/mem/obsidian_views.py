"""Deterministic native Obsidian Bases definitions for research views."""
from dataclasses import dataclass

BASE_MARKER = "# mem-managed: obsidian-base-v1\n"
IMPACT_FORMULA = (
    'if(estimated_impact == "high", 3, '
    'if(estimated_impact == "medium", 2, '
    'if(estimated_impact == "low", 1, 0)))'
)


@dataclass(frozen=True)
class View:
    name: str
    filters: tuple[str, ...]
    order: tuple[str, ...]
    sort: tuple[tuple[str, str], ...]
    limit: int = 25


_EXPERIMENT_ORDER = (
    "file.name", "status", "estimated_impact", "estimated_gpu_hours", "updated",
)
_IMPACT_SORT = (
    ("formula.impact_rank", "DESC"), ("updated", "DESC"),
)
_GLOBALS = {
    "needs-input.base": View(
        "Needs input", ('category == "experiment"', 'status == "need-input"'),
        _EXPERIMENT_ORDER, _IMPACT_SORT),
    "running-now.base": View(
        "Running now", ('category == "experiment"', 'status == "running"'),
        _EXPERIMENT_ORDER, _IMPACT_SORT),
    "ideas-to-triage.base": View(
        "Ideas to triage", ('category == "experiment"', 'status == "open"'),
        _EXPERIMENT_ORDER, _IMPACT_SORT),
    "active-projects.base": View(
        "Active projects", ('category == "project"', 'status == "active"'),
        ("file.name", "status", "updated"), (("updated", "DESC"),)),
    "recent-results.base": View(
        "Recent results", ('category == "experiment"', 'status == "done"'),
        ("file.name", "outcome", "estimated_impact", "updated"),
        (("updated", "DESC"),), 25),
}
_PROJECT_VIEWS = (
    _GLOBALS["needs-input.base"],
    _GLOBALS["running-now.base"],
    _GLOBALS["ideas-to-triage.base"],
    _GLOBALS["recent-results.base"],
)


def _filter(lines: list[str], key: str, expressions: tuple[str, ...], indent: int) -> None:
    pad = " " * indent
    lines.extend((f"{pad}{key}:", f"{pad}  and:"))
    lines.extend(f"{pad}    - '{expression}'" for expression in expressions)


def _render(global_filters: tuple[str, ...], views: tuple[View, ...]) -> str:
    lines = [BASE_MARKER.rstrip("\n")]
    if global_filters:
        _filter(lines, "filters", global_filters, 0)
    lines.extend((
        "formulas:",
        f"  impact_rank: '{IMPACT_FORMULA}'",
        "properties:",
        "  formula.impact_rank:",
        "    displayName: Impact rank",
        "  estimated_gpu_hours:",
        "    displayName: GPU hours",
        "  estimated_impact:",
        "    displayName: Impact",
        "views:",
    ))
    for view in views:
        lines.extend((
            "  - type: table",
            f'    name: "{view.name}"',
            f"    limit: {view.limit}",
        ))
        _filter(lines, "filters", view.filters, 4)
        lines.append("    order:")
        lines.extend(f"      - {column}" for column in view.order)
        lines.append("    sort:")
        for prop, direction in view.sort:
            lines.extend((
                f"      - property: {prop}",
                f"        direction: {direction}",
            ))
    return "\n".join(lines) + "\n"


def desired_bases() -> dict[str, str]:
    """Return vault-relative paths and byte-stable YAML contents."""
    result = {
        f"_views/{name}": _render((), (view,))
        for name, view in _GLOBALS.items()
    }
    membership = (
        "list(projects).contains(this.file.name)",
        "project == this.file.name",
    )
    # Membership uses OR, unlike the normal helper's AND.
    content = _render((), _PROJECT_VIEWS)
    content = content.replace(
        "formulas:",
        "filters:\n  or:\n"
        + "\n".join(f"    - '{item}'" for item in membership)
        + "\nformulas:",
        1,
    )
    result["_views/project-workspace.base"] = content
    return result
