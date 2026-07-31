import hashlib

from mem.errors import RevisionMismatchError

# Shortest revision a conditional write may name -- also the width every
# human-facing view prints, so a displayed revision round-trips verbatim.
REVISION_PREFIX_MIN = 12


def normalize_lf(text: str) -> str:
    """Normalize CRLF and lone-CR line endings to LF."""
    return text.replace("\r\n", "\n").replace("\r", "\n")


def compute_revision(text: str) -> str:
    """SHA-256 hex digest over the canonical LF-normalized UTF-8 bytes."""
    return hashlib.sha256(normalize_lf(text).encode("utf-8")).hexdigest()


def check_revision(given: str, current: str) -> None:
    """Guard a conditional write, git-style: ``given`` (an ``If-Match`` header or
    ``--if-revision`` value) must be ``current`` or a leading prefix of it at least
    ``REVISION_PREFIX_MIN`` chars long. The guard is not weakened -- there is exactly
    one current revision to compare against, so a prefix is never ambiguous, and any
    other value still raises. Callers keep using ``current``, never ``given``, as the
    exact compare-and-swap token they hand to storage.
    """
    if len(given) < REVISION_PREFIX_MIN:
        raise RevisionMismatchError(
            given, current,
            f"revision mismatch: '{given}' is too short -- pass the full revision or at "
            f"least its first {REVISION_PREFIX_MIN} characters (see 'mem read <id>')")
    if not current.startswith(given):
        raise RevisionMismatchError(given, current)
