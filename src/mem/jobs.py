"""JobQueue (spec §10): a plain FIFO ``jobs`` table in ops.db with
retry-with-backoff, drained by ONE global asyncio worker. Enqueue is idempotent
via the core contract (``run_idempotent`` replays a tiny ``JobHandle`` model).
Concurrency: sqlite conns are only safe serialized on one thread, so the worker
runs run_once via ``asyncio.to_thread`` on its OWN ops conn (same file, WAL) --
``for_worker`` -- while HTTP handlers keep using the service's conns on the loop.
"""
import asyncio
import json
import logging
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

from pydantic import BaseModel

from mem.entity import format_ts
from mem.idempotency import run_idempotent

logger = logging.getLogger(__name__)
MAX_ATTEMPTS = 3
BACKOFF = 30  # requeue run_after = now + 2**attempts * BACKOFF seconds


class JobHandle(BaseModel):
    job_id: int


class JobQueue:
    def __init__(self, ops_conn):
        self.ops = ops_conn
        self._handlers: dict[str, Callable[[dict], None]] = {}

    def register(self, job_type: str, handler: Callable[[dict], None]) -> None:
        self._handlers[job_type] = handler

    def for_worker(self, ops_conn) -> "JobQueue":  # sibling on its own conn, shared registry
        clone = JobQueue(ops_conn)
        clone._handlers = self._handlers
        return clone

    def enqueue(self, job_type: str, payload: dict, idempotency_key: str | None = None,
                scope: str = "local") -> int:
        def _run() -> JobHandle:
            cur = self.ops.execute(
                "INSERT INTO jobs (ts, type, payload, status) VALUES (?, ?, ?, 'queued')",
                (format_ts(datetime.now(UTC)), job_type, json.dumps(payload)))
            self.ops.commit()
            return JobHandle(job_id=cur.lastrowid)
        handle, _ = run_idempotent(self.ops, scope, f"job.{job_type}", idempotency_key,
                                   {"type": job_type, "payload": payload}, _run, JobHandle)
        return handle.job_id

    def run_once(self) -> bool:
        # claim oldest due queued job -> done | backoff-requeue | failed; True iff claimed
        now = format_ts(datetime.now(UTC))
        row = self.ops.execute(
            "SELECT * FROM jobs WHERE status='queued' AND (run_after IS NULL OR run_after<=?) "
            "ORDER BY id LIMIT 1", (now,)).fetchone()
        if row is None:
            return False
        self._set(row["id"], "running", row["attempts"])
        handler = self._handlers.get(row["type"])
        if handler is None:  # unknown type can never succeed -> permanent failure
            logger.warning("job %s failed: no handler for type %r", row["id"], row["type"])
            self._set(row["id"], "failed", row["attempts"])
            return True
        try:
            handler(json.loads(row["payload"]))
        except Exception as exc:
            self._retry_or_fail(row, exc)
        else:
            self._set(row["id"], "done", row["attempts"])
        return True

    def _retry_or_fail(self, row, exc: Exception) -> None:
        attempts = row["attempts"] + 1
        if attempts >= MAX_ATTEMPTS:
            logger.warning("job %s (%s) failed after %s attempts: %s",
                           row["id"], row["type"], attempts, exc)
            self._set(row["id"], "failed", attempts)
        else:
            after = format_ts(datetime.now(UTC) + timedelta(seconds=2**attempts * BACKOFF))
            self._set(row["id"], "queued", attempts, after)

    def _set(self, job_id, status, attempts, run_after=None) -> None:
        self.ops.execute("UPDATE jobs SET status=?, attempts=?, run_after=? WHERE id=?",
                         (status, attempts, run_after, job_id))
        self.ops.commit()

    def retry(self, job_id: int) -> None:  # failed -> queued, attempts and backoff reset
        self.ops.execute("UPDATE jobs SET status='queued', attempts=0, run_after=NULL "
                         "WHERE id=? AND status='failed'", (job_id,))
        self.ops.commit()

    def list(self, limit: int = 50) -> list[dict]:
        rows = self.ops.execute(
            "SELECT id, ts, type, payload, status, attempts, run_after FROM jobs "
            "ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
        return [{**dict(r), "payload": json.loads(r["payload"])} for r in rows]

    async def worker(self, stop: asyncio.Event, poll: float = 1.0) -> None:
        # drain until stop is set; an empty queue waits up to poll for stop (immediate wake)
        while not stop.is_set():
            if not await asyncio.to_thread(self.run_once):
                try:
                    await asyncio.wait_for(stop.wait(), timeout=poll)
                except asyncio.TimeoutError:
                    pass
