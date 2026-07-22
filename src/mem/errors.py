class MemError(Exception):
    """Base class for all mem errors."""


class NotFoundError(MemError):
    """Entity, artifact, or block does not exist."""


class FrontmatterError(MemError):
    """A document's YAML frontmatter is missing, malformed, or not a mapping."""


class RevisionMismatchError(MemError):
    """A conditional write named a revision that is no longer current."""

    def __init__(self, expected: str, actual: str):
        self.expected = expected
        self.actual = actual
        super().__init__(
            f"revision mismatch: expected {expected}, current is {actual}"
        )
