"""save/search/list/read verbs, end-to-end through the in-process ASGI transport."""
import json

import pytest
from typer.testing import CliRunner

from mem.cli.main import app
from mem.service import MemService

runner = CliRunner()

@pytest.fixture
def service(tmp_path, cli_transport, monkeypatch):
    monkeypatch.chdir(tmp_path)  # clean cwd: no context file unless a test writes one
    svc = MemService(tmp_path / "vault", embedder=None)
    cli_transport(svc)
    yield svc
    svc.close()

def _js(*args, **kw):  # create via --json save, return the parsed SaveResult
    return json.loads(runner.invoke(app, ["--json", "save", "--category", "paper",
                                          "--title", "T", *args], **kw).output)

def test_save_create_prints_id_slug_rev_and_writes_file(service):
    eid, slug, _, rev12 = runner.invoke(
        app, ["save", "--category", "paper", "--title", "T", "-m", "hello"]).output.split()
    r = service.read(eid)
    assert r.slug == slug and r.revision.startswith(rev12) and "hello" in r.body
    assert list(service.vault.root.rglob("*.md"))  # file landed on disk

@pytest.mark.parametrize("args,kw,expected", [
    (["-m", "viamsg"], {}, "viamsg"),                        # -m
    (["--file", "@"], {}, "viafile"),                        # --file
    ([], {"input": "viastdin"}, "viastdin"),                 # piped stdin
    (["-m", "win", "--file", "@"], {"input": "no"}, "win"),  # -m beats --file beats stdin
])
def test_save_body_source_precedence(service, tmp_path, args, kw, expected):
    if "@" in args:
        (tmp_path / "b.txt").write_text("viafile")
        args = [str(tmp_path / "b.txt") if a == "@" else a for a in args]
    assert expected in service.read(_js(*args, **kw)["id"]).body

def test_save_link_lands_typed_relation(service):
    tgt = _js("--title", "Tgt")
    src = _js("--link", f"{tgt['slug']}:tests", "-m", "s")
    e = service.relations(src["id"])[0]
    assert (e.target, e.type) == (tgt["id"], "tests")

def test_save_replace_keeps_omitted_body_then_append(service):
    d = _js("-m", "orig")
    rep = _js("--id", d["id"], "--if-revision", d["revision"], "--title", "New")  # no body sent
    r = service.read(d["id"])
    assert rep["created"] is False and r.title == "New" and r.body.strip() == "orig"  # body kept
    assert runner.invoke(app, ["save", "--id", d["id"], "--append", "-m", "more"]).exit_code == 0
    assert "orig" in service.read(d["id"]).body and "more" in service.read(d["id"]).body

def test_save_stale_revision_exits_1_with_mismatch(service):
    d = _js("-m", "x")
    r = runner.invoke(app, ["save", "--category", "paper", "--title", "T",
                            "--id", d["id"], "--if-revision", "deadbeef" * 8, "-m", "y"])
    assert r.exit_code == 1 and "revision mismatch" in r.output

def test_save_uses_context_project(service, tmp_path):
    (tmp_path / ".mem.yaml").write_text("project: ctxproj\n")
    assert service.read(_js("-m", "x")["id"]).project == "ctxproj"

def test_status_only_replace_does_not_inject_new_context_project(service, tmp_path):
    (tmp_path / ".mem.yaml").write_text("project: first\n")
    made = json.loads(runner.invoke(app, [
        "--json", "save", "--category", "bug", "--title", "B", "--status", "open",
    ]).output)
    (tmp_path / ".mem.yaml").write_text("project: second\n")
    changed = runner.invoke(app, [
        "--json", "save", "--id", made["id"], "--status", "fixed",
        "--if-revision", made["revision"],
    ])
    assert changed.exit_code == 0, changed.output
    assert service.read(made["id"]).projects == ["first"]

def test_project_add_and_experiment_planning_flags(service):
    added = runner.invoke(app, ["--json", "project", "add", "alpha", "--title", "Alpha"])
    assert added.exit_code == 0, added.output
    made = runner.invoke(app, [
        "--json", "save", "--category", "experiment", "--title", "Sweep",
        "--project", "alpha", "--outcome", "negative",
        "--estimated-gpu-hours", "0", "--estimated-impact", "medium",
    ])
    assert made.exit_code == 0, made.output
    got = service.read(json.loads(made.output)["id"])
    assert got.status == "open" and got.projects == ["alpha"]
    assert (got.outcome, got.estimated_gpu_hours, got.estimated_impact) == (
        "negative", 0, "medium",
    )

def test_project_list_reports_key_title_status_across_projects(service, tmp_path):
    for key, title in (("alpha", "Alpha"), ("beta", "Beta")):
        assert runner.invoke(app, ["project", "add", key, "--title", title]).exit_code == 0
    (tmp_path / ".mem.yaml").write_text("project: alpha\n")  # context must not narrow the list
    data = json.loads((res := runner.invoke(app, ["--json", "project", "list"])).output)
    assert res.exit_code == 0, res.output
    assert {(p["key"], p["title"], p["status"]) for p in data} == {
        ("alpha", "Alpha", "active"), ("beta", "Beta", "active")}
    human = runner.invoke(app, ["project", "list"]).output
    assert "alpha active Alpha" in human and "beta active Beta" in human

def test_project_list_without_projects_says_so(service):
    assert runner.invoke(app, ["project", "list"]).output.strip() == "(no projects)"

def test_save_clear_removes_optional_experiment_field(service):
    made = runner.invoke(app, [
        "--json", "save", "--category", "experiment", "--title", "Sweep",
        "--outcome", "promising",
    ])
    data = json.loads(made.output)
    cleared = runner.invoke(app, [
        "--json", "save", "--id", data["id"], "--clear", "outcome",
        "--if-revision", data["revision"],
    ])
    assert cleared.exit_code == 0, cleared.output
    assert service.read(data["id"]).outcome is None

