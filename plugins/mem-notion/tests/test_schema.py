from mem_notion.schema import (
    EXPERIMENT_STATUSES,
    STATUS_COLORS,
    category_icon,
    desired_properties,
    missing_or_incompatible,
    select_option_additions,
    select_option_updates,
)


def test_preset_statuses_and_estimates_carry_meaningful_colors():
    experiment = desired_properties("experiment")

    assert experiment["Status"]["select"]["options"][3] == {
        "name": "need-input", "color": "red",
    }
    assert experiment["Outcome"]["select"]["options"][0] == {
        "name": "promising", "color": "green",
    }
    assert experiment["Est. impact"]["select"]["options"][0] == {
        "name": "high", "color": "red",
    }


def test_category_icons_fall_back_for_categories_declared_in_config():
    assert category_icon("experiment") == {"type": "emoji", "emoji": "🧪"}
    assert category_icon("decision") == {"type": "emoji", "emoji": "📄"}


def test_option_updates_recolor_existing_options_and_keep_unknown_ones():
    actual = {
        "type": "select",
        "select": {
            "options": [
                {"id": "o1", "name": "open", "color": "default"},
                {"id": "o2", "name": "mine", "color": "pink"},
            ]
        },
    }

    options = select_option_updates(actual, desired_properties("experiment")["Status"])

    assert options[0] == {"name": "open", "id": "o1", "color": "gray"}
    assert options[1] == {"name": "mine", "id": "o2"}
    assert {option["name"] for option in options[2:]} == set(EXPERIMENT_STATUSES[1:])


def test_option_updates_are_none_once_every_option_matches():
    desired = desired_properties("experiment")["Status"]
    actual = {
        "type": "select",
        "select": {
            "options": [
                {"id": name, "name": name, "color": STATUS_COLORS["experiment"][name]}
                for name in EXPERIMENT_STATUSES
            ]
        },
    }

    assert select_option_updates(actual, desired) is None


def test_experiment_schema_uses_ordinary_select_and_typed_estimates():
    schema = desired_properties("experiment")

    assert "status" not in schema["Status"]
    assert [option["name"] for option in schema["Status"]["select"]["options"]] == list(
        EXPERIMENT_STATUSES
    )
    assert schema["Outcome"]["select"]
    assert schema["Est. GPU hours"] == {"number": {"format": "number"}}
    assert schema["Est. impact"]["select"]


def test_project_schema_has_singular_immutable_key():
    schema = desired_properties("project")

    assert schema["Project Key"] == {"rich_text": {}}
    assert "Project Keys" not in schema
    assert "Projects" not in schema


def test_non_project_schema_gets_relation_and_lossless_keys():
    schema = desired_properties("paper", project_source_id="projects-source")

    assert schema["Projects"]["relation"]["data_source_id"] == "projects-source"
    assert schema["Project Keys"] == {"rich_text": {}}


def test_custom_category_status_options_are_preserved():
    schema = desired_properties("idea", categories={"idea": {"status": ["open", "kept"]}})
    assert schema["Status"]["select"]["options"] == [{"name": "open"}, {"name": "kept"}]


def test_schema_diff_separates_missing_wrong_type_and_option_additions():
    desired = desired_properties("experiment")
    actual = {
        "Title": {"type": "title", "title": {}},
        "Status": {
            "type": "select",
            "select": {"options": [{"name": "open"}]},
        },
        "Outcome": {"type": "rich_text", "rich_text": {}},
    }

    missing, incompatible = missing_or_incompatible(actual, desired)
    assert "Revision" in missing
    assert incompatible == ["Outcome"]
    assert select_option_additions(actual["Status"], desired["Status"]) == [
        {"name": name, "color": STATUS_COLORS["experiment"][name]}
        for name in EXPERIMENT_STATUSES[1:]
    ]
