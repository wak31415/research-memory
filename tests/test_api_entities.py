"""Entities REST routes over one TestClient: conditional writes (If-Match -> if_revision,
428 when required-but-missing), quoted ETags, idempotency, and error-status mapping."""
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
    return client.post("/entities", json={"category": "paper", "title": "T", "body": "b\n", **body})

def test_create_returns_201_etag_matches_revision_and_file_exists(client, service):
    r = _create(client)
    data = r.json()
    assert r.status_code == 201 and data["created"] is True
    assert r.headers["etag"] == f'"{data["revision"]}"'  # quoted revision
    assert (service.vault.root / data["path"]).exists()

def test_replace_stale_if_match_412_and_file_untouched(client, service):
    data = _create(client).json()
    path = service.vault.root / data["path"]
    snapshot = path.read_bytes()
    r = client.post("/entities", json={"id": data["id"], "body": "new\n"},
                    headers={"If-Match": '"' + "deadbeef" * 8 + '"'})
    assert r.status_code == 412
    assert path.read_bytes() == snapshot  # nothing written

def test_printed_revision_prefix_round_trips_through_if_match(client):
    data = _create(client, body="a\n").json()
    short = data["revision"][:12]  # exactly what save/read print
    patched = client.patch(f"/entities/{data['id']}", json={"old_string": "a", "new_string": "z"},
                           headers={"If-Match": f'"{short}"'})
    assert patched.status_code == 200
    gone = client.delete(f"/entities/{data['id']}",
                         headers={"If-Match": f'"{patched.json()["revision"][:12]}"'})
    assert gone.status_code == 200 and gone.json()["deleted"] is True

def test_if_match_prefix_under_the_minimum_is_412_and_names_the_minimum(client, service):
    data = _create(client, body="a\n").json()
    snapshot = (service.vault.root / data["path"]).read_bytes()
    r = client.delete(f"/entities/{data['id']}",
                      headers={"If-Match": f'"{data["revision"][:4]}"'})
    assert r.status_code == 412 and "too short" in r.json()["detail"] and "12" in r.json()["detail"]
    assert (service.vault.root / data["path"]).read_bytes() == snapshot  # nothing deleted

def test_conditional_writes_require_if_match_428(client):
    eid = _create(client, body="a\n").json()["id"]
    replace = client.post("/entities", json={"id": eid, "body": "new\n"})
    patch = client.patch(f"/entities/{eid}", json={"old_string": "a", "new_string": "z"})
    delete = client.delete(f"/entities/{eid}")
    for r in (replace, patch, delete):  # replace/PATCH/DELETE all require If-Match
        assert r.status_code == 428
        assert r.json()["detail"] == "If-Match header is required for this operation"

def test_append_twice_without_if_match_concatenates(client):
    data = _create(client, body="line1\n").json()
    r1 = client.post("/entities", json={"id": data["id"], "append": True, "body": "line2\n"})
    r2 = client.post("/entities", json={"id": data["id"], "append": True, "body": "line3\n"})
    assert (r1.status_code, r2.status_code) == (200, 200)
    assert client.get(f"/entities/{data['id']}").json()["body"] == "line1\nline2\nline3\n"

def test_replace_keeps_omitted_metadata_and_explicit_null_clears(client):
    data = _create(client, project="thesis", tags=["keep"]).json()
    r1 = client.post("/entities", json={"id": data["id"], "body": "b2\n"},
                     headers={"If-Match": f'"{data["revision"]}"'})
    kept = client.get(f"/entities/{data['id']}").json()
    assert kept["project"] == "thesis" and kept["tags"] == ["keep"]  # omitted -> kept
    client.post("/entities", json={"id": data["id"], "project": None, "body": "b3\n"},
                headers={"If-Match": f'"{r1.json()["revision"]}"'})
    assert client.get(f"/entities/{data['id']}").json()["project"] is None  # null -> cleared

def test_replace_metadata_only_keeps_body_and_explicit_empty_clears(client):
    data = _create(client, body="keep\n", project="thesis").json()
    r1 = client.post("/entities", json={"id": data["id"], "project": "renamed"},
                     headers={"If-Match": f'"{data["revision"]}"'})  # no body sent
    assert r1.status_code == 200
    kept = client.get(f"/entities/{data['id']}").json()
    assert kept["body"] == "keep\n" and kept["project"] == "renamed"  # omitted body kept
    client.post("/entities", json={"id": data["id"], "body": ""},
                headers={"If-Match": f'"{r1.json()["revision"]}"'})
    assert client.get(f"/entities/{data['id']}").json()["body"] == ""  # explicit "" clears

