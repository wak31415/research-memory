import hashlib
from mem.revision import compute_revision, normalize_lf


def test_normalize_lf():
    assert normalize_lf("a\r\nb\rc\n") == "a\nb\nc\n"


def test_revision_is_sha256_of_lf_bytes():
    assert compute_revision("hello\n") == hashlib.sha256(b"hello\n").hexdigest()


def test_crlf_and_lf_share_revision():
    assert compute_revision("a\r\nb") == compute_revision("a\nb")
