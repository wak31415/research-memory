"""Artifact/block/category REST routes over one TestClient: artifact and block
reads resolve id-then-slug via MemService, block reads report a complete
locator plus ordinal-neighbor context, and /categories reflects the vault's
category registry (presets, since this vault has no seeded config)."""
import base64
import hashlib

import pytest
from fastapi.testclient import TestClient

from mem.config import DEFAULT_CONFIG_TOML
from mem.server.app import create_app
from mem.service import MemService

ARTS = ("artifacts:\n  - id: fulltext\n    role: full-text\n"
        "    path: _ft/att.txt\n    media_type: text/plain\n"
        "    blocks: _ft/att.blocks.jsonl\n")
SIDE = (b'{"id":"p0","text":"first","section_path":["Methods"],"page":1}\n'
        b'{"id":"p1","text":"middle","section_path":["Methods"],"page":1}\n'
        b'{"id":"p2","text":"last","section_path":["Methods"],"page":1}\n')


@pytest.fixture
def service(tmp_path):
    svc = MemService(tmp_path / "vault", embedder=None)
    yield svc
    svc.close()


@pytest.fixture
def client(service):
    return TestClient(create_app(service))


def _write(vault, rel, data: bytes):
    p = vault.root / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(data)


def _seed(service):
    _write(service.vault, "_ft/att.txt", b"full text\n")
    _write(service.vault, "_ft/att.blocks.jsonl", SIDE)
    service.vault.atomic_write(
        service.vault.root / "papers/att.md",
        f"---\nid: 01A\ncategory: paper\ntitle: Att\ncreated: 2026-07-01T00:00:00Z\n"
        f"updated: 2026-07-01T00:00:00Z\n{ARTS}---\nbody\n")
    service.sync()


def test_read_artifact_happy_and_undeclared_404(client, service):
    _seed(service)
    r = client.get("/entities/01A/artifacts/fulltext")
    assert r.status_code == 200
    data = r.json()
    assert data["text"] == "full text\n" and data["path"] == "_ft/att.txt"
    assert data["media_type"] == "text/plain"
    assert data["revision"] == hashlib.sha256(b"full text\n").hexdigest()
    assert client.get("/entities/01A/artifacts/nope").status_code == 404


def test_link_remote_artifact_and_include_canonical_image(client, service):
    created = service.save(category="paper", title="Report", body="results")
    linked = client.post(f"/entities/{created.id}/artifacts",
                         headers={"If-Match": f'"{created.revision}"'}, json={
                             "id": "evals", "role": "evaluation-gallery", "kind": "directory",
                             "uri": "ssh://gpu/runs/1/evals",
                         })
    assert linked.status_code == 200
    image = client.post(f"/entities/{created.id}/images",
                        headers={"If-Match": f'"{linked.json()["revision"]}"'}, json={
                            "name": "plot.png", "alt": "loss",
                            "content_base64": base64.b64encode(b"PNG").decode(),
                        })
    assert image.status_code == 200
    read = service.read(created.id)
    assert read.frontmatter["artifacts"][0]["uri"] == "ssh://gpu/runs/1/evals"
    assert "![loss](_assets/" in read.body


def test_read_block_context_neighbors_and_complete_locator(client, service):
    _seed(service)
    r = client.get("/entities/01A/artifacts/fulltext/blocks/p1", params={"context": 1})
    assert r.status_code == 200
    data = r.json()
    assert data["block"] == {"block_id": "p1", "text": "middle", "section_path": "Methods",
                             "page": 1, "ordinal": 1}
    assert set(data["locator"]) == {"entity_id", "artifact_id", "artifact_revision",
                                    "blocks_revision", "block_id"}
    assert data["locator"]["block_id"] == "p1" and data["locator"]["entity_id"] == "01A"
    assert [b["block_id"] for b in data["context"]] == ["p0", "p2"]
    assert client.get("/entities/01A/artifacts/fulltext/blocks/nope").status_code == 404


def test_categories_lists_seven_presets_with_trait_values(client):
    r = client.get("/categories")
    assert r.status_code == 200
    by_name = {c["name"]: c for c in r.json()}
    assert set(by_name) == {
        "problem", "bug", "hypothesis", "experiment", "paper", "dataset", "project",
    }
    assert by_name["hypothesis"]["status"] == ["untested", "testing", "supported", "refuted"]
    assert by_name["experiment"]["dated"] is True
    assert by_name["experiment"]["default_status"] == "open"
    assert by_name["project"]["default_status"] == "active"
    assert by_name["paper"]["external"] is True
    assert by_name["problem"]["folder"] == "problems"


def test_categories_reflects_seeded_custom_category(tmp_path):
    root = tmp_path / "vault"
    (root / ".mem").mkdir(parents=True)
    (root / ".mem" / "config.toml").write_text(
        DEFAULT_CONFIG_TOML + '\n[categories.decision]\nstatus = ["proposed", "accepted"]\n')
    svc = MemService(root, embedder=None)
    try:
        by_name = {c["name"]: c
                   for c in TestClient(create_app(svc)).get("/categories").json()}
        assert by_name["decision"]["status"] == ["proposed", "accepted"]  # seeded table
        assert by_name["decision"]["folder"] == "decisions"  # default folder from name
    finally:
        svc.close()


def test_artifacts_routes_require_auth_non_loopback_401(service):
    service.vault.config.server.token = "secret"
    client = TestClient(create_app(service), client=("1.2.3.4", 12345))
    assert client.get("/categories").status_code == 401
