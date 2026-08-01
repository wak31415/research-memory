import httpx
import pytest
from mem.errors import PermanentJobError

from mem_notion.client import API_VERSION, NotionBlockedError, NotionClient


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


# Trimmed from a real api.notion.com WAF rejection (public block page, no secrets).
CLOUDFLARE_BLOCK = (
    '<!DOCTYPE html><html lang="en-US"><head>'
    "<title>Attention Required! | Cloudflare</title></head><body>"
    '<div id="cf-error-details" class="cf-error-details-wrapper">'
    '<h1 data-translate="block_headline">Sorry, you have been blocked</h1>'
    '<h2 class="cf-subheadline">You are unable to access notion.com</h2>'
    "<p>This website is using a security service to protect itself from online "
    "attacks. The action you just performed triggered the security solution.</p>"
    '</div><div class="cf-footer-item">Ray ID: <strong>a23e5d581be2d649</strong>'
    "</div></body></html>"
)


def _blocked(status: int = 403) -> httpx.Response:
    return httpx.Response(
        status,
        headers={
            "content-type": "text/html; charset=UTF-8",
            "server": "cloudflare",
            "cf-ray": "a23e5d581be2d649-IAD",
            "Retry-After": "0",
        },
        text=CLOUDFLARE_BLOCK,
    )


def test_a_cloudflare_html_block_is_named_as_such_and_never_retried():
    """The WAF in front of file_uploads/*/send scores the raw multipart body and
    403s attack-shaped scientific text. The body is a Cloudflare HTML page, not
    Notion's JSON error envelope, and the same bytes block again (#108)."""
    calls, _, client = _counting_client(_blocked)

    with pytest.raises(NotionBlockedError) as caught:
        client.request("POST", "file_uploads/abc/send", files={"file": ("t.txt", b"x")})

    message = str(caught.value)
    assert isinstance(caught.value, PermanentJobError)
    assert "Cloudflare" in message and "not a Notion API error" in message
    assert "file_uploads/abc/send" in message
    assert "a23e5d581be2d649-IAD" in message
    assert "Sorry, you have been blocked" in message
    assert "<html" not in message and len(message) < 600
    assert len(calls) == 1


def test_a_real_notion_json_error_is_left_alone_but_quotes_what_notion_said():
    """Only a non-JSON edge response is a Cloudflare block; Notion's own 4xx keeps
    raising httpx.HTTPStatusError -- now carrying the code and message its body
    names, without which an expired file upload read like a malformed one (#148
    extends the Cloudflare-HTML diagnostic of #109 to plain API errors)."""
    calls, _, client = _counting_client(
        lambda: httpx.Response(403, json={"object": "error", "code": "restricted_resource",
                                          "message": "Insufficient permissions."})
    )

    with pytest.raises(httpx.HTTPStatusError) as caught:
        client.request("GET", "pages/abc")
    assert "restricted_resource: Insufficient permissions." in str(caught.value)
    assert len(calls) == 1


def test_cloudflare_rate_limiting_still_retries():
    """A 429 is transient however it is dressed; only 4xx rejections are permanent."""
    responses = [_blocked(429), httpx.Response(200, json={})]
    calls, _, client = _counting_client(lambda: responses.pop(0))

    assert client.request("POST", "file_uploads", json={}).status_code == 200
    assert len(calls) == 2
