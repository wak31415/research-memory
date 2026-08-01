"""Pins LocalZotero's ping/read_items request shape and response parsing
against a mocked transport -- no real network calls (see test_live_local.py
for the one suite that touches the real, locally running Zotero)."""
import httpx
import pytest

from mem_zotero.local import LocalZotero


def local_client(handler) -> LocalZotero:
    return LocalZotero(client=httpx.Client(transport=httpx.MockTransport(handler)))


def test_ping_true_when_running():
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/connector/ping"
        return httpx.Response(200, text="Zotero is running")

    assert local_client(handler).ping() is True


@pytest.mark.parametrize("status,text", [(404, "Zotero is running"), (200, "nope")])
def test_ping_false_when_not_running(status, text):
    client = local_client(lambda r: httpx.Response(status, text=text))
    assert client.ping() is False


def test_ping_false_on_connection_error():
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    assert local_client(handler).ping() is False


def test_read_items_parses_json_list():
    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/users/0/items"
        assert dict(request.url.params) == {"limit": "3"}
        return httpx.Response(200, json=[{"key": "A"}, {"key": "B"}])

    assert local_client(handler).read_items(limit=3) == [{"key": "A"}, {"key": "B"}]
