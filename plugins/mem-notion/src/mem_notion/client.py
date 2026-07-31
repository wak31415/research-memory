"""Small synchronous Notion REST client with bounded rate-limit retries."""
from __future__ import annotations

import time
from collections.abc import Callable, Iterator
from threading import Lock
from typing import Any

import httpx

API_VERSION = "2026-03-11"

# httpx defaults to 5s, which a page create carrying a converted paper's
# Markdown (tens of thousands of characters) routinely exceeds. Creates are not
# idempotent, so a premature timeout risks duplicating a page on retry.
DEFAULT_TIMEOUT = 120.0

# Creates (POST pages/databases/views, PATCH block children) are not idempotent:
# replaying one Notion already applied duplicates the resource. Only methods
# that can be repeated without adding anything are retried on timeouts and 5xx.
REPLAYABLE_METHODS = frozenset({"GET", "HEAD", "OPTIONS", "DELETE"})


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
        self.headers = {
            "Authorization": f"Bearer {token}",
            "Notion-Version": API_VERSION,
        }

    def _throttle(self) -> None:
        with self._throttle_lock:
            now = self.clock()
            if self._last_request_at is None:
                self._last_request_at = now
                return
            target = self._last_request_at + self.request_interval
            if now < target:
                self.sleep(target - now)
            self._last_request_at = max(target, self.clock())

    def request(self, method: str, path: str, **kwargs: Any) -> httpx.Response:
        method = method.upper()
        replayable = method in REPLAYABLE_METHODS
        delay = 0.5
        for attempt in range(self.max_retries + 1):
            self._throttle()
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
                response.raise_for_status()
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