def test_search_finds_corpus_with_snippet_and_json_locators(service):
    _js("-m", "gradient descent optimization")
    hits = json.loads(runner.invoke(app, ["--json", "search", "gradient"]).output)
    assert hits and set(hits[0]["locator"]) >= {"entity_id", "block_id"} and hits[0]["snippet"]
    assert "gradient" in runner.invoke(app, ["search", "gradient"]).output.lower()

def test_list_category_filter(service):
    _js("--title", "P")
    _js("--category", "bug", "--title", "B")
    rows = json.loads(runner.invoke(app, ["--json", "list", "bug"]).output)
    assert {r["category"] for r in rows} == {"bug"}
    both = runner.invoke(app, ["list"]).output
    assert "paper/" in both and "bug/" in both

def test_list_limit_caps_rows_and_human_output_flags_truncation(service):
    for n in range(3):
        _js("--title", f"T{n}", "-m", "x")
    capped = runner.invoke(app, ["list", "--limit", "2"]).output.strip().splitlines()
    assert len(capped) == 3 and capped[-1] == "… (2 shown; raise --limit)"  # honest cap marker
    assert len(json.loads(runner.invoke(app, ["--json", "list", "--limit", "2"]).output)) == 2
    full = runner.invoke(app, ["list", "--limit", "10"]).output
    assert "raise --limit" not in full and len(full.strip().splitlines()) == 3  # under cap: silent
    assert "50" in runner.invoke(app, ["list", "--help"]).output  # default documented

def test_read_accepts_the_category_slug_form_list_prints_and_rejects_a_mismatch(service):
    d = _js("--title", "Prefixed", "-m", "prefixbody")
    printed = runner.invoke(app, ["list"]).output.split()[1]  # exactly "<category>/<slug>"
    got = json.loads(runner.invoke(app, ["--json", "read", printed]).output)
    assert got["id"] == d["id"] and printed == f"{got['category']}/{got['slug']}"
    assert "prefixbody" in runner.invoke(app, ["read", printed]).output
    bad = runner.invoke(app, ["read", f"dataset/{d['slug']}"])
    assert bad.exit_code == 1 and "dataset" in bad.output and "paper" in bad.output
    assert "Traceback" not in bad.output

def test_read_entity_json_body_revision_and_human_links(service):
    tgt = _js("--title", "Tgt")
    d = _js("--link", f"{tgt['slug']}:cites", "-m", "readbody")
    rd = json.loads(runner.invoke(app, ["--json", "read", d["id"]]).output)
    assert "readbody" in rd["body"] and rd["revision"] == d["revision"]  # --json: body + revision
    out = runner.invoke(app, ["read", d["id"], "--with-links"]).output
    assert tgt["id"] in out and "cites" in out  # human: --with-links renders the edge

def test_search_category_comma_split_reaches_server_as_repeated_params(service):
    _js("--title", "P", "-m", "alpha term")
    _js("--category", "bug", "--title", "B", "-m", "alpha term")
    hits = json.loads(runner.invoke(
        app, ["--json", "search", "alpha", "--category", "paper,bug"]).output)
    assert {h["category"] for h in hits} == {"paper", "bug"}  # both split cats filtered in

def test_save_idempotency_key_lands_as_header_and_replays(service):
    a = _js("-m", "once", "--idempotency-key", "k1")
    b = _js("-m", "once", "--idempotency-key", "k1")  # same key + request -> server replay
    assert a["id"] == b["id"] and len(list(service.vault.root.rglob("*.md"))) == 1

def test_save_fields_flag_lands_namespaced_block(service):
    d = _js("--fields", '{"zotero": {"key": "ABCD1234"}}')
    assert service.read(d["id"]).frontmatter["zotero"] == {"key": "ABCD1234"}  # --fields JSON parsed

ARTS = ("artifacts:\n  - id: fulltext\n    role: full-text\n    path: _ft/a.txt\n"
        "    media_type: text/plain\n    blocks: _ft/a.blocks.jsonl\n")
SIDE = (b'{"id":"b0","text":"only","section_path":["S"],"page":1}\n'
        b'{"id":"b1","text":"next","section_path":["S"],"page":1}\n')

def test_read_artifact_and_block_routes(service):
    v = service.vault
    (v.root / "_ft").mkdir()
    (v.root / "_ft/a.txt").write_text("full text\n")
    (v.root / "_ft/a.blocks.jsonl").write_bytes(SIDE)
    v.atomic_write(v.root / "papers/a.md", f"---\nid: 01A\ncategory: paper\ntitle: A\n"
                   f"created: 2026-07-01T00:00:00Z\nupdated: 2026-07-01T00:00:00Z\n{ARTS}---\nbody\n")
    service.sync()
    art = json.loads(runner.invoke(app, ["--json", "read", "01A", "--artifact", "fulltext"]).output)
    assert art["text"] == "full text\n"
    assert "full text" in runner.invoke(app, ["read", "01A", "--artifact", "fulltext"]).output
    blk = json.loads(runner.invoke(
        app, ["--json", "read", "01A", "--artifact", "fulltext", "--block", "b0"]).output)
    assert blk["block"]["text"] == "only" and blk["locator"]["block_id"] == "b0"
    human = runner.invoke(app, ["read", "01A", "--artifact", "fulltext", "--block", "b0",
                                "--context", "1"]).output
    assert "b0" in human and "only" in human and "  ~ next" in human  # context sibling text

def test_read_block_without_artifact_errors(service):
    assert runner.invoke(app, ["read", "01A", "--block", "b0"]).exit_code != 0
