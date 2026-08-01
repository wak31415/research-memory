"""EventBus unit tests + service write-path integration (spec §10): handlers
run in registration order, failures are caught and logged (never crash the
write path), and every mutating verb emits the right fact at the right point
in ``_commit``'s op-applied -> event -> index ordering."""
import json

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

from mem.cli.main import app
from mem.events import EventBus
from mem.ops_db import open_ops
from mem.server.app import create_app
from mem.service import MemService

runner = CliRunner()

@pytest.fixture
def ops_conn():
    return open_ops(":memory:")

@pytest.fixture
def svc(tmp_path):
    service = MemService(tmp_path / "vault", embedder=None)
    yield service
    service.close()

def _rows(conn, name):
    return conn.execute("SELECT * FROM events WHERE name = ?", (name,)).fetchall()

def test_emit_runs_handlers_in_order_logs_ok_and_error_and_none_for_no_handlers(ops_conn):
    bus = EventBus(ops_conn)
    calls = []
    bus.register("e", lambda p: calls.append("first"), "first")
    bus.register("e", lambda p: (_ for _ in ()).throw(RuntimeError("boom")), "bad")
    bus.register("e", lambda p: calls.append("third"), "third")
    bus.emit("e", {"x": 1})  # must not raise despite the middle handler failing
    assert calls == ["first", "third"]  # order preserved; a failure doesn't skip later handlers
    outcomes = {r["handler"]: r["outcome"] for r in _rows(ops_conn, "e")}
    assert outcomes["first"] == outcomes["third"] == "ok"
    assert "error" in outcomes["bad"] and "boom" in outcomes["bad"]
    assert all(json.loads(r["payload"]) == {"x": 1} for r in _rows(ops_conn, "e"))

    bus.emit("nobody.listens", {"a": 1})  # no handlers -> exactly one row, handler/outcome None
    lone = _rows(ops_conn, "nobody.listens")
    assert len(lone) == 1 and lone[0]["handler"] is None and lone[0]["outcome"] is None

def test_failing_handler_does_not_crash_the_write_path(svc):
    svc.events.register("entity.saved", lambda p: (_ for _ in ()).throw(RuntimeError("nope")))
    r = svc.save(category="paper", title="Still Saved")  # must not raise
    assert r.created is True
    row = svc.ops.execute(
        "SELECT outcome FROM events WHERE name='entity.saved' ORDER BY id DESC LIMIT 1").fetchone()
    assert "error" in row["outcome"] and "nope" in row["outcome"]

def test_write_path_event_handler_writing_synchronously_is_refused_not_deadlocked(svc):
    """A handler that writes synchronously inside a write-path event would re-enter the
    non-reentrant single-writer lock and deadlock. The guard refuses it with a clear
    error (containment logs it as the handler outcome); the original write still lands
    and the service stays usable, with the nested write never landing."""
    svc.events.register(  # ctx.entities.save is service.save -- a synchronous write
        "entity.saved", lambda p: svc.save(category="paper", title="Nested"))
    r = svc.save(category="paper", title="Original")  # must not deadlock
    assert r.created is True  # the original save still succeeded
    row = svc.ops.execute(
        "SELECT outcome FROM events WHERE name='entity.saved' ORDER BY id DESC LIMIT 1").fetchone()
    assert "must not write synchronously" in row["outcome"]
    after = svc.save(category="paper", title="After")  # service still usable afterward
    assert after.created is True
    assert len(svc.list(category="paper")) == 2  # only the two top-level saves landed


def test_create_emits_entity_saved_with_correct_payload(svc):
    r = svc.save(category="paper", title="T", actor="agent:x")
    rows = _rows(svc.ops, "entity.saved")
    assert len(rows) == 1
    assert json.loads(rows[0]["payload"]) == {"id": r.id, "slug": r.slug, "category": "paper",
                                              "revision": r.revision, "created": True,
                                              "actor": "agent:x"}

@pytest.mark.parametrize("verb", ["replace", "append", "edit", "link"])
def test_mutating_verbs_emit_entity_saved_with_created_false(svc, verb):
    c = svc.save(category="paper", title="T", body="orig\n")
    other = svc.save(category="paper", title="Other")
    before = len(_rows(svc.ops, "entity.saved"))
    if verb == "replace":
        svc.save(id=c.id, if_revision=c.revision, title="T2")
    elif verb == "append":
        svc.save(id=c.id, append=True, body="more\n")
    elif verb == "edit":
        svc.edit(c.id, "orig", "changed", if_revision=c.revision)
    else:
        svc.link(c.id, other.id, if_revision=c.revision)
    rows = svc.ops.execute("SELECT * FROM events WHERE name='entity.saved' ORDER BY id").fetchall()
    assert len(rows) == before + 1
    payload = json.loads(rows[-1]["payload"])
    assert payload["id"] == c.id and payload["slug"] == c.slug and payload["created"] is False

def test_forget_emits_entity_deleted_and_not_entity_saved(svc):
    c = svc.save(category="paper", title="Gone", actor="agent:y")
    svc.forget(c.id, if_revision=c.revision, actor="agent:y")
    assert len(_rows(svc.ops, "entity.saved")) == 1  # only the create
    deleted = _rows(svc.ops, "entity.deleted")
    assert len(deleted) == 1
    assert json.loads(deleted[0]["payload"]) == {"id": c.id, "slug": c.slug, "actor": "agent:y"}

def test_idempotent_replay_does_not_re_emit(svc):
    c = svc.save(category="paper", title="Once", idempotency_key="k1")
    n = len(_rows(svc.ops, "entity.saved"))
    replay = svc.save(category="paper", title="Once", idempotency_key="k1")  # same key -> replayed
    assert replay.id == c.id and len(_rows(svc.ops, "entity.saved")) == n

def test_admin_events_route_returns_recent_rows_most_recent_first(svc):
    svc.save(category="paper", title="A")
    svc.save(category="paper", title="B")
    resp = TestClient(create_app(svc)).get("/admin/events", params={"limit": 1})
    assert resp.status_code == 200
    data = resp.json()
    assert len(data) == 1 and data[0]["name"] == "entity.saved" and data[0]["payload"]["slug"] == "b"

def test_cli_events_list_returns_rows(tmp_path, cli_transport):
    svc = MemService(tmp_path / "vault", embedder=None)
    cli_transport(svc)
    svc.save(category="paper", title="A")
    result = runner.invoke(app, ["--json", "events", "list", "--limit", "5"])
    assert result.exit_code == 0
    data = json.loads(result.output)
    assert len(data) == 1 and data[0]["name"] == "entity.saved"
    svc.close()
