"""Read-only checks against a REAL, locally running Zotero desktop app on
127.0.0.1:23119. This suite NEVER writes to the local library -- it only
pings and reads. A quick reachability probe skips the whole module (with a
clear reason) when Zotero isn't running, so the rest of the suite stays
green without the app open."""
import httpx
import pytest

from mem_zotero.local import LocalZotero

PING_URL = "http://127.0.0.1:23119/connector/ping"


def _zotero_reachable() -> bool:
    try:
        resp = httpx.get(PING_URL, timeout=2)
    except httpx.HTTPError:
        return False
    return resp.status_code == 200 and "Zotero is running" in resp.text


pytestmark = pytest.mark.skipif(
    not _zotero_reachable(),
    reason="local Zotero not reachable at 127.0.0.1:23119 -- "
           "start the Zotero desktop app to run this suite",
)


def test_local_zotero_reachable():
    assert LocalZotero().ping() is True


def test_local_read_items():
    items = LocalZotero().read_items(limit=5)
    assert isinstance(items, list)
    assert len(items) <= 5
