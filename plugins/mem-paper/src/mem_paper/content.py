"""Stable paper body regions used by ingestion, digest replacement, and presentation."""

DIGEST_START = "<!-- mem:digest:start -->"
DIGEST_END = "<!-- mem:digest:end -->"
FULL_TEXT_START = "<!-- mem:full-text:start -->"
FULL_TEXT_END = "<!-- mem:full-text:end -->"
FIGURES_START = "<!-- mem:figures:start -->"
FIGURES_END = "<!-- mem:figures:end -->"


def region(start: str, content: str, end: str) -> str:
    return f"{start}\n{content.strip()}\n{end}"


def paper_body(full_text: str, *, digest: str = "", figures: str = "") -> str:
    return "\n\n".join(
        (
            region(DIGEST_START, digest, DIGEST_END),
            region(FULL_TEXT_START, full_text, FULL_TEXT_END),
            region(FIGURES_START, figures, FIGURES_END),
        )
    ) + "\n"


def current_digest(body: str) -> str:
    """The digest a body already carries, so rebuilding it never drops one."""
    start = body.find(DIGEST_START)
    end = body.find(DIGEST_END, start + len(DIGEST_START))
    return body[start + len(DIGEST_START):end].strip() if start >= 0 and end >= 0 else ""


def replace_digest(body: str, digest: str) -> str:
    replacement = region(DIGEST_START, digest, DIGEST_END)
    start = body.find(DIGEST_START)
    end = body.find(DIGEST_END, start + len(DIGEST_START))
    if start >= 0 and end >= 0:
        return f"{body[:start]}{replacement}{body[end + len(DIGEST_END):]}"
    return f"{replacement}\n\n{body.lstrip()}"
