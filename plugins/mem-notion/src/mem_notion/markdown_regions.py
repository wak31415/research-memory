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


@dataclass(frozen=True)
class MarkdownRegionInsert:
    content: str

    def payload(self) -> dict:
        return {
            "type": "insert_content",
            "insert_content": {
                "content": self.content,
                "position": {"type": "end"},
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


def render_home_navigation(links: list[tuple[str, str]]) -> str:
    items = "\n".join(f"- [{label}]({url})" for label, url in links)
    return (
        f"{HOME_NAVIGATION_START}\n"
        "## Quick navigation\n\n"
        f"{items}\n"
        f"{HOME_NAVIGATION_END}"
    )


def plan_home_navigation_update(
    page_markdown: str,
    links: list[tuple[str, str]],
    *,
    truncated: bool = False,
) -> MarkdownRegionInsert | MarkdownRegionUpdate | None:
    """Append navigation once, then update only its marker-managed region."""
    if truncated:
        raise MemError("cannot update home navigation from truncated Markdown")
    desired = render_home_navigation(links)
    old = _managed_region(
        page_markdown, HOME_NAVIGATION_START, HOME_NAVIGATION_END
    )
    if old is None:
        return MarkdownRegionInsert(desired)
    return None if old == desired else MarkdownRegionUpdate(old, desired)


def plan_home_navigation_removal(
    page_markdown: str,
    *,
    truncated: bool = False,
) -> MarkdownRegionUpdate | None:
    if truncated:
        raise MemError("cannot remove home navigation from truncated Markdown")
    old = _managed_region(
        page_markdown, HOME_NAVIGATION_START, HOME_NAVIGATION_END
    )
    return None if old is None else MarkdownRegionUpdate(old, "")
