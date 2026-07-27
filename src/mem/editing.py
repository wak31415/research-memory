"""str_replace body patching (spec §6, Task 26). Exact match on LF-normalized
text; ``old_string`` must occur exactly once. Zero/multiple matches raise
EditMatchError with Anthropic's canonical wording (research doc §1b), nothing
applied. Frontmatter is never seen here -- callers pass the body alone."""
from mem.errors import EditMatchError, MemError
from mem.revision import normalize_lf


def apply_patch(body: str, old_string: str, new_string: str, *, path: str = "body") -> str:
    """Replace the unique occurrence of ``old_string`` with ``new_string``,
    returning the patched LF body. Both sides are CRLF/CR->LF normalized before
    matching. ``path`` only labels the zero-match error message."""
    if not old_string:
        raise MemError("old_string must not be empty")
    old, text = normalize_lf(old_string), normalize_lf(body)
    count = text.count(old)
    if count == 0:
        raise EditMatchError.not_found(old, path)
    if count > 1:
        raise EditMatchError.multiple(old, _match_lines(text, old))
    return text.replace(old, normalize_lf(new_string), 1)


def _match_lines(text: str, old: str) -> list[int]:
    """1-indexed starting line of every non-overlapping occurrence of ``old``."""
    lines, start = [], 0
    while (i := text.find(old, start)) != -1:
        lines.append(text.count("\n", 0, i) + 1)
        start = i + len(old)
    return lines
