import pytest

from mem_notion.project_mapping import keys_from_relation, project_page_maps, relation_value


def _project(page_id, key):
    return {
        "id": page_id,
        "properties": {
            "Project Key": {"type": "rich_text", "rich_text": [{"plain_text": key}]}
        },
    }


def test_project_mapping_round_trip_and_unresolved_key_behavior():
    by_key, by_page = project_page_maps([_project("p1", "compiler")])
    relation = relation_value(["compiler", "unknown"], by_key)

    assert relation == {"relation": [{"id": "p1"}]}
    assert keys_from_relation(relation, by_page) == ["compiler"]


def test_project_mapping_rejects_duplicate_keys():
    with pytest.raises(ValueError, match="duplicate"):
        project_page_maps([_project("p1", "compiler"), _project("p2", "compiler")])
