import pytest
from pydantic import ValidationError

from mem.categories import PRESETS, CategoryRegistry, CategorySpec
from mem.config import Config, RelationsSection, SearchSection, ServerSection, VaultSection
from mem.errors import DuplicateCategoryError, UnknownCategoryError


def _config(categories=None):
    return Config(
        vault=VaultSection(), server=ServerSection(),
        search=SearchSection(), relations=RelationsSection(),
        categories=categories or {},
    )


def test_presets_are_the_six_with_exact_traits_and_folders():
    assert set(PRESETS) == {"problem", "bug", "hypothesis", "experiment", "paper", "dataset"}
    assert PRESETS["problem"] == CategorySpec(
        name="problem", folder="problems", status=["open", "resolved"])
    assert PRESETS["bug"] == CategorySpec(
        name="bug", folder="bugs", status=["open", "fixed"])
    assert PRESETS["hypothesis"] == CategorySpec(
        name="hypothesis", folder="hypotheses",
        status=["untested", "testing", "supported", "refuted"])
    assert PRESETS["experiment"] == CategorySpec(
        name="experiment", folder="experiments", dated=True)
    assert PRESETS["paper"] == CategorySpec(
        name="paper", folder="papers", external=True)
    assert PRESETS["dataset"] == CategorySpec(
        name="dataset", folder="datasets", external=True)


def test_folder_defaults_to_name_plus_s_when_not_given():
    spec = CategorySpec(name="decision", status=["open", "done"])
    assert spec.folder == "decisions"


def test_explicit_folder_is_kept():
    spec = CategorySpec(name="hypothesis", folder="hypotheses")
    assert spec.folder == "hypotheses"


def test_missing_name_raises_validation_error_not_keyerror():
    with pytest.raises(ValidationError):
        CategorySpec()


def test_get_unknown_category_suggests_close_match():
    registry = CategoryRegistry(PRESETS.values())
    with pytest.raises(UnknownCategoryError) as exc_info:
        registry.get("papr")
    assert str(exc_info.value) == (
        "Unknown category 'papr'. Did you mean 'paper'? "
        "Declared categories: bug, dataset, experiment, hypothesis, paper, problem"
    )


def test_get_unknown_category_no_close_match_omits_suggestion():
    registry = CategoryRegistry(PRESETS.values())
    with pytest.raises(UnknownCategoryError) as exc_info:
        registry.get("zzz")
    assert str(exc_info.value) == (
        "Unknown category 'zzz'. "
        "Declared categories: bug, dataset, experiment, hypothesis, paper, problem"
    )


def test_get_known_category_returns_spec():
    registry = CategoryRegistry(PRESETS.values())
    assert registry.get("paper") is PRESETS["paper"]


def test_add_duplicate_raises():
    registry = CategoryRegistry([CategorySpec(name="paper", external=True)])
    with pytest.raises(DuplicateCategoryError):
        registry.add(CategorySpec(name="paper", external=True))


def test_from_config_parses_custom_category_table():
    config = _config({"decision": {"status": ["open", "done"]}})
    registry = CategoryRegistry.from_config(config)
    spec = registry.get("decision")
    assert spec.folder == "decisions"
    assert spec.status == ["open", "done"]


def test_from_config_empty_categories_falls_back_to_presets():
    config = _config({})
    registry = CategoryRegistry.from_config(config)
    assert registry.all() == CategoryRegistry(PRESETS.values()).all()


def test_all_sorted_by_name():
    registry = CategoryRegistry(PRESETS.values())
    assert [s.name for s in registry.all()] == sorted(PRESETS)
