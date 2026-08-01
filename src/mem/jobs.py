"""JobQueue (spec §10): a ``jobs`` table in ops.db with retry-with-backoff,
drained by ONE global asyncio worker. Ordering is FIFO within a lane and round
robin across lanes, so one caller's bulk batch (or bulk ``retry --failed``)
cannot starve another's. Enqueue is idempotent via the core contract
(``run_idempotent`` replays a tiny ``JobHandle`` model).
Concurrency: sqlite conns are only safe serialized on one thread, so the worker
runs run_once via ``asyncio.to_thread`` on its OWN ops conn (same file, WAL) --
``for_worker`` -- while HTTP handlers keep using the service's conns on the loop.
"""
import asyncio
import json
import logging
import traceback
from collections.abc import Callable
from datetime import UTC, datetime, timedelta

from pydantic import BaseModel

from mem.entity import format_ts
from mem.errors import NotFoundError, PermanentJobError
from mem.idempotency import run_idempotent

logger = logging.getLogger(__name__)
MAX_ATTEMPTS = 3
ACTION_PREFIX = "action."  # `mem action invoke <name>` enqueues type `action.<name>`
BACKOFF = 30  # requeue run_after = now + 2**attempts * BACKOFF seconds
ERROR_TAIL = 4000  # cap persisted diagnostics; the raise site is at the end of a traceback


def _tail(text: str, limit: int = ERROR_TAIL) -> str:
    return text[-limit:] if len(text) > limit else text


def _default_lane(job_type: str, payload: dict) -> str:
    """Fairness key when the caller names none: the payload's project if it has
    one, else the job type. Papers ingested for two different projects therefore
    take turns, and a cheap job type never queues behind a bulk of heavy ones."""
    project = payload.get("project")
    return project if isinstance(project, str) and project else job_type


class JobHandle(BaseModel):
    job_id: int


