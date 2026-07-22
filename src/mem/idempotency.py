"""Idempotent mutation replay (spec §6): a mutating verb wraps its operation in
``run_idempotent``, which records the canonical request hash + serialized response
in ops.db so an identical retry replays it without re-running (no duplicate
ops/events). Same key + different hash is a conflict; a crashed in-progress attempt
re-executes (single-process v1, the single-writer lock serializes live requests).
"""
import hashlib
import json
from collections.abc import Callable
from datetime import UTC, datetime

from pydantic import BaseModel

from mem.entity import format_ts
from mem.errors import IdempotencyConflictError


def request_hash(op: str, request: dict) -> str:
    """SHA-256 over canonical JSON (sorted keys, exact unicode) of op + request."""
    canonical = json.dumps({"op": op, "request": request}, sort_keys=True,
                           ensure_ascii=False, separators=(",", ":"))
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def run_idempotent(conn, scope: str, op: str, key: str | None, request: dict,
                   fn: Callable[[], BaseModel], model: type[BaseModel],
                   ) -> tuple[BaseModel, bool]:
    """Run ``fn`` once under an idempotency key, returning ``(result, replayed)``.
    ``key`` None bypasses; a completed row with the same hash replays its stored
    response revalidated into ``model`` (no ``fn`` call); a different hash conflicts;
    an in-progress row (a crashed prior attempt) re-executes."""
    if key is None:
        return fn(), False
    rhash = request_hash(op, request)
    row = conn.execute(
        "SELECT request_hash, state, response FROM idempotency "
        "WHERE scope=? AND op=? AND key=?", (scope, op, key)).fetchone()
    if row is not None:
        if row["request_hash"] != rhash:
            raise IdempotencyConflictError(scope, op, key)
        if row["state"] == "completed":
            return model.model_validate_json(row["response"]), True
        # in-progress: a crashed prior attempt -- fall through and re-execute.
    else:
        conn.execute(
            "INSERT INTO idempotency (scope, op, key, request_hash, state, ts) "
            "VALUES (?, ?, ?, ?, 'in-progress', ?)",
            (scope, op, key, rhash, format_ts(datetime.now(UTC))))
        conn.commit()
    try:
        result = fn()
    except Exception:
        conn.execute("DELETE FROM idempotency WHERE scope=? AND op=? AND key=?",
                     (scope, op, key))  # a failed op is not a recorded response
        conn.commit()
        raise
    conn.execute(
        "UPDATE idempotency SET state='completed', response=?, ts=? "
        "WHERE scope=? AND op=? AND key=?",
        (result.model_dump_json(), format_ts(datetime.now(UTC)), scope, op, key))
    conn.commit()
    return result, False
