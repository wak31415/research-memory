import json

import pytest

import mem.reconcile as reconcile_mod
import mem.service as service_mod
from mem.entity import entity_from_document
from mem.errors import MemError, NotFoundError
from mem.frontmatter import parse_document
from mem.index_db import get_entity
from mem.ops_db import get_head, open_ops, record_op, set_head
from mem.reconcile import ReconcileReport, heal_pending
from mem.revision import compute_revision
from mem.service import MemService
from mem.storage import StoredContent
from mem.sync import sync_vault


@pytest.fixture
def ops_conn():
    return open_ops(":memory:")


@pytest.fixture
def svc(tmp_path):
    s = MemService(tmp_path / "vault", embedder=None)
    yield s
    s.close()


def _entity(svc, path):
    return entity_from_document(parse_document((svc.vault.root / path).read_text()))


def _throw(msg):  # a lambda body that raises, to break a write seam mid-flight
    return lambda *a, **k: (_ for _ in ()).throw(RuntimeError(msg))


def we(vault, rel, *, id="01A", body="body\n"):
    text = (f"---\nid: {id}\ncategory: paper\ntitle: T\n"
            f"created: 2026-07-01T00:00:00Z\nupdated: 2026-07-01T00:00:00Z\n---\n{body}")
    vault.atomic_write(vault.root / rel, text)
    return compute_revision(text)


def _pending(ops_conn, op, id, *, before=None, after, rel):
    return record_op(ops_conn, actor="user", op=op, entity_id=id, before_revision=before,
                     after_revision=after, detail={"path": rel, "slug": id})


def test_heal_completes_when_file_at_after_revision(vault, index_conn, ops_conn):
    rev = we(vault, "papers/a.md")
    op = _pending(ops_conn, "entity.create", "01A", after=rev, rel="papers/a.md")
    r = heal_pending(vault, index_conn, ops_conn)
    assert r.completed == [op] and r.failed == [] and get_head(ops_conn, "01A")["revision"] == rev == get_entity(index_conn, "01A").revision
    assert heal_pending(vault, index_conn, ops_conn) == ReconcileReport()  # idempotent


class ExternalBackend:
    def __init__(self, values):
        self.values = values

    def read(self, ref):
        try:
            revision, content = self.values[ref]
        except KeyError as exc:
            raise NotFoundError(ref) from exc
        return StoredContent(ref, revision, content)


def test_heal_external_create_adopts_canonical_revision(vault, index_conn, ops_conn):
    text = ("---\nid: 01A\ncategory: paper\ntitle: T\n"
            "created: 2026-07-01T00:00:00Z\nupdated: 2026-07-01T00:00:00Z\n"
            "---\nCanonical remote body.\n")
    backend = ExternalBackend({"remote/page": ("opaque-canonical-revision", text)})
    op = _pending(
        ops_conn, "entity.create", "01A", after="predicted-local-hash", rel="remote/page")

    report = heal_pending(vault, index_conn, ops_conn, backend)

    assert report.completed == [op]
    assert get_head(ops_conn, "01A")["revision"] == "opaque-canonical-revision"
    assert get_entity(index_conn, "01A").revision == "opaque-canonical-revision"
    stored_op = ops_conn.execute("SELECT * FROM oplog WHERE id = ?", (op,)).fetchone()
    assert stored_op["state"] == "applied"
    assert stored_op["after_revision"] == "opaque-canonical-revision"


def test_heal_completed_external_delete(vault, index_conn, ops_conn):
    before = we(vault, "papers/a.md")
    sync_vault(vault, index_conn)
    set_head(ops_conn, "01A", "remote/page", before)
    op = _pending(
        ops_conn, "entity.forget", "01A", before=before, after=None, rel="remote/page")

    report = heal_pending(vault, index_conn, ops_conn, ExternalBackend({}))

    assert report.completed == [op]
    assert get_head(ops_conn, "01A") is None
    assert get_entity(index_conn, "01A") is None


def test_heal_fails_writes_that_never_landed(vault, index_conn, ops_conn):
    before = we(vault, "papers/a.md", body="orig\n")  # replace crashed before the file wrote
    op1 = _pending(ops_conn, "entity.replace", "01A", before=before, after="de" * 32, rel="papers/a.md")
    op2 = _pending(ops_conn, "entity.create", "01B", after="ff" * 32, rel="papers/gone.md")  # absent
    snap = (vault.root / "papers/a.md").read_bytes()
    report = heal_pending(vault, index_conn, ops_conn)
    assert set(report.failed) == {op1, op2} and report.completed == [] and (vault.root / "papers/a.md").read_bytes() == snap and get_head(ops_conn, "01B") is None and get_entity(index_conn, "01B") is None


def test_heal_absorbs_a_raced_third_revision_and_a_deleted_file(vault, index_conn, ops_conn):
    b1 = we(vault, "papers/a.md", body="orig\n")
    op1 = _pending(ops_conn, "entity.replace", "01A", before=b1, after="ab" * 32, rel="papers/a.md")
    raced = we(vault, "papers/a.md", body="raced\n")  # (a) a human wrote a third revision
    b2 = we(vault, "papers/b.md", id="01B", body="x\n")
    op2 = _pending(ops_conn, "entity.replace", "01B", before=b2, after="cd" * 32, rel="papers/b.md")
    set_head(ops_conn, "01B", "papers/b.md", b2)
    (vault.root / "papers/b.md").unlink()  # (b) file vanished before restart
    report = heal_pending(vault, index_conn, ops_conn)  # must not raise on either
    assert set(report.failed) == {op1, op2} and set(report.external) == {"papers/a.md", "papers/b.md"}
    assert get_head(ops_conn, "01A")["revision"] == raced and get_head(ops_conn, "01B") is None
    ext = {r["entity_id"]: r for r in ops_conn.execute("SELECT * FROM oplog WHERE op='entity.external-change'")}
    assert ext["01A"]["after_revision"] == raced and ext["01B"]["after_revision"] is None and all(e["state"] == "applied" for e in ext.values())
    assert heal_pending(vault, index_conn, ops_conn) == ReconcileReport()  # idempotent


