import re
import unicodedata
from collections.abc import Collection
from datetime import date

_NON_ALNUM = re.compile(r"[^a-z0-9]+")


def slugify(title: str) -> str:
    """Kebab-case slug: NFKD-normalize, strip diacritics, lowercase,
    collapse non-alphanumeric runs to '-', trim edges; "untitled" if empty.
    """
    normalized = unicodedata.normalize("NFKD", title)
    stripped = "".join(c for c in normalized if not unicodedata.combining(c))
    slug = _NON_ALNUM.sub("-", stripped.lower()).strip("-")
    return slug or "untitled"


def unique_slug(title: str, entity_id: str, taken: Collection[str]) -> str:
    """slugify(title), disambiguated with a lowercase id suffix on collision."""
    slug = slugify(title)
    if slug in taken:
        return f"{slug}-{entity_id[-6:].lower()}"
    return slug


def dated_filename(slug: str, on: date) -> str:
    """Filename stem combining an ISO date and a slug: 'YYYY-MM-DD-slug'."""
    return f"{on:%Y-%m-%d}-{slug}"
