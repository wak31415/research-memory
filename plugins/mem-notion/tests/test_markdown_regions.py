import pytest
from mem.errors import MemError

from mem_notion.markdown_regions import (
    PROJECT_NARRATIVE_END,
    PROJECT_NARRATIVE_START,
    plan_home_navigation_removal,
    plan_project_narrative_update,
    render_project_narrative,
)


def test_plans_targeted_narrative_update_and_preserves_dashboard():
    page = (
        "Intro\n"
        f"{render_project_narrative('Old narrative')}\n"
        "## Running experiments\n<database data-source-url=\"x\" />"
    )

    update = plan_project_narrative_update(page, "New narrative")

    assert update is not None
    assert update.old_str == render_project_narrative("Old narrative")
    assert update.new_str == render_project_narrative("New narrative")
    assert update.payload()["type"] == "update_content"
    assert "replace_content" not in update.payload()
    assert page.replace(update.old_str, update.new_str).endswith(
        "## Running experiments\n<database data-source-url=\"x\" />"
    )


def test_identical_narrative_is_a_noop():
    page = render_project_narrative("Same")
    assert plan_project_narrative_update(page, "Same") is None


@pytest.mark.parametrize(
    "page",
    [
        "no markers",
        f"{PROJECT_NARRATIVE_START}\ntext\n{PROJECT_NARRATIVE_END}"
        f"\n{PROJECT_NARRATIVE_START}\nagain\n{PROJECT_NARRATIVE_END}",
        f"{PROJECT_NARRATIVE_START}\nmissing end",
    ],
)
def test_rejects_missing_or_duplicate_markers(page):
    with pytest.raises(MemError, match="exactly one"):
        plan_project_narrative_update(page, "replacement")


def test_rejects_truncated_page_before_planning():
    with pytest.raises(MemError, match="truncated"):
        plan_project_narrative_update(
            render_project_narrative("Old"), "New", truncated=True
        )


def test_home_navigation_removal_is_a_noop_without_the_legacy_region():
    assert plan_home_navigation_removal("Human content") is None


def test_targets_notion_escaped_markers_without_normalizing_old_string():
    escaped = (
        r"\<!-- mem\:home-navigation\:start --\>" "\n"
        "## Quick navigation\n"
        r"\<!-- mem\:home-navigation\:end --\>"
    )

    removal = plan_home_navigation_removal(escaped)

    assert removal is not None
    assert removal.old_str == escaped
    assert removal.new_str == ""
