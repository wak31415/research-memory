"""Opt-in live smoke test. Never logs secrets or archives pre-existing objects."""
import base64
import os
import time
import uuid
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from dotenv import dotenv_values
from mem.embed.fake import FakeEmbedder
from mem.errors import NotFoundError
from mem.service import MemService
from mem.vault import Vault

from mem_notion import NotionArtifactStore, NotionStorageBackend

PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUB"
    "AScY42YAAAAASUVORK5CYII="
)
# Cloudflare's WAF 403s these bytes verbatim on file_uploads/*/send when they go
# up unpacked, and real Marker output is full of the shape (#108). The live paper
# artifact set carries them so a regression fails here rather than in an ingest.
WAF_TRIPPING = b"MultiHead(Q, K, V) = Concat(head_1, ..., head_h) W^O\n" * 40


def _credentials():
    values = {}
    plugin_root = Path(__file__).resolve().parents[1]
    for candidate in (plugin_root / ".env", plugin_root.parents[1] / ".env"):
        values.update({k: v for k, v in dotenv_values(candidate).items() if v})
    return (
        os.environ.get("NOTION_API_TOKEN") or values.get("NOTION_API_TOKEN"),
        os.environ.get("NOTION_PARENT_PAGE_ID") or values.get("NOTION_PARENT_PAGE_ID"),
    )


@pytest.mark.skipif(os.environ.get("MEM_NOTION_LIVE") != "1", reason="live test not enabled")
def test_live_provision_markdown_crud_and_upload(tmp_path, monkeypatch):
    token, parent = _credentials()
    if not token or not parent:
        pytest.skip("Notion credentials unavailable")
    monkeypatch.setenv("NOTION_API_TOKEN", token)
    monkeypatch.setenv("NOTION_PARENT_PAGE_ID", parent)
    notion = SimpleNamespace(
        token_env="NOTION_API_TOKEN", parent_page_id_env="NOTION_PARENT_PAGE_ID"
    )
    vault = SimpleNamespace(
        root=tmp_path,
        config=SimpleNamespace(storage=SimpleNamespace(notion=notion)),
    )
    backend = NotionStorageBackend(vault)
    category = f"mem-live-{uuid.uuid4().hex[:10]}"
    try:
        content = (
            f"---\nid: LIVE-{uuid.uuid4().hex}\ncategory: {category}\n"
            "title: Live smoke\n---\nunique live body\n"
        )
        created = backend.create("live/smoke.md", content)
        assert backend.read(created.ref).content == content.rstrip()
        changed = backend.update(created.ref, {"title": "Live smoke updated"}, created.revision)
        assert "Live smoke updated" in changed.content

        artifacts = NotionArtifactStore(vault, client=backend.client)
        saved = artifacts.put("live/smoke.md::pixel.png", PNG, "image/png")
        assert artifacts.open(saved.ref).read() == PNG
        inline = backend.put_inline_asset("live/smoke.md", "inline.png", PNG, "image/png")
        final = backend.replace(
            created.ref,
            f"{changed.content}\n\n![inline test]({inline.markdown_url})",
            changed.revision,
        )
        assert "![inline test]" in backend.read(created.ref).content
        backend.delete(created.ref, final.revision)
    finally:
        for database_id in set(backend.state.get("databases", {}).values()):
            backend.client.request(
                "PATCH", f"databases/{database_id}", json={"in_trash": True}
            )
        backend.client.close()


