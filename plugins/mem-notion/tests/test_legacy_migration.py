import pytest

from mem_notion.legacy_migration import mark_completed, plan_legacy_project_migration


def _source():
    return {"properties": {"Project": {"id": "legacy-project", "type": "rich_text"}}}


def _legacy_page(page_id="paper-1", key="compiler"):
    return {
        "id": page_id,
        "category": "paper",
        "properties": {
            "Project": {"type": "rich_text", "rich_text": [{"plain_text": key}]}
        },
    }


def _project_page():
    return {
        "id": "project-1",
        "properties": {
            "Project Key": {
                "type": "rich_text",
                "rich_text": [{"plain_text": "compiler"}],
            }
        },
    }


def test_migration_plans_missing_projects_before_backfill_and_rename():
    plan = plan_legacy_project_migration(
        sources={"paper": _source()}, pages=[_legacy_page()], project_pages=[]
    )
    assert plan.missing_project_keys == ("compiler",)
    assert [item.page_id for item in plan.backfills] == ["paper-1"]
    assert plan.renames == ()


def test_migration_is_resumable_and_only_renames_after_every_backfill():
    checkpoint = mark_completed({}, "paper-1")
    plan = plan_legacy_project_migration(
        sources={"paper": _source()},
        pages=[_legacy_page()],
        project_pages=[_project_page()],
        state=checkpoint,
    )
    assert plan.missing_project_keys == ()
    assert plan.backfills == ()
    assert plan.renames[0].new_name == "Legacy Project"
    assert plan.renames[0].property_id == "legacy-project"


def test_failed_preflight_returns_no_partial_plan():
    source = {"properties": {"Project": {"id": "p", "type": "select"}}}
    with pytest.raises(ValueError, match="must be rich_text"):
        plan_legacy_project_migration(
            sources={"paper": source},
            pages=[_legacy_page()],
            project_pages=[_project_page()],
        )
