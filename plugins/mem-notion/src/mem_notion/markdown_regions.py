"""Safe targeted updates for marker-managed project narrative Markdown."""
from dataclasses import dataclass

from mem.errors import MemError

PROJECT_NARRATIVE_START = "<!-- mem:project-narrative:start -->"
PROJECT_NARRATIVE_END = "<!-- mem:project-narrative:end -->"
HOME_NAVIGATION_START = "<!-- mem:home-navigation:start -->"
HOME_NAVIGATION_END = "<!-- mem:home-navigation:end -->"


def _escaped_marker(marker: str) -> str:
    return (
        marker.replace("<!--", r"\<!--")
        .replace(":", r"\:")
        .replace("-->", r"--\>")
    )


def _managed_region(page_markdown: str, start: str, end: str) -> str | None:
    found = []
    for begin_marker, end_marker in (
        (start, end),
        (_escaped_marker(start), _escaped_marker(end)),
    ):
        offset = 0
        while (begin := page_markdown.find(begin_marker, offset)) >= 0:
            finish = page_markdown.find(
                end_marker, begin + len(begin_marker)
            )
            if finish < 0:
                found.append(None)
                break
            finish += len(end_marker)
            found.append(page_markdown[begin:finish])
            offset = finish
    if len(found) > 1 or found == [None]:
        raise MemError("managed Markdown region is missing an end or is duplicated")
    return found[0] if found else None


@dataclass(frozen=True)
class MarkdownRegionUpdate:
    old_str: str
    new_str: str

    def payload(self) -> dict:
        """Return a Notion enhanced-Markdown targeted-update payload."""
        return {
            "type": "update_content",
            "update_content": {
                "content_updates": [{"old_str": self.old_str, "new_str": self.new_str}]
            },
        }


def render_project_narrative(markdown: str) -> str:
    content = markdown.strip()
    middle = f"\n{content}\n" if content else "\n"
    return f"{PROJECT_NARRATIVE_START}{middle}{PROJECT_NARRATIVE_END}"


def plan_project_narrative_update(
    page_markdown: str,
    narrative: str,
    *,
    truncated: bool = False,
) -> MarkdownRegionUpdate | None:
    """Replace only the uniquely marked narrative, preserving dashboard content."""
    if truncated:
        raise MemError("cannot update project narrative from truncated Markdown")
    try:
        old = _managed_region(
            page_markdown, PROJECT_NARRATIVE_START, PROJECT_NARRATIVE_END
        )
    except MemError as exc:
        raise MemError(
            "project page must contain exactly one managed narrative region"
        ) from exc
    if old is None:
        raise MemError(
            "project page must contain exactly one managed narrative region"
        )
    new = render_project_narrative(narrative)
    return None if old == new else MarkdownRegionUpdate(old, new)


def plan_home_navigation_removal(
    page_markdown: str,
    *,
    truncated: bool = False,
) -> MarkdownRegionUpdate | None:
    """Clear the legacy ``Quick navigation`` region, if a workspace still has one.

    Nothing writes this region any more; only the sweep that retires it from
    workspaces provisioned by the pre-linked-view layout still looks for it.
    """
    if truncated:
        raise MemError("cannot remove home navigation from truncated Markdown")
    old = _managed_region(
        page_markdown, HOME_NAVIGATION_START, HOME_NAVIGATION_END
    )
    return None if old is None else MarkdownRegionUpdate(old, "")
