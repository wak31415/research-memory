"""edit/link/forget/category CLI commands: edit/link/forget go end-to-end via ASGI;
category add is local-only (writes straight to <vault>/.mem/config.toml)."""
import json

import pytest
from typer.testing import CliRunner

from mem.categories import CategoryRegistry
from mem.cli.main import app
from mem.config import load_config
from mem.service import MemService
from mem.vault import Vault

runner = CliRunner()

@pytest.fixture
def service(tmp_path, cli_transport, monkeypatch):
    monkeypatch.chdir(tmp_path)  # clean cwd: no context file unless a test writes one
    svc = MemService(tmp_path / "vault", embedder=None)
    cli_transport(svc)
    yield svc
    svc.close()

def _js(*args):  # create via --json save, return the parsed SaveResult
    return json.loads(runner.invoke(app, ["--json", "save", "--category", "paper",
                                          "--title", "T", *args]).output)

def test_edit_happy_then_zero_match_exits_1_with_canonical_string(service):
    d = _js("-m", "alpha beta")
    r1 = runner.invoke(app, ["edit", d["id"], "--replace", "alpha", "gamma",
                             "--if-revision", d["revision"]])
    assert r1.exit_code == 0 and "gamma" in service.read(d["id"]).body
    r2 = runner.invoke(app, ["edit", d["id"], "--replace", "missing", "x",
                             "--if-revision", service.read(d["id"]).revision])
    assert r2.exit_code == 1 and "old_str `missing` did not appear verbatim in" in r2.output

def test_link_typed_then_remove(service):
    a, b = _js("--title", "A"), _js("--title", "B")
    r1 = json.loads(runner.invoke(app, ["--json", "link", a["id"], b["id"], "--type", "cites",
                                        "--if-revision", a["revision"]]).output)
    assert [(e.target, e.type) for e in service.relations(a["id"])] == [(b["id"], "cites")]
    r2 = runner.invoke(app, ["link", a["id"], b["id"], "--type", "cites", "--remove",
                             "--if-revision", r1["revision"]])
    assert r2.exit_code == 0 and service.relations(a["id"]) == []

def test_link_without_if_revision_auto_fetches_the_source_revision(service):
    """Issue #119: the documented `mem link <src> <dst> --type <t>` must work."""
    a, b = _js("--title", "A"), _js("--title", "B")
    r1 = runner.invoke(app, ["link", a["id"], b["id"], "--type", "cites"])
    assert r1.exit_code == 0
    assert [(e.target, e.type) for e in service.relations(a["id"])] == [(b["id"], "cites")]
    r2 = runner.invoke(app, ["link", a["id"], b["id"], "--type", "cites", "--remove"])
    assert r2.exit_code == 0 and service.relations(a["id"]) == []

def test_link_retries_once_on_a_stale_auto_fetched_revision(service, monkeypatch):
    """Appends commute on the link list, so a lost race re-reads and retries."""
    from mem.cli import edit_cmds
    a, b = _js("--title", "A"), _js("--title", "B")
    service.save(id=a["id"], body="raced", append=True)  # a["revision"] is now stale
    real, seen = edit_cmds._source_revision, []
    def stale_once(client, ref):
        seen.append(ref)
        return a["revision"] if len(seen) == 1 else real(client, ref)
    monkeypatch.setattr(edit_cmds, "_source_revision", stale_once)
    r = runner.invoke(app, ["link", a["id"], b["id"], "--type", "cites"])
    assert r.exit_code == 0 and len(seen) == 2
    assert [(e.target, e.type) for e in service.relations(a["id"])] == [(b["id"], "cites")]

def test_link_with_explicit_stale_if_revision_still_fails(service):
    a, b = _js("--title", "A"), _js("--title", "B")
    service.save(id=a["id"], body="raced", append=True)
    r = runner.invoke(app, ["link", a["id"], b["id"], "--if-revision", a["revision"]])
    assert r.exit_code == 1 and "revision mismatch" in r.output
    assert service.relations(a["id"]) == []

def test_failure_output_ends_with_the_error_not_the_hint(service):
    """Issue #119: `| tail -1` consumers must read the verdict, not the hint."""
    d = _js("-m", "x")
    r = runner.invoke(app, ["forget", d["id"]])
    lines = [line for line in r.output.splitlines() if line.strip()]
    assert r.exit_code == 1 and lines[-1].startswith("error: ")
    assert any(line.startswith("hint: ") for line in lines[:-1])