def test_experiment_projects_and_planning_fields_round_trip(client):
    for key in ("alpha", "beta"):
        r = client.post("/entities", json={
            "category": "project", "title": key.title(), "project_key": key,
        })
        assert r.status_code == 201
    made = client.post("/entities", json={
        "category": "experiment", "title": "Sweep", "projects": ["alpha", "beta"],
        "outcome": "promising", "estimated_gpu_hours": 12.5,
        "estimated_impact": "high",
    })
    assert made.status_code == 201
    got = client.get(f"/entities/{made.json()['id']}").json()
    assert got["projects"] == ["alpha", "beta"] and got["status"] == "open"
    assert (got["outcome"], got["estimated_gpu_hours"], got["estimated_impact"]) == (
        "promising", 12.5, "high",
    )

def test_append_without_body_is_400(client):
    data = _create(client, body="line1\n").json()
    r = client.post("/entities", json={"id": data["id"], "append": True})  # append needs a body
    assert r.status_code == 400

def test_patch_happy_returns_200_with_new_revision_etag(client):
    data = _create(client, body="alpha beta\n").json()
    r = client.patch(f"/entities/{data['id']}", json={"old_string": "alpha", "new_string": "gamma"},
                     headers={"If-Match": f'"{data["revision"]}"'})
    assert r.status_code == 200
    new_rev = r.json()["revision"]
    assert new_rev != data["revision"] and r.headers["etag"] == f'"{new_rev}"'

@pytest.mark.parametrize("body,old,fragment", [
    ("alpha\n", "missing", "did not appear verbatim"),   # zero-match
    ("dup dup\n", "dup", "Multiple occurrences"),         # multi-match
])
def test_patch_edit_match_errors_are_422(client, body, old, fragment):
    data = _create(client, body=body).json()
    r = client.patch(f"/entities/{data['id']}", json={"old_string": old, "new_string": "z"},
                     headers={"If-Match": f'"{data["revision"]}"'})
    assert r.status_code == 422 and fragment in r.json()["detail"]

def test_delete_with_if_match_then_get_404(client):
    data = _create(client).json()
    r = client.delete(f"/entities/{data['id']}", headers={"If-Match": f'"{data["revision"]}"'})
    assert r.status_code == 200
    assert r.json() == {"id": data["id"], "slug": data["slug"], "deleted": True}
    assert client.get(f"/entities/{data['id']}").status_code == 404

def test_get_with_links_returns_edges(client, service):
    a = _create(client, title="Source").json()
    b = _create(client, title="Target").json()
    service.link(a["id"], b["id"], reltype="cites", if_revision=a["revision"])
    r = client.get(f"/entities/{a['id']}", params={"with_links": "true"})
    assert r.status_code == 200
    assert [(e["target"], e["type"]) for e in r.json()["links"]] == [(b["id"], "cites")]

def test_idempotency_key_create_retry_same_id_one_file(client, service):
    body = {"category": "paper", "title": "Once", "body": "b\n"}
    r1 = client.post("/entities", json=body, headers={"Idempotency-Key": "k1"})
    r2 = client.post("/entities", json=body, headers={"Idempotency-Key": "k1"})
    assert r1.json()["id"] == r2.json()["id"]
    assert len(list(service.vault.root.rglob("*.md"))) == 1  # written exactly once

def test_idempotency_key_conflict_is_409(client):
    hdr = {"Idempotency-Key": "k2"}
    client.post("/entities", json={"category": "paper", "title": "A"}, headers=hdr)
    r = client.post("/entities", json={"category": "paper", "title": "B"}, headers=hdr)
    assert r.status_code == 409

def test_unknown_category_create_is_400_with_did_you_mean(client):
    r = client.post("/entities", json={"category": "problm", "title": "X"})
    assert r.status_code == 400 and "Did you mean 'problem'?" in r.json()["detail"]

def test_create_with_fields_writes_namespaced_block(client, service):
    r = client.post("/entities", json={"category": "paper", "title": "Z",
                                       "fields": {"zotero": {"key": "ABCD1234"}}})
    assert r.status_code == 201
    text = (service.vault.root / r.json()["path"]).read_text()
    assert "zotero:" in text and "ABCD1234" in text  # fields -> set_fields reached the file

def test_zotero_consumer_replace_keeps_body_and_lands_and_deletes_table(client):
    data = _create(client, body="keep\n").json()  # mem-zotero: create a paper, then attach a key
    assert client.post("/entities", json={"id": data["id"],
        "fields": {"zotero": {"key": "ABCD1234"}}}).status_code == 428  # existing needs If-Match
    r1 = client.post("/entities", json={"id": data["id"],  # no body sent -> body kept
                                        "fields": {"zotero": {"key": "ABCD1234"}}},
                     headers={"If-Match": f'"{data["revision"]}"'})
    assert r1.status_code == 200
    got = client.get(f"/entities/{data['id']}").json()  # body preserved + namespaced block landed
    assert got["body"] == "keep\n" and got["frontmatter"]["zotero"] == {"key": "ABCD1234"}
    r2 = client.post("/entities", json={"id": data["id"], "fields": {"zotero": None}},
                     headers={"If-Match": f'"{r1.json()["revision"]}"'})  # null deletes the table
    assert r2.status_code == 200
    assert "zotero" not in client.get(f"/entities/{data['id']}").json()["frontmatter"]