class JobQueue:
    def __init__(self, ops_conn):
        self.ops = ops_conn
        self._handlers: dict[str, Callable[[dict], object]] = {}
        self._lane_cursor = ""  # last lane served; see run_once

    def register(self, job_type: str, handler: Callable[[dict], object]) -> None:
        self._handlers[job_type] = handler

    def for_worker(self, ops_conn) -> "JobQueue":  # sibling on its own conn, shared registry
        clone = JobQueue(ops_conn)
        clone._handlers = self._handlers
        return clone

    def enqueue(self, job_type: str, payload: dict, idempotency_key: str | None = None,
                scope: str = "local", lane: str | None = None) -> int:
        lane = lane or _default_lane(job_type, payload)

        def _run() -> JobHandle:
            cur = self.ops.execute(
                "INSERT INTO jobs (ts, type, payload, status, lane) "
                "VALUES (?, ?, ?, 'queued', ?)",
                (format_ts(datetime.now(UTC)), job_type, json.dumps(payload), lane))
            self.ops.commit()
            return JobHandle(job_id=cur.lastrowid)
        handle, _ = run_idempotent(self.ops, scope, f"job.{job_type}", idempotency_key,
                                   {"type": job_type, "payload": payload}, _run, JobHandle)
        return handle.job_id

    def run_once(self) -> bool:
        # claim one due queued job -> done | backoff-requeue | failed; True iff claimed.
        # Selection is round robin over lanes, FIFO by id within a lane: take the
        # smallest lane ordered after the one served last, wrapping to the smallest
        # lane of all when none is. Lanes with nothing due are skipped, so an idle
        # or backed-off lane costs no turn, and a single lane degenerates to plain
        # FIFO. The cursor is per-worker memory on purpose: losing it on restart
        # costs one extra turn for the first lane, which is cheaper than a write.
        now = format_ts(datetime.now(UTC))
        row = self.ops.execute(
            "SELECT * FROM jobs WHERE status='queued' AND (run_after IS NULL OR run_after<=?) "
            "ORDER BY (COALESCE(lane, '') > ?) DESC, COALESCE(lane, ''), id LIMIT 1",
            (now, self._lane_cursor)).fetchone()
        if row is None:
            return False
        self._lane_cursor = row["lane"] or ""
        self._set(row["id"], "running", row["attempts"])
        handler = self._handlers.get(row["type"])
        if handler is None:  # unknown type can never succeed -> permanent failure
            msg = f"no handler registered for job type {row['type']!r}"
            logger.warning("job %s failed: no handler for type %r", row["id"], row["type"])
            self._set(row["id"], "failed", row["attempts"], error=msg)
            return True
        try:
            result = handler(json.loads(row["payload"]))
        except Exception as exc:
            self._retry_or_fail(row, exc)
        else:
            if hasattr(result, "model_dump"):
                result = result.model_dump(mode="json")
            self.ops.execute(
                "INSERT OR REPLACE INTO job_results (job_id, result) VALUES (?, ?)",
                (row["id"], json.dumps(result)))
            self._set(row["id"], "done", row["attempts"])
        return True

    def _retry_or_fail(self, row, exc: Exception) -> None:
        # A PermanentJobError is the handler saying "this answer will not change":
        # fail now, keeping the traceback, rather than replaying it MAX_ATTEMPTS times.
        attempts = row["attempts"] + 1
        error = _tail("".join(traceback.format_exception(type(exc), exc, exc.__traceback__)))
        if isinstance(exc, PermanentJobError) or attempts >= MAX_ATTEMPTS:
            logger.warning("job %s (%s) failed after %s attempts: %s",
                           row["id"], row["type"], attempts, exc)
            self._set(row["id"], "failed", attempts, error=error)
        else:
            after = format_ts(datetime.now(UTC) + timedelta(seconds=2**attempts * BACKOFF))
            self._set(row["id"], "queued", attempts, after, error=error)

    def _set(self, job_id, status, attempts, run_after=None, error=None) -> None:
        self.ops.execute(
            "UPDATE jobs SET status=?, attempts=?, run_after=?, last_error=? WHERE id=?",
            (status, attempts, run_after, error, job_id))
        self.ops.commit()

    def retry(self, job_id: int, force: bool = False) -> None:
        """failed -> queued, attempts and backoff reset (an operator saying "start over").
        ``force`` widens that to a ``running`` job, for an operator who knows the worker
        holding it is dead; the ordinary crash-and-restart case needs no flag, since
        ``worker`` reclaims orphans itself. Any other status is left alone."""
        allowed = ("failed", "running") if force else ("failed",)
        self.ops.execute(
            f"UPDATE jobs SET status='queued', attempts=0, run_after=NULL "
            f"WHERE id=? AND status IN ({','.join('?' * len(allowed))})", (job_id, *allowed))
        self.ops.commit()

    def resolve_type(self, job_type: str | None) -> str | None:
        """`--type paper.ingest` must find the `action.paper.ingest` rows `mem action invoke`
        enqueues -- a filter that silently matches nothing costs an operator an hour. The
        fallback only fires when the literal type matches NO job at all, so a real type is
        never shadowed, and `action.` is the action registry's namespace, so it is unambiguous.
        Matching transparently beats a "did you mean" hint here because the same filter feeds a
        read (`jobs list`) and a mutation (`retry --failed`), and an empty list is a legitimate
        answer for both -- turning it into an error would break `--json` callers."""
        if job_type is None or job_type.startswith(ACTION_PREFIX) or self._has_type(job_type):
            return job_type
        prefixed = ACTION_PREFIX + job_type
        return prefixed if self._has_type(prefixed) else job_type

    def _has_type(self, job_type: str) -> bool:
        return self.ops.execute("SELECT 1 FROM jobs WHERE type=? LIMIT 1",
                                (job_type,)).fetchone() is not None

    def reclaim_running(self) -> list[int]:
        """Requeue every row left in ``running`` and return their ids, oldest first.

        There is exactly ONE global worker per process, so a ``running`` row seen at
        worker startup cannot be running: it belongs to a process that died mid-job
        (crash, restart, deploy) and would otherwise starve forever -- the worker only
        claims ``queued``, and ``retry`` only accepts ``failed``.

        ``attempts`` is deliberately left UNCHANGED: the attempt *died*, it did not
        *fail*, so it must not burn one of MAX_ATTEMPTS or a restart during a long job
        could exhaust a healthy job's budget. ``run_after`` is cleared so a reclaimed
        job is due immediately rather than parked behind a stale backoff. Requeueing is
        safe because job handlers are resume-aware/idempotent by contract.
        """
        rows = self.ops.execute(
            "SELECT id, type, attempts FROM jobs WHERE status='running' ORDER BY id").fetchall()
        for row in rows:
            logger.warning("reclaiming job %s (%s) left running by a dead worker; "
                           "requeued with attempts=%s", row["id"], row["type"], row["attempts"])
        if rows:
            self.ops.execute(
                "UPDATE jobs SET status='queued', run_after=NULL WHERE status='running'")
            self.ops.commit()
        return [row["id"] for row in rows]

    def failed_ids(self, job_type: str | None = None) -> list[int]:
        """Read-only: ids of every failed job, oldest first, optionally one type."""
        job_type = self.resolve_type(job_type)
        where = "status='failed'" + (" AND type=?" if job_type is not None else "")
        params = () if job_type is None else (job_type,)
        rows = self.ops.execute(f"SELECT id FROM jobs WHERE {where} ORDER BY id", params).fetchall()
        return [row["id"] for row in rows]

    def list(self, limit: int = 50, status: str | None = None,
             job_type: str | None = None) -> list[dict]:
        # filter in SQL: with hundreds of jobs the newest `limit` rows must already be
        # the ones the caller asked for, not a page that gets thinned client-side
        terms = [(sql, v) for sql, v in (("jobs.status=?", status),
                                         ("jobs.type=?", self.resolve_type(job_type)))
                 if v is not None]
        where = ("WHERE " + " AND ".join(sql for sql, _ in terms) + " ") if terms else ""
        args = (*(v for _, v in terms), limit)
        rows = self.ops.execute(
            "SELECT jobs.id, ts, type, payload, status, attempts, run_after, "
            "last_error, lane, result "
            "FROM jobs LEFT JOIN job_results ON job_results.job_id=jobs.id "
            f"{where}ORDER BY id DESC LIMIT ?", args).fetchall()
        return [{**dict(r), "payload": json.loads(r["payload"]),
                 "result": json.loads(r["result"]) if r["result"] is not None else None}
                for r in rows]

    def get(self, job_id: int) -> dict:
        row = self.ops.execute(
            "SELECT jobs.id, ts, type, payload, status, attempts, run_after, "
            "last_error, lane, result "
            "FROM jobs LEFT JOIN job_results ON job_results.job_id=jobs.id "
            "WHERE jobs.id=?",
            (job_id,),
        ).fetchone()
        if row is None:
            raise NotFoundError(f"job '{job_id}' not found")
        return {
            **dict(row),
            "payload": json.loads(row["payload"]),
            "result": json.loads(row["result"]) if row["result"] is not None else None,
        }

    async def worker(self, stop: asyncio.Event, poll: float = 1.0) -> None:
        # drain until stop is set; an empty queue waits up to poll for stop (immediate wake).
        # Startup first reclaims jobs orphaned in 'running' by a dead worker -- see
        # reclaim_running for why that is provably safe (and why attempts stay put).
        await asyncio.to_thread(self.reclaim_running)
        while not stop.is_set():
            if not await asyncio.to_thread(self.run_once):
                try:
                    await asyncio.wait_for(stop.wait(), timeout=poll)
                except asyncio.TimeoutError:
                    pass
