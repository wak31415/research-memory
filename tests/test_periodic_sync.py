"""Periodic storage sync runs off-loop with worker-owned SQLite connections."""
import asyncio
import threading
import time

from mem.server.periodic_sync import PeriodicSyncRunner


def test_sync_uses_worker_local_services_and_is_single_flight(tmp_path):
    calls: list[tuple[str, int]] = []
    state = {"active": 0, "max_active": 0}
    state_lock = threading.Lock()

    class Service:
        def __init__(self, root, *, embedder):
            calls.append(("open", threading.get_ident()))

        def sync(self, rebuild=False):
            with state_lock:
                state["active"] += 1
                state["max_active"] = max(state["max_active"], state["active"])
            calls.append(("sync", threading.get_ident()))
            time.sleep(0.02)
            with state_lock:
                state["active"] -= 1
            return rebuild

        def close(self):
            calls.append(("close", threading.get_ident()))

    async def drive():
        loop_thread = threading.get_ident()
        runner = PeriodicSyncRunner(tmp_path, embedder=None, service_factory=Service)
        assert await asyncio.gather(runner.sync(), runner.sync(rebuild=True)) == [False, True]
        return loop_thread

    loop_thread = asyncio.run(drive())
    assert state["max_active"] == 1
    assert [name for name, _ in calls] == ["open", "sync", "close"] * 2
    for offset in (0, 3):
        thread_ids = {thread_id for _, thread_id in calls[offset:offset + 3]}
        assert len(thread_ids) == 1
        assert loop_thread not in thread_ids


def test_periodic_failures_back_off_and_success_resets_interval(tmp_path):
    waits: list[float] = []
    attempts = 0

    class Service:
        def __init__(self, root, *, embedder):
            pass

        def sync(self, rebuild=False):
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                raise RuntimeError("rate limited")

        def close(self):
            pass

    async def wait_for_stop(stop, delay):
        waits.append(delay)
        if len(waits) == 3:
            stop.set()
            return True
        return False

    async def drive():
        runner = PeriodicSyncRunner(
            tmp_path, embedder=None, service_factory=Service,
            wait_for_stop=wait_for_stop, max_backoff_seconds=60,
        )
        await runner.run_periodically(asyncio.Event(), interval_seconds=5)

    asyncio.run(drive())
    assert attempts == 2
    assert waits == [5, 10, 5]
