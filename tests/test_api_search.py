"""List/search/relations REST routes over one TestClient: repeatable query params,
a search_log row written per /search call, If-Match discipline on POST /relations,
and traversal depth/rel filters on GET /entities/{id}/relations."""
import pytest
from fastapi.testclient import TestClient

from mem.server.app import create_app
from mem.service import MemService


@pytest.fixture
def service(tmp_path):
    svc = MemService(tmp_path / "vault", embedder=None)
    yield svc
    svc.close()

@pytest.fixture
def client(service):
    return TestClient(create_app(service))

def _create(client, **body):
    return client.post("/entities", json={"category": "paper", "title": "T", "body": "b\n",
                                          **body}).json()

def test_list_filters_category_project_null_inclusion_tag_and_limit(client):
    a = _create(client, title="A", project="proj", tags=["ml", "opt"])
    _create(client, title="B", category="bug")              # no project -> NULL-inclusion
    _create(client, title="C", category="bug", project="other")
    assert {e["title"] for e in client.get("/entities", params={"category": "bug"}).json()} == {"B", "C"}
    assert {e["title"] for e in client.get("/entities", params={"project": "proj"}).json()} == {"A", "B"}
    assert {e["title"] for e in
           client.get("/entities", params={"tag": ["ml", "opt"]}).json()} == {"A"}  # repeatable AND
    assert len(client.get("/entities", params={"limit": 2}).json()) == 2
    assert a["id"]

def test_search_returns_hits_with_complete_locators_and_logs_search_log_row(client, service):
    _create(client, title="Gradient Descent", body="gradient descent optimization\n")
    r = client.get("/search", params={"q": "gradient"})
    assert r.status_code == 200
    hits = r.json()
    assert hits and hits[0]["entity_id"]
    loc = hits[0]["locator"]
    assert set(loc) == {"entity_id", "artifact_id", "artifact_revision", "blocks_revision", "block_id"}
    assert service.ops.execute("SELECT COUNT(*) FROM search_log").fetchone()[0] == 1

def test_search_without_q_is_422(client):
    assert client.get("/search").status_code == 422

def test_relations_link_then_unlink_round_trips_through_traversal(client):
    a = _create(client, title="Source")
    b = _create(client, title="Target")
    r = client.post("/relations", json={"source": a["id"], "target": b["id"], "type": "cites"},
                    headers={"If-Match": f'"{a["revision"]}"'})
    assert r.status_code == 200
    data = r.json()
    assert [(e["target"], e["type"]) for e in
           client.get(f"/entities/{a['id']}/relations").json()] == [(b["id"], "cites")]
    r2 = client.post("/relations", json={"source": a["id"], "target": b["id"],
                                         "type": "cites", "remove": True},
                     headers={"If-Match": f'"{data["revision"]}"'})
    assert r2.status_code == 200
    assert client.get(f"/entities/{a['id']}/relations").json() == []

def test_relations_idempotency_key_replay_and_conflict(client, service):
    a = _create(client, title="Source")
    b = _create(client, title="Target")
    c = _create(client, title="Other")
    hdr = {"If-Match": f'"{a["revision"]}"', "Idempotency-Key": "rk1"}
    body = {"source": a["id"], "target": b["id"], "type": "cites"}
    r1 = client.post("/relations", json=body, headers=hdr)
    r2 = client.post("/relations", json=body, headers=hdr)  # same key + hash -> replay
    assert (r1.status_code, r2.status_code) == (200, 200)
    assert r1.json()["revision"] == r2.json()["revision"]
    n = service.ops.execute("SELECT COUNT(*) FROM oplog WHERE op='entity.link'").fetchone()[0]
    assert n == 1  # replay recorded exactly one link op
    conflict = client.post("/relations", json={**body, "target": c["id"]}, headers=hdr)
    assert conflict.status_code == 409  # same key, different request -> conflict

def test_relations_traversal_unknown_entity_is_404(client):
    assert client.get("/entities/01NONEXISTENT/relations").status_code == 404

def test_relations_stale_if_match_is_412(client):
    a = _create(client, title="Source")
    b = _create(client, title="Target")
    r = client.post("/relations", json={"source": a["id"], "target": b["id"]},
                    headers={"If-Match": '"' + "deadbeef" * 8 + '"'})
    assert r.status_code == 412

def test_relations_missing_if_match_is_428(client):
    a = _create(client, title="Source")
    b = _create(client, title="Target")
    r = client.post("/relations", json={"source": a["id"], "target": b["id"]})
    assert r.status_code == 428
    assert r.json()["detail"] == "If-Match header is required for this operation"

def test_relations_traversal_endpoint_depth_and_rel_filters(client, service):
    a = _create(client, title="A")
    b = _create(client, title="B")
    c = _create(client, title="C")
    service.link(a["id"], b["id"], reltype="cites", if_revision=a["revision"])
    b_after = service.read(b["id"])
    service.link(b["id"], c["id"], reltype="tests", if_revision=b_after.revision)
    depth1 = client.get(f"/entities/{a['id']}/relations", params={"depth": 1}).json()
    assert [(e["target"], e["type"]) for e in depth1] == [(b["id"], "cites")]
    depth2 = client.get(f"/entities/{a['id']}/relations", params={"depth": 2}).json()
    assert {(e["target"], e["type"]) for e in depth2} == {(b["id"], "cites"), (c["id"], "tests")}
    rel_filtered = client.get(f"/entities/{a['id']}/relations", params={"rel": "cites"}).json()
    assert [(e["target"], e["type"]) for e in rel_filtered] == [(b["id"], "cites")]

def test_search_route_requires_auth_non_loopback_401(service):
    service.vault.config.server.token = "secret"
    client = TestClient(create_app(service), client=("1.2.3.4", 12345))
    assert client.get("/search", params={"q": "x"}).status_code == 401
