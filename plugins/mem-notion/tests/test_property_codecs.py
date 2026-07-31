import pytest

from mem_notion.property_codecs import (
    decode_managed_fields,
    encode_managed_fields,
    property_text,
)


@pytest.mark.parametrize(
    "prop,expected",
    [
        ({"type": "rich_text", "rich_text": [{"plain_text": "a"}, {"plain_text": "b"}]}, "ab"),
        ({"type": "title", "title": [{"text": {"content": "Paper"}}]}, "Paper"),
        # Query responses drop `type`, so the shape alone has to identify the kind.
        ({"title": [{"plain_text": "Untyped"}]}, "Untyped"),
        ({"rich_text": [{"plain_text": "Untyped"}]}, "Untyped"),
        # An absent or emptied property reads as "" rather than raising.
        ({}, ""),
        ({"type": "rich_text", "rich_text": None}, ""),
        ({"type": "title", "title": []}, ""),
    ],
)
def test_property_text_reads_every_shape_a_page_property_can_take(prop, expected):
    assert property_text(prop) == expected


def test_multi_project_codec_preserves_unresolved_keys():
    encoded = encode_managed_fields(
        "paper",
        {"projects": ["compiler", "systems"]},
        project_page_ids={"compiler": "page-1"},
    )
    assert encoded["Projects"]["relation"] == [{"id": "page-1"}]
    decoded = decode_managed_fields("paper", encoded)
    assert decoded == {"projects": ["compiler", "systems"]}


def test_project_relation_is_a_fallback_when_keys_property_is_empty():
    properties = {
        "Project Keys": {"rich_text": []},
        "Projects": {"relation": [{"id": "page-a"}, {"id": "unknown"}]},
    }
    assert decode_managed_fields(
        "paper", properties, project_keys_by_page={"page-a": "compiler"}
    ) == {"projects": ["compiler"]}


def test_legacy_singular_project_is_read_but_not_written():
    assert decode_managed_fields(
        "paper",
        {"Project": {"type": "rich_text", "rich_text": [{"plain_text": "compiler"}]}},
    ) == {"projects": ["compiler"]}
    assert "Project" not in encode_managed_fields("paper", {"project": "compiler"})


def test_experiment_fields_use_native_types_and_round_trip():
    encoded = encode_managed_fields(
        "experiment",
        {
            "projects": ["compiler"],
            "outcome": "promising",
            "estimated_gpu_hours": 2.5,
            "estimated_impact": "high",
        },
    )
    assert encoded["Outcome"] == {"select": {"name": "promising"}}
    assert encoded["Est. GPU hours"] == {"number": 2.5}
    assert decode_managed_fields("experiment", encoded)["estimated_gpu_hours"] == 2.5


@pytest.mark.parametrize("value", [-1, float("inf"), float("nan")])
def test_gpu_hours_reject_invalid_values(value):
    with pytest.raises(ValueError, match="finite and non-negative"):
        encode_managed_fields("experiment", {"estimated_gpu_hours": value})
