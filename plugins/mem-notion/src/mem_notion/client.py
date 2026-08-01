"""Small synchronous Notion REST client with bounded rate-limit retries."""
from __future__ import annotations

import re
import threading
import time
from collections.abc import Callable, Iterator
from threading import Lock
from typing import Any

import httpx
from mem.errors import PermanentJobError

API_VERSION = "2026-03-11"

# httpx defaults to 5s, which a page create carrying a converted paper's
# Markdown (tens of thousands of characters) routinely exceeds. Creates are not
# idempotent, so a premature timeout risks duplicating a page on retry.
DEFAULT_TIMEOUT = 120.0

# Creates (POST pages/databases/views, PATCH block children) are not idempotent:
# replaying one Notion already applied duplicates the resource. Only methods
# that can be repeated without adding anything are retried on timeouts and 5xx.
REPLAYABLE_METHODS = frozenset({"GET", "HEAD", "OPTIONS", "DELETE"})


class NotionBlockedError(PermanentJobError):
    """Cloudflare's WAF, not Notion, rejected the request at the edge.

    Notion always answers with a JSON error envelope; an HTML block page means the
    request never reached the API. The verdict is a function of the bytes sent, so
    replaying them only spends the job's remaining attempts on the same answer.
    """


def cloudflare_block(response: httpx.Response) -> str | None:
    """Return a one-line diagnostic if this is a Cloudflare rejection, else None.

    Deliberately excludes 429 (transient however it is dressed) and 5xx (the edge
    reporting an origin problem, which a retry can outlive)."""
    status = response.status_code
    content_type = response.headers.get("content-type", "")
    if not (400 <= status < 500) or status == 429 or "json" in content_type:
        return None
    body = response.text
    if response.headers.get("server", "").lower() != "cloudflare" and "Cloudflare" not in body:
        return None
    headline = re.search(r"<h1[^>]*>(.*?)</h1>", body, re.DOTALL)
    excerpt = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", headline[1] if headline else body))
    ray = response.headers.get("cf-ray", "unknown")
    return f"{excerpt.strip()[:120]} (cf-ray {ray})"


def notion_error(response: httpx.Response) -> str | None:
    """Notion's own ``code`` and ``message`` for a rejected request, if it sent
    them. ``raise_for_status`` reports only the status line, so every 4xx read the
    same however precisely Notion had named the cause (issue #148)."""
    try:
        body = response.json() if "json" in response.headers.get("content-type", "") else {}
    except ValueError:
        body = {}
    if not isinstance(body, dict):
        return None
    return ": ".join(str(body[key]) for key in ("code", "message") if body.get(key)) or None


class NotionClient:
    def __init__(
        self,
        token: str,
        *,
        client: httpx.Client | None = None,
        base_url: str = "https://api.notion.com/v1",
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
        requests_per_second: float = 3.0,
        max_retries: int = 5,
        timeout: float = DEFAULT_TIMEOUT,
    ):
        if requests_per_second <= 0:
            raise ValueError("requests_per_second must be positive")
        self._client = client or httpx.Client(timeout=timeout)
        self.base_url = base_url.rstrip("/")
        self.sleep = sleep
        self.clock = clock
        self.request_interval = 1.0 / requests_per_second
        self._last_request_at: float | None = None
        self._throttle_lock = Lock()
        self.max_retries = max_retries
        self._counters = threading.local()
        self.headers = {
            "Authorization": f"Bearer {token}",
            "Notion-Version": API_VERSION,
        }

    @property
    def counters(self) -> tuple[int, float]:
        """(requests sent, seconds waiting for rate budget) on THIS thread, since
        it started -- difference them around a phase to attribute its cost. Per
        thread because request path and job worker share a client, not a story."""
        return (getattr(self._counters, "calls", 0),
                getattr(self._counters, "waited", 0.0))

    def _record(self, *, calls: int = 0, waited: float = 0.0) -> None:
        self._counters.calls = getattr(self._counters, "calls", 0) + calls
        self._counters.waited = getattr(self._counters, "waited", 0.0) + waited

    def _throttle(self) -> None:
        entered = self.clock()
        with self._throttle_lock:
            now = self.clock()
            if self._last_request_at is None:
                self._last_request_at = now
            else:
                target = self._last_request_at + self.request_interval
                if now < target:
                    self.sleep(target - now)
                self._last_request_at = max(target, self.clock())
        self._record(waited=self.clock() - entered)

    def request(self, method: str, path: str, **kwargs: Any) -> httpx.Response:
        method = method.upper()
        replayable = method in REPLAYABLE_METHODS
        delay = 0.5
        for attempt in range(self.max_retries + 1):
            self._throttle()
            self._record(calls=1)
            try:
                response = self._client.request(
                    method, f"{self.base_url}/{path.lstrip('/')}", headers=self.headers, **kwargs
                )
            except httpx.TransportError:
                # Notion may have applied a create whose response never arrived.
                if attempt == self.max_retries or not replayable:
                    raise
                self.sleep(delay)
                delay = min(delay * 2, 8.0)
                continue
            # 429 means the request was rejected outright, so replaying it is
            # safe for any method. A 5xx may have been applied server-side.
            retryable = response.status_code == 429 or (
                response.status_code >= 500 and replayable
            )
            if not retryable or attempt == self.max_retries:
                blocked = cloudflare_block(response)
                if blocked is not None:
                    raise NotionBlockedError(
                        f"blocked by Cloudflare in front of api.notion.com, not a Notion "
                        f"API error: HTTP {response.status_code} on {method} "
                        f"{path.lstrip('/')} -- {blocked}. The request body tripped a WAF "
                        f"signature, so sending the same bytes again cannot succeed."
                    )
                try:
                    response.raise_for_status()
                except httpx.HTTPStatusError as exc:
                    if (detail := notion_error(response)) is None:
                        raise
                    raise httpx.HTTPStatusError(f"{exc}\nNotion said: {detail}",
                                                request=exc.request, response=response) from None
                return response
            retry_after = response.headers.get("Retry-After")
            wait = float(retry_after) if retry_after is not None else delay
            self.sleep(min(wait, 30.0))
            delay = min(delay * 2, 8.0)
        raise AssertionError("unreachable")

    def paginate(self, method: str, path: str, **kwargs: Any) -> Iterator[dict[str, Any]]:
        method = method.upper()
        cursor_key = "params" if method == "GET" else "json"
        page = dict(kwargs.pop(cursor_key, {}))
        while True:
            payload = self.request(method, path, **{cursor_key: page}, **kwargs).json()
            yield from payload.get("results", [])
            if not payload.get("has_more"):
                return
            page["start_cursor"] = payload["next_cursor"]

    def close(self) -> None:
        self._client.close()

    def download(self, url: str) -> bytes:
        response = self._client.get(url)
        response.raise_for_status()
        return response.content
