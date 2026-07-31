"""init/serve/status/sync/reindex CLI commands: init/serve are local vault
ops; status/sync/reindex go through the in-process ASGI transport."""
import json
import re

import pytest
from typer.testing import CliRunner

from mem.cli import admin
from mem.cli.client import CliError
from mem.cli.main import app
from mem.embed.fake import FakeEmbedder
from mem.service import MemService
from mem.vault import Vault

runner = CliRunner()

def we(vault, rel):
    vault.atomic_write(vault.root / rel, "---\nid: 01A\ncategory: paper\ntitle: T\ncreated: 2026-07-01T00:00:00Z\nupdated: 2026-07-01T00:00:00Z\n---\nbody\n")

@pytest.fixture
def service(tmp_path, cli_transport):  # a MemService already routed through the ASGI transport
    svc = MemService(tmp_path / "vault", embedder=None)
    cli_transport(svc)
    yield svc
    svc.close()

def test_init_creates_vault_idempotently_and_supports_json(tmp_path):
    target = tmp_path / "myvault"
    result = runner.invoke(app, ["init", str(target)])
    assert result.exit_code == 0 and str(target) in result.output
    assert (target / ".mem" / "config.toml").exists() and runner.invoke(app, ["init", str(target)]).exit_code == 0
    assert json.loads(runner.invoke(app, ["--json", "init", str(target)]).output) == {"vault_root": str(target)}

def test_status_human_and_json(service):
    assert "vault_root:" in runner.invoke(app, ["status"]).output
    assert json.loads(runner.invoke(app, ["--json", "status"]).output) == service.status()

def test_notion_init_is_a_schema_and_presentation_alias(service):
    result = runner.invoke(app, ["--json", "notion", "init"])
    assert result.exit_code == 0
    assert json.loads(result.output)["destructive"] is False

@pytest.mark.parametrize("args", [["sync"], ["sync", "--rebuild"], ["reindex"]])
def test_sync_and_reindex_report_externally_added_file(service, args):
    we(service.vault, "papers/added.md")
    data = json.loads((result := runner.invoke(app, ["--json", *args])).output)
    assert result.exit_code == 0 and data["sync"]["added"] == data["reconcile"] == ["papers/added.md"]  # no prior head -> external, too

def test_sync_human_output_shows_counts(service):
    we(service.vault, "papers/added.md")
    assert runner.invoke(app, ["sync"]).output.strip() == "added: 1\nupdated: 0\nremoved: 0\nunmanaged: 0\nerrors: 0"

def test_serve_resolves_host_port_then_refuses_non_localhost_without_token(tmp_path, monkeypatch):
    Vault.init(tmp_path / "vault")
    captured = {}
    monkeypatch.setattr(admin.uvicorn, "run", lambda a, **kw: captured.update(kw))
    result = runner.invoke(app, ["serve", "--host", "127.0.0.1", "--port", "9999", "--vault", str(tmp_path / "vault")])
    assert result.exit_code == 0 and captured == {"host": "127.0.0.1", "port": 9999}
    monkeypatch.setattr(admin.uvicorn, "run", lambda a, **kw: pytest.fail("must not bind"))
    result = runner.invoke(app, ["serve", "--host", "0.0.0.0", "--vault", str(tmp_path / "vault")])
    assert result.exit_code == 1 and "token" in result.output.lower()

def test_unhandled_server_error_renders_class_message_and_request_id(tmp_path, cli_transport):
    svc = MemService(tmp_path / "vault", embedder=None)
    svc.status = lambda: (_ for _ in ()).throw(RuntimeError("kaboom"))
    cli_transport(svc, raise_server_exceptions=False)
    result = runner.invoke(app, ["status"])
    assert result.exit_code == 1
    assert re.search(r"error: RuntimeError: kaboom \(request [0-9A-Z]{26}\)", result.output)
    assert "Traceback" not in result.output
    svc.close()



def test_status_after_reindex_with_embeddings(tmp_path, cli_transport):
    """Regression (#85): reindex builds the vec0 table on the sync runner's own service,
    so the long-lived request service must already carry the extension to count vectors."""
    svc = MemService(tmp_path / "vault", embedder=FakeEmbedder())  # offline stub embedder
    cli_transport(svc)
    we(svc.vault, "papers/added.md")
    assert runner.invoke(app, ["--json", "reindex", "--embeddings"]).exit_code == 0
    result = runner.invoke(app, ["--json", "status"])
    assert result.exit_code == 0 and json.loads(result.output)["vectors"] > 0
    svc.close()

def test_http_commands_map_clierror_to_matching_exit_code_without_traceback(monkeypatch):
    result = runner.invoke(app, ["--url", "http://127.0.0.1:1", "status"])  # nothing listens there
    assert result.exit_code == 2 and "cannot reach" in result.output and "Traceback" not in result.output
    monkeypatch.setattr(admin, "request", lambda *a, **k: (_ for _ in ()).throw(CliError(1, "boom")))
    result = runner.invoke(app, ["sync"])
    assert result.exit_code == 1 and "boom" in result.output and "Traceback" not in result.output
