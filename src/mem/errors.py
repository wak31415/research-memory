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
