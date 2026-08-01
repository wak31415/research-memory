"""Load Zotero credentials from a local .env for the gated live tests.

Values are only ever placed into os.environ programmatically — never
printed, logged, or asserted on. Search order: this package's .env, then the
workspace root's .env. Existing environment wins.
"""

import os
from pathlib import Path

_REPO = Path(__file__).resolve().parents[1]


def _load_env() -> None:
    for candidate in (_REPO / ".env", _REPO.parents[1] / ".env"):
        if not candidate.exists():
            continue
        for line in candidate.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, _, value = line.partition("=")
            os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


_load_env()


def _resolve_library_id() -> None:
    """If the key is set but the library id is missing or non-numeric,
    derive the numeric userID from the key itself (/keys/current) —
    programmatic only, never printed. Keyless runs make no network calls."""
    key = os.environ.get("ZOTERO_API_KEY")
    lib = os.environ.get("ZOTERO_LIBRARY_ID")
    if not key or (lib and lib.isdigit()):
        return
    try:
        from mem_zotero.client import ZoteroWebClient

        os.environ["ZOTERO_LIBRARY_ID"] = ZoteroWebClient.resolve_user_id(key)
    except Exception:
        os.environ.pop("ZOTERO_LIBRARY_ID", None)  # leave unset -> live tests skip


_resolve_library_id()
