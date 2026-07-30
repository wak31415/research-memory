import httpx
import pytest

from mem_notion.client import API_VERSION, NotionClient


class FakeClock:
    def __init__(self):
        self.now = 0.0
        self.waits = []

    def __call__(self):
        return self.now

    def sleep(self, seconds):
        self.waits.append(seconds)
        self.now += seconds


def test_headers_pagination_and_rate_limit_retry():
    calls = []
    clock = FakeClock()

    def handler(request):
        calls.append(request)
        if len(calls) == 1:
            return httpx.Response(429, headers={"Retry-After": "0.25"})
        cursor = request.read().decode()
        if "next" in cursor:
            return httpx.Response(200, json={"results": [{"id": "b"}], "has_more": False})
        return httpx.Response(
            200, json={"results": [{"id": "a"}], "has_more": True, "next_cursor": "next"}
        )

    client = NotionClient(
        "secret",
        client=httpx.Client(transport=httpx.MockTransport(handler)),
        sleep=clock.sleep,
        clock=clock,
    )
    assert list(client.paginate("POST", "data_sources/ds/query")) == [{"id": "a"}, {"id": "b"}]
    assert clock.waits == pytest.approx([0.25, 1 / 12, 1 / 3])
    assert calls[0].headers["Notion-Version"] == API_VERSION
    assert calls[0].headers["Authorization"] == "Bearer secret"


def test_get_pagination_uses_query_parameters_without_a_request_body():
    calls = []

    def handler(request):
        calls.append(request)
        assert request.content == b""
        cursor = request.url.params.get("start_cursor")
        if cursor == "next":
            return httpx.Response(200, json={"results": [{"id": "b"}], "has_more": False})
        return httpx.Response(
            200, json={"results": [{"id": "a"}], "has_more": True, "next_cursor": "next"}
        )

    client = NotionClient(
        "secret",
        client=httpx.Client(transport=httpx.MockTransport(handler)),
        requests_per_second=1000,
    )

    assert list(client.paginate("GET", "blocks/page/children")) == [
        {"id": "a"},
        {"id": "b"},
    ]
    assert calls[1].url.params["start_cursor"] == "next"


def test_retries_transient_transport_error():
    calls = 0

    def handler(request):
        nonlocal calls
        calls += 1
        if calls == 1:
            raise httpx.ReadTimeout("transient")
        return httpx.Response(200, json={})

    clock = FakeClock()
    notion = NotionClient(
        "secret",
        client=httpx.Client(transport=httpx.MockTransport(handler)),
        sleep=clock.sleep,
        clock=clock,
    )
    assert notion.request("GET", "users/me").status_code == 200
    assert calls == 2 and clock.waits == [0.5]


def test_proactively_spaces_requests_at_three_per_second():
    clock = FakeClock()
    calls = []

    def handler(request):
        calls.append(clock())
        return httpx.Response(200, json={})

    notion = NotionClient(
        "secret",
        client=httpx.Client(transport=httpx.MockTransport(handler)),
        sleep=clock.sleep,
        clock=clock,
    )
    for _ in range(4):
        notion.request("GET", "users/me")

    assert calls == pytest.approx([0.0, 1 / 3, 2 / 3, 1.0])
    assert clock.waits == pytest.approx([1 / 3, 1 / 3, 1 / 3])


def test_default_timeout_survives_a_large_page_create():
    """httpx defaults to 5s; a paper's converted Markdown routinely exceeds it."""
    client = NotionClient("token")

    assert client._client.timeout.read >= 60
    assert NotionClient("token", timeout=7.5)._client.timeout.read == 7.5


def _counting_client(response_or_raise):
    calls = []
    clock = FakeClock()

    def handler(request):
        calls.append(request)
        return response_or_raise()

    return calls, clock, NotionClient(
        "secret",
        client=httpx.Client(transport=httpx.MockTransport(handler)),
        sleep=clock.sleep,
        clock=clock,
        max_retries=3,
    )


def test_a_create_is_never_retried_after_a_timeout_or_server_error():
    """Notion may already have applied a POST that timed out; retrying duplicates it."""
    def timeout():
        raise httpx.ReadTimeout("slow")

    calls, _, client = _counting_client(timeout)
    with pytest.raises(httpx.ReadTimeout):
        client.request("POST", "pages", json={})
    assert len(calls) == 1

    calls, _, client = _counting_client(lambda: httpx.Response(502))
    with pytest.raises(httpx.HTTPStatusError):
        client.request("POST", "views", json={})
    assert len(calls) == 1


def test_rate_limiting_is_still_retried_for_creates():
    """429 means Notion rejected the request outright, so nothing was created."""
    responses = [httpx.Response(429, headers={"Retry-After": "0"}), httpx.Response(200, json={})]
    calls, _, client = _counting_client(lambda: responses.pop(0))

    assert client.request("POST", "pages", json={}).status_code == 200
    assert len(calls) == 2


def test_reads_and_deletes_still_retry_transport_errors_and_server_errors():
    attempts = {"n": 0}

    def flaky():
        attempts["n"] += 1
        if attempts["n"] == 1:
            raise httpx.ReadTimeout("transient")
        return httpx.Response(200, json={})

    calls, _, client = _counting_client(flaky)
    assert client.request("get", "users/me").status_code == 200
    assert len(calls) == 2

    responses = [httpx.Response(503), httpx.Response(200, json={})]
    calls, _, client = _counting_client(lambda: responses.pop(0))
    assert client.request("DELETE", "blocks/abc").status_code == 200
    assert len(calls) == 2
