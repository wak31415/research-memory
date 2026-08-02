from ulid import ULID


def new_id() -> str:
    """Return a new 26-character Crockford-base32 ULID string."""
    return str(ULID())
