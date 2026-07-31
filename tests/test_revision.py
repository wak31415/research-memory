import hashlib

import pytest

from mem.errors import MemError, RevisionMismatchError
from mem.revision import (REVISION_PREFIX_MIN, check_revision, compute_revision,
                          normalize_lf)


def test_normalize_lf():
    assert normalize_lf("a\r\nb\rc\n") == "a\nb\nc\n"


def test_revision_is_sha256_of_lf_bytes():
    assert compute_revision("hello\n") == hashlib.sha256(b"hello\n").hexdigest()


def test_crlf_and_lf_share_revision():
    assert compute_revision("a\r\nb") == compute_revision("a\nb")


def test_revision_mismatch_error_shape():
    err = RevisionMismatchError("aaa", "bbb")
    assert isinstance(err, MemError)
    assert err.expected == "aaa" and err.actual == "bbb"
    assert str(err) == "revision mismatch: expected aaa, current is bbb"


def test_check_revision_accepts_full_revision_and_the_printed_prefix():
    current = compute_revision("body\n")
    check_revision(current, current)
    check_revision(current[:REVISION_PREFIX_MIN], current)  # what save/read print


def test_check_revision_rejects_a_prefix_under_the_minimum_and_says_the_minimum():
    current = compute_revision("body\n")
    with pytest.raises(RevisionMismatchError) as exc:
        check_revision(current[:REVISION_PREFIX_MIN - 1], current)
    assert "too short" in str(exc.value) and str(REVISION_PREFIX_MIN) in str(exc.value)


def test_check_revision_rejects_a_long_enough_but_wrong_prefix():
    current = compute_revision("body\n")
    with pytest.raises(RevisionMismatchError) as exc:
        check_revision("deadbeef" * 8, current)
    assert str(exc.value) == f"revision mismatch: expected {'deadbeef' * 8}, current is {current}"
