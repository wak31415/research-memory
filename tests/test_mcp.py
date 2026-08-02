"""MCP transport: the seven verb tools over one MemService (in-process fastmcp
Client) plus the /mcp mount + ASGI auth guard. asyncio.run wrappers drive the
async calls -- pytest-asyncio is intentionally not a dependency."""
import asyncio

import pytest
from fastapi.testclient import TestClient
from fastmcp import Client
from fastmcp.exceptions import ToolError

from mem.server.app import create_app
from mem.server.mcp import build_mcp
from mem.service import MemService

CANON = "No replacement was performed, old_str `missing` did not appear verbatim in"


@pytest.fixture
def service(tmp_path):
    svc = MemService(tmp_path / "vault", embedder=None)
    yield svc
    svc.close()


@pytest.fixture
def mcp(service):
    return build_mcp(service)


def do(mcp, fn):
    async def _c():
        async with Client(mcp) as c:
            return await fn(c)
    return asyncio.run(_c())


def call(mcp, tool_name, **args):
    return do(mcp, lambda c: c.call_tool(tool_name, args)).data


def test_list_tools_exposes_verbs_and_action_tools(mcp):
    assert sorted(t.name for t in do(mcp, lambda c: c.list_tools())) == [
        "action_describe", "action_invoke", "action_list",
        "backend_cleanup", "backend_migrate", "edit", "forget", "link", "list",
        "read", "save", "schema_apply", "schema_category_add", "schema_diff",
        "schema_import", "schema_relation_add", "schema_repair", "search"]


def test_save_read_roundtrip_returns_full_revision(mcp):
    d = call(mcp, "save", category="paper", title="Round", body="hello world\n")
    assert d["created"] is True and len(d["revision"]) == 64
    got = call(mcp, "read", id_or_slug=d["id"])
    assert got["revision"] == d["revision"] and got["body"] == "hello world\n"
    assert got["title"] == "Round"


def test_schema_admin_tools_preserve_confirmation_and_add_declarations(mcp):
    assert "portable" in call(mcp, "schema_diff")
    added = call(mcp, "schema_category_add", name="design", folder="designs")
    assert added["name"] == "design"
    relation = call(
        mcp, "schema_relation_add", type="implements",
        source="design", target="experiment")
    assert relation == {
        "type": "implements", "source": "design", "target": "experiment"}
    with pytest.raises(ToolError, match="confirmation"):
        call(mcp, "schema_repair", confirmed=False)


def test_backend_admin_tools_forward_all_safety_arguments(service, monkeypatch):
    captured = []
    monkeypatch.setattr(
        service, "backend_migrate",
        lambda **kwargs: captured.append(("migrate", kwargs)) or {"copied": 1})
    monkeypatch.setattr(
        service, "backend_cleanup",
        lambda **kwargs: captured.append(("cleanup", kwargs)) or {"deleted": 1})
    admin_mcp = build_mcp(service)

    assert call(
        admin_mcp, "backend_migrate", to="notion",
        copy=True, verify=True, cutover=True) == {"copied": 1}
    assert call(
        admin_mcp, "backend_cleanup", migration="m1",
        source=True, confirm="workspace") == {"deleted": 1}
    assert captured == [
        ("migrate", {
            "to": "notion", "copy": True, "verify": True, "cutover": True}),
        ("cleanup", {
            "migration": "m1", "source": True, "confirm": "workspace"}),
    ]


def test_save_body_omission_keeps_body_on_replace(mcp):
    d = call(mcp, "save", category="paper", title="Keep", body="original\n")
    call(mcp, "save", id=d["id"], project="thesis", if_revision=d["revision"])
    got = call(mcp, "read", id_or_slug=d["id"])
    assert got["body"] == "original\n" and got["project"] == "thesis"


def test_save_experiment_fields_and_clear_outcome(mcp):
    d = call(
        mcp, "save", category="experiment", title="Sweep",
        outcome="inconclusive", estimated_gpu_hours=4, estimated_impact="low",
    )
    updated = call(
        mcp, "save", id=d["id"], if_revision=d["revision"],
        clear_fields=["outcome"],
    )
    got = call(mcp, "read", id_or_slug=d["id"])
    assert updated["created"] is False and got["status"] == "open"
    assert got["outcome"] is None and got["estimated_gpu_hours"] == 4


def test_edit_zero_match_error_reaches_caller_verbatim(mcp):
    d = call(mcp, "save", category="paper", title="E", body="alpha beta\n")
    with pytest.raises(ToolError) as exc:
        call(mcp, "edit", id_or_slug=d["id"], old_string="missing", new_string="x",
             if_revision=d["revision"])
    assert CANON in str(exc.value)


def test_search_returns_locator_fields(mcp):
    d = call(mcp, "save", category="paper", title="Attn", body="transformers attention\n")
    hits = call(mcp, "search", query="transformers")
    assert any(h["entity_id"] == d["id"] and h["locator"]["entity_id"] == d["id"] for h in hits)


def test_link_then_forget_lifecycle(mcp):
    a = call(mcp, "save", category="paper", title="Src", body="a\n")
    b = call(mcp, "save", category="paper", title="Tgt", body="b\n")
    call(mcp, "link", source=a["id"], target=b["id"], reltype="cites", if_revision=a["revision"])
    r = call(mcp, "read", id_or_slug=a["id"], with_links=True)
    assert [(e["target"], e["type"]) for e in r["links"]] == [(b["id"], "cites")]
    assert call(mcp, "forget", id_or_slug=b["id"], if_revision=b["revision"])["deleted"] is True


def test_if_revision_prefix_is_accepted_and_a_short_one_is_not(mcp):
    """Prefix acceptance lives in the service, so MCP gets it like HTTP does."""
    d = call(mcp, "save", category="paper", title="P", body="alpha\n")
    edited = call(mcp, "edit", id_or_slug=d["id"], old_string="alpha", new_string="beta",
                  if_revision=d["revision"][:12])
    assert len(edited["revision"]) == 64
    with pytest.raises(ToolError) as exc:
        call(mcp, "forget", id_or_slug=d["id"], if_revision=edited["revision"][:4])
    assert "too short" in str(exc.value)
    assert call(mcp, "forget", id_or_slug=d["id"],
                if_revision=edited["revision"][:12])["deleted"] is True


def test_save_fields_lands_namespaced_block(mcp):
    d = call(mcp, "save", category="paper", title="Z", fields={"zotero": {"key": "ABCD1234"}})
    got = call(mcp, "read", id_or_slug=d["id"])
    assert got["frontmatter"]["zotero"] == {"key": "ABCD1234"}  # fields param reached the doc


def test_mcp_mount_serves_and_guards_auth(service):
    with TestClient(create_app(service)) as c:  # loopback: the mount serves
        assert c.post("/mcp/", json={"jsonrpc": "2.0", "id": 1, "method": "ping"}).status_code != 404
    with TestClient(create_app(service), client=("1.2.3.4", 9999)) as c:  # remote, no token
        assert c.post("/mcp/", json={}).status_code in (401, 403)
