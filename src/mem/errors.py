class MemError(Exception):
    """Base class for all mem errors."""


class NotFoundError(MemError):
    """Entity, artifact, or block does not exist."""


class PermanentJobError(MemError):
    """A job failure that no retry can turn into a success -- a 4xx from an
    upstream API, a misconfiguration. A handler raises it (``from`` the original
    error, so the diagnostic survives) and the JobQueue fails the job at once
    instead of spending its remaining attempts on the same answer."""


class FrontmatterError(MemError):
    """A document's YAML frontmatter is missing, malformed, or not a mapping."""


class RevisionMismatchError(MemError):
    """A conditional write named a revision that is no longer current."""

    def __init__(self, expected: str, actual: str, message: str | None = None):
        self.expected = expected
        self.actual = actual
        super().__init__(
            message or f"revision mismatch: expected {expected}, current is {actual}"
        )

class StorageConflictError(RevisionMismatchError):
    """A canonical backend detected a stale or externally-interfered write."""


class EditMatchError(MemError):
    """A str_replace patch matched zero or multiple times; nothing was applied.
    Messages use Anthropic's canonical wording verbatim (research doc §1b)."""

    def __init__(self, message: str, *, old_string: str,
                 line_numbers: list[int] | None = None):
        self.old_string = old_string
        self.line_numbers = line_numbers
        super().__init__(message)

    @classmethod
    def not_found(cls, old_string: str, path: str) -> "EditMatchError":
        return cls(
            f"No replacement was performed, old_str `{old_string}` "
            f"did not appear verbatim in {path}.",
            old_string=old_string,
        )

    @classmethod
    def multiple(cls, old_string: str, line_numbers: list[int]) -> "EditMatchError":
        lines = ", ".join(str(n) for n in line_numbers)
        return cls(
            f"No replacement was performed. Multiple occurrences of old_str "
            f"`{old_string}` in lines: {lines}. Please ensure it is unique",
            old_string=old_string,
            line_numbers=line_numbers,
        )


class IdempotencyConflictError(MemError):
    """An idempotency key was reused with a different request body (409-equivalent)."""

    def __init__(self, scope: str, op: str, key: str):
        self.scope, self.op, self.key = scope, op, key
        super().__init__(f"idempotency key '{key}' for op '{op}' reused with a "
                         f"different request body")


class UnknownCategoryError(MemError):
    """A category name is not declared in the registry."""

    def __init__(self, name: str, suggestion: str | None, declared: list[str]):
        self.name = name
        self.suggestion = suggestion
        self.declared = declared
        message = f"Unknown category '{name}'."
        if suggestion:
            message += f" Did you mean '{suggestion}'?"
        message += f" Declared categories: {', '.join(declared)}"
        super().__init__(message)


class DuplicateCategoryError(MemError):
    """A category with this name is already declared in the registry."""

    def __init__(self, name: str):
        self.name = name
        super().__init__(f"Category '{name}' is already declared")
