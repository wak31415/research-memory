"""EventBus (spec §10): plugins register handlers per event name; the service
calls them directly on emit, in order, logging each outcome to ops.db's
``events`` table. A handler that raises is caught + logged, never crashing
the write path; no handlers still logs one row (handler=None, outcome=None)."""
import json
import logging
from collections.abc import Callable

from mem.ops_db import log_event

logger = logging.getLogger(__name__)


class EventBus:
    def __init__(self, ops_conn):
        self.ops = ops_conn
        self._handlers: dict[str, list[tuple[str, Callable[[dict], None]]]] = {}

    def register(self, name: str, handler: Callable[[dict], None],
                handler_name: str | None = None) -> None:
        label = handler_name or getattr(handler, "__name__", "handler")
        self._handlers.setdefault(name, []).append((label, handler))

    def emit(self, name: str, payload: dict) -> None:
        handlers = self._handlers.get(name, [])
        if not handlers:
            log_event(self.ops, name, payload, handler=None, outcome=None)
            return
        for label, handler in handlers:
            try:
                handler(payload)
                outcome = "ok"
            except Exception as exc:
                outcome = f"error: {exc}"
                logger.warning("event handler %r for %r failed", label, name, exc_info=True)
            log_event(self.ops, name, payload, handler=label, outcome=outcome)

    def recent(self, limit: int = 50) -> list[dict]:
        rows = self.ops.execute(
            "SELECT id, ts, name, payload, handler, outcome FROM events "
            "ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
        return [{**dict(r), "payload": json.loads(r["payload"])} for r in rows]
