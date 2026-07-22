import json

import pytest

import mem.service as service_mod
from mem.entity import entity_from_document
from mem.errors import MemError
from mem.frontmatter import parse_document
from mem.index_db import get_entity
from mem.ops_db import get_head
from mem.service import MemService
from mem.sync import sync_vault


@pytest.fixture
def svc(tmp_path):
    s = MemService(tmp_path / "vault", embedder=None)
    yield s
    s.close()


def _entity(svc, path):
    return entity_from_document(parse_document((svc.vault.root / path).read_text()))


def _throw(msg):  # a lambda body that raises, to break a write seam mid-flight
    return lambda *a, **k: (_ for _ in ()).throw(RuntimeError(msg))


def test_record_op_detail_carries_path_and_slug(svc):  # folded #1
    c = svc.save(category="paper", title="Locatable", body="b\n")
    detail = json.loads(svc.ops.execute("SELECT detail FROM oplog").fetchone()["detail"])
    assert detail == {"path": c.path, "slug": c.slug}


def test_index_failure_after_write_stays_applied_and_next_sync_heals(svc, monkeypatch):  # folded #2
    monkeypatch.setattr(service_mod, "index_entity", _throw("index leg failed"))
    with pytest.raises(RuntimeError):
        svc.save(category="paper", title="Derived Fail", body="b\n")
    monkeypatch.undo()
    op = svc.ops.execute("SELECT * FROM oplog").fetchone()
    assert op["state"] == "applied"  # file + head landed; derived-only failure stays applied
    assert get_head(svc.ops, op["entity_id"])["revision"] == op["after_revision"]
    assert get_entity(svc.index, op["entity_id"]) is None  # index empty
    sync_vault(svc.vault, svc.index)  # a rescan reindexes the orphaned file
    assert get_entity(svc.index, op["entity_id"]).id == op["entity_id"]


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