def test_sync_absorbs_external_edit(svc):
    c = svc.save(category="paper", title="P", body="orig\n")
    path = svc.vault.root / c.path
    edited = path.read_text().replace("orig", "hand edit")
    path.write_text(edited)
    _, external = svc.sync()
    op = svc.ops.execute("SELECT * FROM oplog WHERE op='entity.external-change'").fetchone()
    assert external == [c.path] and op["state"] == "applied" and op["actor"] == "external" and op["before_revision"] == c.revision and op["after_revision"] == compute_revision(edited) == get_head(svc.ops, c.id)["revision"]


def test_sync_absorbs_external_delete_and_leaves_own_writes_alone(svc):
    c = svc.save(category="paper", title="P", body="b\n")
    assert svc.sync()[1] == []  # our own write already advanced head+index -> no external churn
    (svc.vault.root / c.path).unlink()
    report, external = svc.sync()
    op = svc.ops.execute("SELECT * FROM oplog WHERE op='entity.external-change'").fetchone()
    assert report.removed == [c.id] and external == [c.path] and get_head(svc.ops, c.id) is None and op["before_revision"] == c.revision and op["after_revision"] is None


def test_record_op_detail_carries_path_and_slug(svc):  # folded #1
    c = svc.save(category="paper", title="Locatable", body="b\n")
    detail = json.loads(svc.ops.execute("SELECT detail FROM oplog").fetchone()["detail"])
    assert detail == {"path": c.path, "slug": c.slug}


def test_index_failure_after_write_returns_success_and_next_sync_heals(svc, monkeypatch):  # C1/folded #2
    monkeypatch.setattr(service_mod, "index_entity", _throw("index leg failed"))
    r = svc.save(category="paper", title="Derived Fail", body="b\n")  # derived-only failure IS a success
    monkeypatch.undo()
    op = svc.ops.execute("SELECT * FROM oplog").fetchone()
    assert op["state"] == "applied"  # file + head landed; derived-only failure stays applied
    assert get_head(svc.ops, op["entity_id"])["revision"] == op["after_revision"] == r.revision
    assert get_entity(svc.index, op["entity_id"]) is None  # index empty
    svc.sync()
    assert get_entity(svc.index, op["entity_id"]).id == op["entity_id"] == r.id  # sync heals the index


def test_heal_completed_branch_contains_index_failure(vault, index_conn, ops_conn, monkeypatch):  # I2
    rev = we(vault, "papers/a.md")  # write landed at after_revision -> heal's completed branch
    op = _pending(ops_conn, "entity.create", "01A", after=rev, rel="papers/a.md")
    monkeypatch.setattr(reconcile_mod, "index_entity", _throw("heal index fail"))
    report = heal_pending(vault, index_conn, ops_conn)  # __init__ calls this; MUST NOT raise
    assert report.completed == [] and report.errors == ["papers/a.md: heal index fail"]
    assert ops_conn.execute("SELECT state FROM oplog WHERE id=?", (op,)).fetchone()[0] == "applied"
    assert get_entity(index_conn, "01A") is None  # index empty; failure contained
    monkeypatch.undo()
    sync_vault(vault, index_conn)  # next sync indexes the landed-but-unindexed file
    assert get_entity(index_conn, "01A").id == "01A"


def test_replace_explicit_clear_of_required_title_raises_before_write(svc):  # folded #3
    c = svc.save(category="paper", title="Keep", body="b\n")
    snap = (svc.vault.root / c.path).read_bytes()
    n = svc.ops.execute("SELECT COUNT(*) FROM oplog").fetchone()[0]
    with pytest.raises(MemError, match="title"):
        svc.save(id=c.id, if_revision=c.revision, title=None, body="b\n")
    assert (svc.vault.root / c.path).read_bytes() == snap  # nothing written
    assert svc.ops.execute("SELECT COUNT(*) FROM oplog").fetchone()[0] == n  # no op recorded


def test_replace_clears_optional_fields_cleanly(svc):  # folded #3
    c = svc.save(category="problem", title="P", body="b\n", project="thesis", tags=["x"], status="open")
    r = svc.save(id=c.id, if_revision=c.revision, title="P", project=None, tags=[], status=None, body="b\n")
    ent = _entity(svc, r.path)
    assert ent.project is None and ent.tags == [] and ent.status is None
    assert get_entity(svc.index, c.id).revision == r.revision == get_head(svc.ops, c.id)["revision"]


def test_service_restart_auto_heals_pending_write(tmp_path, monkeypatch):
    root = tmp_path / "vault"
    svc = MemService(root, embedder=None)
    monkeypatch.setattr(service_mod, "mark_op", _throw("crash after write"))
    with pytest.raises(RuntimeError):
        svc.save(category="paper", title="Crashed", body="b\n")  # file lands, op left pending
    monkeypatch.undo()
    svc.close()
    svc2 = MemService(root, embedder=None)  # __init__ runs heal_pending
    op = svc2.ops.execute("SELECT * FROM oplog").fetchone()
    assert op["state"] == "applied" and get_head(svc2.ops, op["entity_id"])["revision"] == op["after_revision"] and get_entity(svc2.index, op["entity_id"]).id == op["entity_id"]
    svc2.close()
