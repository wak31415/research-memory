import pytest
from pydantic import BaseModel

import mem.service as service_mod
from mem.errors import IdempotencyConflictError
from mem.idempotency import request_hash, run_idempotent
from mem.ops_db import open_ops
from mem.service import MemService


def _throw(msg):  # a fn that raises, to break the derived-index seam mid-commit
    return lambda *a, **k: (_ for _ in ()).throw(RuntimeError(msg))


class R(BaseModel):
    n: int

class Spy:  # a fn() stand-in that counts executions -> replay must not increment calls
    def __init__(self, value: int = 0):
        self.calls, self.value = 0, value

    def __call__(self) -> R:
        self.calls += 1
        return R(n=self.value)

@pytest.fixture
def ops():
    return open_ops(":memory:")

@pytest.fixture
def svc(tmp_path):
    service = MemService(tmp_path / "vault", embedder=None)
    yield service
    service.close()

def _run(ops, fn, key="k", scope="local", req=None):
    return run_idempotent(ops, scope, "save", key, req or {"a": 1}, fn, R)

def test_first_executes_then_retry_replays_without_calling_fn(ops):
    spy = Spy(7)
    assert _run(ops, spy) == (R(n=7), False) and spy.calls == 1
    assert _run(ops, spy) == (R(n=7), True) and spy.calls == 1  # replayed, fn NOT re-run
    row = ops.execute("SELECT state, response FROM idempotency").fetchone()
    assert row["state"] == "completed" and '"n":7' in row["response"]  # response recorded

def test_same_key_different_request_conflicts(ops):
    spy = Spy(1)
    _run(ops, spy, req={"a": 1})
    with pytest.raises(IdempotencyConflictError):
        _run(ops, spy, req={"a": 2})
    assert spy.calls == 1  # the conflicting retry never executed

def test_key_none_bypasses_and_records_nothing(ops):
    spy = Spy(3)
    assert _run(ops, spy, key=None) == (R(n=3), False)
    _run(ops, spy, key=None)
    assert spy.calls == 2  # every keyless call executes
    assert ops.execute("SELECT COUNT(*) FROM idempotency").fetchone()[0] == 0

def test_failed_fn_records_nothing_and_retry_reexecutes(ops):
    hits = {"n": 0}
    def boom() -> R:
        hits["n"] += 1
        raise ValueError("nope")
    with pytest.raises(ValueError):
        _run(ops, boom)
    assert ops.execute("SELECT COUNT(*) FROM idempotency").fetchone()[0] == 0  # no row
    assert _run(ops, Spy(9)) == (R(n=9), False) and hits["n"] == 1  # retry re-executes

def test_scope_isolation_same_key_both_execute(ops):
    a, b = Spy(1), Spy(2)
    _run(ops, a, scope="local")
    _run(ops, b, scope="other")
    assert a.calls == 1 and b.calls == 1
    assert ops.execute("SELECT COUNT(*) FROM idempotency").fetchone()[0] == 2

def test_in_progress_row_is_reexecuted_and_completed(ops):
    rhash = request_hash("save", {"a": 1})  # a crashed prior attempt: in-progress row
    ops.execute("INSERT INTO idempotency (scope, op, key, request_hash, state, ts) "
                "VALUES ('local', 'save', 'k', ?, 'in-progress', 't')", (rhash,))
    ops.commit()
    assert _run(ops, Spy(5)) == (R(n=5), False)
    assert ops.execute("SELECT state FROM idempotency WHERE key='k'").fetchone()[0] == "completed"

def test_request_hash_is_key_order_independent_and_unicode_stable():
    assert request_hash("save", {"a": 1, "b": 2}) == request_hash("save", {"b": 2, "a": 1})
    assert request_hash("save", {"x": "café"}) == request_hash("save", {"x": "café"})
    assert request_hash("save", {"a": 1}) != request_hash("edit", {"a": 1})  # op is hashed
    assert request_hash("save", {"x": "café"}) != request_hash("save", {"x": "cafe"})

def test_service_save_retry_is_idempotent_with_no_duplicate_op(svc):
    r1 = svc.save(category="paper", title="X", body="b", idempotency_key="key1")
    r2 = svc.save(category="paper", title="X", body="b", idempotency_key="key1")
    assert r2 == r1  # replayed identical result
    assert len(list(svc.vault.root.rglob("*.md"))) == 1  # only one file written
    applied = svc.ops.execute("SELECT COUNT(*) FROM oplog WHERE state='applied'").fetchone()[0]
    assert applied == 1  # retry emitted no second op

def test_service_save_same_key_different_body_conflicts(svc):
    svc.save(category="paper", title="X", body="b", idempotency_key="k")
    with pytest.raises(IdempotencyConflictError):
        svc.save(category="paper", title="Y", body="b", idempotency_key="k")


def test_create_idempotent_through_index_failure_replays_same_id(svc, monkeypatch):  # C1(a)
    monkeypatch.setattr(service_mod, "index_entity", _throw("index leg failed"))
    r1 = svc.save(category="paper", title="X", body="b\n", idempotency_key="ck")  # index fails; save OK
    monkeypatch.undo()
    r2 = svc.save(category="paper", title="X", body="b\n", idempotency_key="ck")  # replays, no re-exec
    assert r2 == r1  # SAME id/slug/revision/path
    assert len(list(svc.vault.root.rglob("*.md"))) == 1  # exactly one file on disk
    applied = svc.ops.execute("SELECT COUNT(*) FROM oplog WHERE state='applied'").fetchone()[0]
    assert applied == 1  # one applied op; the retry emitted none


def test_append_idempotent_through_index_failure_appends_once(svc, monkeypatch):  # C1(b)
    c = svc.save(category="paper", title="Log", body="line1\n")
    monkeypatch.setattr(service_mod, "index_entity", _throw("index leg failed"))
    a1 = svc.save(id=c.id, append=True, body="line2\n", idempotency_key="ak")  # index fails; append OK
    monkeypatch.undo()
    a2 = svc.save(id=c.id, append=True, body="line2\n", idempotency_key="ak")  # replays, no second append
    assert a2 == a1 and svc.read(c.id).body == "line1\nline2\n"  # exactly one appended line


def test_file_write_failure_raises_and_same_key_reexecutes(svc, monkeypatch):  # C1(c)
    monkeypatch.setattr(svc.vault, "atomic_write", _throw("disk full"))
    with pytest.raises(RuntimeError):
        svc.save(category="paper", title="X", body="b\n", idempotency_key="ck")
    assert svc.ops.execute("SELECT COUNT(*) FROM idempotency").fetchone()[0] == 0  # no stale row
    monkeypatch.undo()
    r = svc.save(category="paper", title="X", body="b\n", idempotency_key="ck")  # RE-executes, not replay
    assert r.created is True and len(list(svc.vault.root.rglob("*.md"))) == 1