@pytest.mark.skipif(os.environ.get("MEM_NOTION_LIVE") != "1", reason="live test not enabled")
def test_live_paper_artifact_set_with_nested_figure(tmp_path, monkeypatch):
    token, parent = _credentials()
    if not token or not parent:
        pytest.skip("Notion credentials unavailable")
    monkeypatch.setenv("NOTION_API_TOKEN", token)
    monkeypatch.setenv("NOTION_PARENT_PAGE_ID", parent)
    notion = SimpleNamespace(
        token_env="NOTION_API_TOKEN", parent_page_id_env="NOTION_PARENT_PAGE_ID"
    )
    vault = SimpleNamespace(
        root=tmp_path,
        config=SimpleNamespace(storage=SimpleNamespace(notion=notion)),
    )
    backend = NotionStorageBackend(vault)
    category = f"mem-live-artifacts-{uuid.uuid4().hex[:10]}"
    page_id = None
    try:
        content = (
            f"---\nid: LIVE-{uuid.uuid4().hex}\ncategory: {category}\n"
            "title: Live paper artifacts\n---\nartifact owner\n"
        )
        created = backend.create("live/paper.md", content)
        page_id = backend.state["pages"][created.ref]["page_id"]
        store = NotionArtifactStore(vault, client=backend.client)
        payloads = {
            "source-pdf": (b"%PDF-1.4\n%%EOF\n", "application/pdf"),
            "full-text.md": (b"# Extracted paper\n" + WAF_TRIPPING, "text/markdown"),
            "mem.blocks.v1.jsonl": (
                b'{"id":"block-1","text":"x = Concat(a, b) or 1=1"}\n' * 40,
                "application/jsonl",
            ),
            "figures/page-1.png": (PNG, "image/png"),
        }
        try:
            saved = {
                name: store.put(f"{created.ref}::{name}", data, media_type)
                for name, (data, media_type) in payloads.items()
            }
        except httpx.HTTPStatusError as exc:
            pytest.fail(f"Notion artifact upload failed: {exc.response.text}")
        for name, info in saved.items():
            assert store.open(info.ref).read() == payloads[name][0]
            assert store.stat(info.ref).revision == info.revision
        for info in saved.values():
            store.delete(info.ref, info.revision)
            with pytest.raises(NotFoundError, match=info.ref):
                store.open(info.ref)
    finally:
        if page_id is not None:
            backend.client.request("PATCH", f"pages/{page_id}", json={"in_trash": True})
        for database_id in set(backend.state.get("databases", {}).values()):
            backend.client.request(
                "PATCH", f"databases/{database_id}", json={"in_trash": True}
            )
        backend.client.close()


@pytest.mark.skipif(os.environ.get("MEM_NOTION_LIVE") != "1", reason="live test not enabled")
def test_live_direct_edit_syncs_core_search_without_content_replica(tmp_path, monkeypatch):
    token, parent = _credentials()
    if not token or not parent:
        pytest.skip("Notion credentials unavailable")
    monkeypatch.setenv("NOTION_API_TOKEN", token)
    monkeypatch.setenv("NOTION_PARENT_PAGE_ID", parent)
    root = tmp_path / "workspace"
    Vault.init(root)
    config_path = root / ".mem" / "config.toml"
    config = config_path.read_text().replace('backend = "file"', 'backend = "notion"', 1)
    config_path.write_text(config)
    service = MemService(root, embedder=FakeEmbedder(), plugins=False)
    page_ref = None
    try:
        created = service.save(
            category="paper", title=f"Live sync {uuid.uuid4().hex[:10]}", body="initial prose"
        )
        page_ref = created.path
        before_vectors = {
            row["embedding"] for row in service.index.execute("SELECT embedding FROM vectors")
        }
        stored = service.storage.read(page_ref)
        phrase = f"quasar-{uuid.uuid4().hex}"
        service.storage.client.request(
            "PATCH",
            f"pages/{service.storage._page_id(page_ref)}/markdown",
            json={
                "type": "replace_content",
                "replace_content": {"new_str": f"{stored.content}\n\n# Finding\n\n{phrase}"},
            },
        )

        for _ in range(8):
            report, external = service.sync()
            if report.updated:
                break
            time.sleep(1)
        assert report.updated == [page_ref]
        assert external == [page_ref]
        assert [hit.entity_id for hit in service.search(phrase)] == [created.id]
        after_vectors = {
            row["embedding"] for row in service.index.execute("SELECT embedding FROM vectors")
        }
        assert after_vectors != before_vectors
        assert not list(root.rglob("*.md"))
    finally:
        if page_ref is not None:
            current = service.storage.read(page_ref)
            service.storage.delete(page_ref, current.revision)
        for database_id in set(service.storage.state.get("databases", {}).values()):
            service.storage.client.request(
                "PATCH", f"databases/{database_id}", json={"in_trash": True}
            )
        service.storage.client.close()
        service.close()
