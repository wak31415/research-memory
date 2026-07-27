"""Nonblocking, single-flight storage synchronization for the server."""
import asyncio
import logging
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from mem.embed import Embedder
from mem.service import MemService

logger = logging.getLogger(__name__)

WaitForStop = Callable[[asyncio.Event, float], Awaitable[bool]]


async def _wait_for_stop(stop: asyncio.Event, delay: float) -> bool:
    """Return true when stopped, false when the delay elapsed."""
    try:
        await asyncio.wait_for(stop.wait(), timeout=delay)
    except TimeoutError:
        return False
    return True


class PeriodicSyncRunner:
    """Serialize sync requests and execute each on a worker-owned service.

    A service is opened, used, and closed inside one ``to_thread`` call. Its
    SQLite connections therefore never cross a thread boundary, while remote
    backend latency never blocks the ASGI event loop.
    """

    def __init__(
        self,
        vault_root: Path,
        *,
        embedder: Embedder | None,
        service_factory: Callable[..., Any] = MemService,
        wait_for_stop: WaitForStop = _wait_for_stop,
        max_backoff_seconds: float = 3600,
    ):
        self.vault_root = vault_root
        self.embedder = embedder
        self._service_factory = service_factory
        self._wait_for_stop = wait_for_stop
        self._max_backoff = max_backoff_seconds
        self._single_flight = asyncio.Lock()

    def _sync_in_worker(self, rebuild: bool):
        service = self._service_factory(self.vault_root, embedder=self.embedder)
        try:
            return service.sync(rebuild=rebuild)
        finally:
            service.close()

    async def sync(self, rebuild: bool = False):
        """Run manual or periodic sync through the same worker-local code path."""
        async with self._single_flight:
            return await asyncio.to_thread(self._sync_in_worker, rebuild)

    async def run_periodically(self, stop: asyncio.Event, interval_seconds: float) -> None:
        """Sync after each interval; failures back off until a successful run."""
        if interval_seconds <= 0:
            return
        failures = 0
        delay = interval_seconds
        while not await self._wait_for_stop(stop, delay):
            try:
                await self.sync()
            except Exception:
                failures += 1
                logger.exception("periodic storage sync failed")
            else:
                failures = 0
            ceiling = max(interval_seconds, self._max_backoff)
            delay = min(interval_seconds * (2 ** failures), ceiling)
