from datetime import date

from mem.slugs import dated_filename, slugify, unique_slug


def test_slugify_basic_punctuation():
    assert slugify("NaN loss at high LR!") == "nan-loss-at-high-lr"


def test_slugify_strips_diacritics_and_non_ascii():
    assert slugify("Naïve Bayes ≥ 2×") == "naive-bayes-2"


def test_slugify_empty_becomes_untitled():
    assert slugify("") == "untitled"


def test_unique_slug_no_collision_keeps_plain_slug():
    assert unique_slug("Castle", "01H0000000000000000000ABCD", set()) == "castle"


def test_unique_slug_collision_appends_last_six_of_id_lowercased():
    entity_id = "01H0000000000000000000ABCD"
    result = unique_slug("Castle", entity_id, {"castle"})
    assert result == "castle-" + entity_id[-6:].lower()


def test_dated_filename():
    assert dated_filename("castle-17", date(2026, 7, 21)) == "2026-07-21-castle-17"