def test_forget_then_read_errors(service):
    d = _js("-m", "x")
    r = runner.invoke(app, ["forget", d["id"], "--if-revision", d["revision"]])
    assert r.exit_code == 0 and "deleted=True" in r.output
    assert runner.invoke(app, ["read", d["id"]]).exit_code == 1

def test_forget_without_if_revision_names_the_flag_and_where_to_get_one(service):
    d = _js("-m", "x")
    r = runner.invoke(app, ["forget", d["id"]])
    assert r.exit_code == 1 and "If-Match" in r.output          # server's reason, kept
    assert "--if-revision" in r.output and "mem read" in r.output  # plus the way out

def test_revision_printed_by_save_drives_forget_and_edit(service):
    """Issue #93: the 12-char revision the CLI prints must be usable verbatim."""
    eid, _slug, _rev, printed = runner.invoke(
        app, ["save", "--category", "paper", "--title", "T", "-m", "alpha"]).output.split()
    assert len(printed) == 12
    edited = runner.invoke(app, ["edit", eid, "--replace", "alpha", "beta",
                                 "--if-revision", printed])
    assert edited.exit_code == 0
    r = runner.invoke(app, ["forget", eid, "--if-revision", edited.output.split()[-1]])
    assert r.exit_code == 0 and "deleted=True" in r.output

def test_too_short_if_revision_is_rejected_with_the_minimum_length(service):
    d = _js("-m", "x")
    r = runner.invoke(app, ["forget", d["id"], "--if-revision", d["revision"][:4]])
    assert r.exit_code == 1 and "too short" in r.output and "12" in r.output
    assert service.read(d["id"]).id == d["id"]  # nothing deleted

def test_forget_idempotency_key_replays_instead_of_not_found(service):
    d = _js("-m", "x")
    r1 = runner.invoke(app, ["--json", "forget", d["id"], "--if-revision", d["revision"],
                             "--idempotency-key", "fk"])
    r2 = runner.invoke(app, ["--json", "forget", d["id"], "--if-revision", d["revision"],
                             "--idempotency-key", "fk"])
    assert r1.exit_code == 0 and r2.exit_code == 0 and r1.output == r2.output

def test_link_idempotency_key_replays_without_duplicate_op(service):
    a, b = _js("--title", "A"), _js("--title", "B")
    for _ in range(2):
        r = runner.invoke(app, ["link", a["id"], b["id"], "--type", "cites",
                                "--if-revision", a["revision"], "--idempotency-key", "lk"])
        assert r.exit_code == 0
    n = service.ops.execute("SELECT COUNT(*) FROM oplog WHERE op='entity.link'").fetchone()[0]
    assert n == 1

def test_category_list_shows_presets(service):
    out = runner.invoke(app, ["category", "list"]).output
    assert "problem" in out and "paper" in out and "external=True" in out

def test_category_add_json_traits_duplicate_unsafe_and_missing_vault(tmp_path):
    v = str(Vault.init(tmp_path / "vault").root)
    d = json.loads(runner.invoke(app, ["--json", "category", "add", "decision", "--status",
                                       "proposed,accepted", "--dated", "--external",
                                       "--folder", "notez", "--vault", v]).output)
    assert d == {"name": "decision", "added": True, "hint": "restart the server to pick it up"}
    spec = CategoryRegistry.from_config(load_config(tmp_path / "vault")).get("decision")  # tomllib re-parse
    assert (spec.dated, spec.external, spec.folder, spec.status) == (
        True, True, "notez", ["proposed", "accepted"])
    dup = runner.invoke(app, ["category", "add", "decision", "--vault", v])
    assert dup.exit_code == 1 and "already declared" in dup.output
    before = (cfg := tmp_path / "vault" / ".mem" / "config.toml").read_text()
    bad = runner.invoke(app, ["category", "add", "x", "--folder", 'x"\ninjected = "pwn', "--vault", v])
    assert bad.exit_code == 1 and cfg.read_text() == before  # rejected before any write landed
    empty = runner.invoke(app, ["category", "add", "", "--vault", v])
    assert empty.exit_code == 1 and cfg.read_text() == before  # empty name rejected, no [categories.]
    load_config(tmp_path / "vault")  # config.toml still parses -- vault not bricked
    nov = runner.invoke(app, ["category", "add", "x", "--vault", str(tmp_path / "novault")])
    assert nov.exit_code == 1 and "mem init" in nov.output
