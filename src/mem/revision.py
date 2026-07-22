import hashlib


def normalize_lf(text: str) -> str:
    """Normalize CRLF and lone-CR line endings to LF."""
    return text.replace("\r\n", "\n").replace("\r", "\n")


def compute_revision(text: str) -> str:
    """SHA-256 hex digest over the canonical LF-normalized UTF-8 bytes."""
    return hashlib.sha256(normalize_lf(text).encode("utf-8")).hexdigest()
