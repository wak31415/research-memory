"""MZ-2: the ``paper.ingested`` -> Zotero filing handler, driven end-to-end
through ``mem.testing.PluginHarness`` with every Zotero HTTP call mocked
(``httpx.MockTransport`` injected via the ``mem_zotero.plugin_transport`` hook).
No real network, no real Zotero writes."""
import json
from io import BytesIO
from types import SimpleNamespace

import httpx
import mem_zotero
import pytest
from mem.errors import MemError
from mem.testing import PluginHarness

CONFIG = """\
[plugin.zotero]
api_key_env = "ZOTERO_KEY_TEST"
library_id = "9999"
default_collection = "mem"
"""

NO_KEY_CONFIG = """\
[plugin.zotero]
api_key_env = "ZOTERO_KEY_UNSET"
library_id = "9999"
"""

USERNAME_CONFIG = """\
[plugin.zotero]
api_key_env = "ZOTERO_KEY_TEST"
library_id = "some-username"
"""


class RecordingZotero:
    """A MockTransport handler faking api.zotero.org and recording every request."""

    def __init__(self, existing=None):
        self.existing = existing  # item dict returned by the DOI/arXiv lookup, or None
        self.requests = []  # (method, path, json-body)

    def __call__(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content) if request.content else None
        self.requests.append((request.method, request.url.path, body))
        path, method = request.url.path, request.method
        if method == "GET" and path.endswith("/items") and "q" in request.url.params:
            return httpx.Response(200, json=[self.existing] if self.existing else [])
        if method == "POST" and path.endswith("/items"):
            key = "ATT1" if body[0].get("itemType") == "attachment" else "NEWKEY1"
            return httpx.Response(200, json={"successful": {"0": {"key": key}}})
        if method == "GET" and path.endswith("/collections"):
            return httpx.Response(200, json=[{"data": {"key": "COLL1", "name": "mem"}}])
        if method == "GET" and path.endswith("/children"):  # attach idempotency probe
            return httpx.Response(200, json=[])
        if method == "GET" and "/items/" in path:  # add_to_collection reads version+members
            return httpx.Response(200, json={"version": 7, "data": {"collections": []}})
        if method == "PATCH" and "/items/" in path:
            return httpx.Response(204)
        raise AssertionError(f"unexpected request {method} {path}")

    def created_articles(self):
        return [b[0] for (m, p, b) in self.requests
                if m == "POST" and p.endswith("/items") and b
                and b[0].get("itemType") == "journalArticle"]


def _boom(request: httpx.Request) -> httpx.Response:
    raise AssertionError("missing-secrets path must never touch the network")


def _harness(tmp_path, config):
    return PluginHarness(mem_zotero.plugin, tmp_path / "vault", config_toml=config)


def _save_paper(h) -> str:
    return h.service.save(category="paper", title="A Paper").id


def test_create_path_files_new_item_and_writes_key_back(tmp_path, monkeypatch):
    monkeypatch.setenv("ZOTERO_KEY_TEST", "secret-key")
    zot = RecordingZotero(existing=None)
    monkeypatch.setattr(mem_zotero, "plugin_transport", httpx.MockTransport(zot))
    with _harness(tmp_path, CONFIG) as h:
        paper_id = _save_paper(h)
        h.emit("paper.ingested", {"paper_id": paper_id, "doi": "10.1/x",
                                  "arxiv_id": "2401.00001", "title": "A Paper",
                                  "pdf_path": "/papers/x.pdf"})
        assert zot.requests == []  # write-path handler only enqueues -- zero network
        h.run_jobs()
        [article] = zot.created_articles()  # exactly one item created
        assert article["DOI"] == "10.1/x" and "2401.00001" in article["extra"]
        assert h.service.read(paper_id).frontmatter["zotero"]["key"] == "NEWKEY1"
        added = [e for e in h.service.events.recent() if e["name"] == "zotero.item.added"]
        assert added and added[0]["payload"] == {"paper_id": paper_id, "key": "NEWKEY1"}
        assert (h.ctx.blobs / "filed.log").read_text().strip().endswith("NEWKEY1\tmem")


def test_dedupe_path_reuses_existing_item_no_create(tmp_path, monkeypatch):
    monkeypatch.setenv("ZOTERO_KEY_TEST", "secret-key")
    zot = RecordingZotero(existing={"key": "EXIST9", "data": {"DOI": "10.1/dup"}})
    monkeypatch.setattr(mem_zotero, "plugin_transport", httpx.MockTransport(zot))
    with _harness(tmp_path, CONFIG) as h:
        paper_id = _save_paper(h)
        h.emit("paper.ingested", {"paper_id": paper_id, "doi": "10.1/dup", "title": "A Paper"})
        assert zot.requests == []  # nothing until the job runs
        h.run_jobs()
        assert zot.created_articles() == []  # dedupe hit -> no create POST
        assert h.service.read(paper_id).frontmatter["zotero"]["key"] == "EXIST9"


def test_missing_secrets_logs_error_leaves_paper_unchanged(tmp_path, monkeypatch):
    monkeypatch.delenv("ZOTERO_KEY_UNSET", raising=False)
    monkeypatch.setattr(mem_zotero, "plugin_transport", httpx.MockTransport(_boom))
    with _harness(tmp_path, NO_KEY_CONFIG) as h:
        paper_id = _save_paper(h)
        h.emit("paper.ingested", {"paper_id": paper_id, "title": "A Paper"})  # must not raise
        h.run_jobs()  # nothing was enqueued -- the handler raised before enqueue
        ingested = [e for e in h.service.events.recent() if e["name"] == "paper.ingested"]
        assert ingested and ingested[0]["handler"] == "zotero.file"
        assert ingested[0]["outcome"].startswith("error:")
        assert "api_key_env" in ingested[0]["outcome"]  # the clear, actionable message
        assert "zotero" not in h.service.read(paper_id).frontmatter


def test_username_as_library_id_is_rejected_before_anything_is_enqueued(tmp_path, monkeypatch):
    """A Zotero username in library_id (it sits next to the API key on the settings
    page) yields opaque 400s at run time -- reject it as a misconfiguration instead."""
    monkeypatch.setenv("ZOTERO_KEY_TEST", "secret-key")
    monkeypatch.setattr(mem_zotero, "plugin_transport", httpx.MockTransport(_boom))
    with _harness(tmp_path, USERNAME_CONFIG) as h:
        paper_id = _save_paper(h)
        h.emit("paper.ingested", {"paper_id": paper_id, "title": "A Paper"})  # must not raise
        assert h.service.jobs.list() == []  # never enqueued an unfileable job
        ingested = [e for e in h.service.events.recent() if e["name"] == "paper.ingested"]
        assert ingested and ingested[0]["outcome"].startswith("error:")
        assert "zotero.org/settings/keys" in ingested[0]["outcome"]  # where the numeric id is


def test_non_numeric_library_id_names_the_numeric_id_and_the_bad_value():
    ctx = SimpleNamespace(secrets=SimpleNamespace(
        get=lambda key, default=None: {"api_key_env": "KEY",
                                       "library_id": "some-username"}.get(key, default),
        env=lambda key: "secret"))
    with pytest.raises(MemError, match="zotero.org/settings/keys") as caught:
        mem_zotero._secrets(ctx)
    assert "some-username" in str(caught.value)  # library ids are not secret; name the value


def test_unconfigured_vault_silently_skips_filing(tmp_path, monkeypatch, caplog):
    """A vault with no [plugin.zotero] table at all (the default from Vault.init)
    must not raise, enqueue a job, or log a warning -- this is "not configured",
    distinct from the "configured but broken" case above."""
    monkeypatch.setattr(mem_zotero, "plugin_transport", httpx.MockTransport(_boom))
    with caplog.at_level("WARNING"), _harness(tmp_path, None) as h:
        paper_id = _save_paper(h)
        h.emit("paper.ingested", {"paper_id": paper_id, "title": "A Paper"})  # must not raise
        h.run_jobs()  # nothing was enqueued -- the handler returned before enqueue
        ingested = [e for e in h.service.events.recent() if e["name"] == "paper.ingested"]
        assert ingested and ingested[0]["handler"] == "zotero.file"
        assert ingested[0]["outcome"] == "ok"  # not an error outcome
        assert "zotero" not in h.service.read(paper_id).frontmatter
    assert not caplog.records  # no traceback noise for the unconfigured case


def test_job_reads_pdf_artifact_bytes(tmp_path, monkeypatch):
    calls = []

    class Client:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            pass

        def find_by_doi_or_arxiv(self, **kwargs):
            return {"key": "ITEM1"}

        def attach_pdf_bytes(self, key, content, filename):
            calls.append((key, content, filename))

        def ensure_collection(self, name):
            return "COLL1"

        def add_to_collection(self, *args):
            pass

    monkeypatch.setattr(mem_zotero, "_client", lambda *args: Client())
    paper = SimpleNamespace(
        revision="r1",
        frontmatter={"artifacts": [{
            "id": "source-pdf", "uri": "artifact:papers/p1/source-pdf",
        }]},
    )
    saved, emitted = [], []
    ctx = SimpleNamespace(
        secrets=SimpleNamespace(
            get=lambda key, default=None: {
                "api_key_env": "KEY", "library_id": "9999",
            }.get(key, default),
            env=lambda key: "secret",
        ),
        entities=SimpleNamespace(
            read=lambda paper_id: paper,
            save=lambda **kwargs: saved.append(kwargs),
        ),
        artifacts=SimpleNamespace(open=lambda ref: BytesIO(b"%PDF-from-store")),
        events=SimpleNamespace(emit=lambda *args: emitted.append(args)),
        blobs=tmp_path,
    )
    mem_zotero.file_job({
        "paper_id": "p1", "pdf_artifact_id": "source-pdf", "title": "Paper",
    }, ctx)
    assert calls == [("ITEM1", b"%PDF-from-store", "source-pdf.pdf")]
    assert saved and emitted


def test_job_can_copy_artifact_pdf_to_zotero_webdav(tmp_path, monkeypatch):
    calls = []

    class Client:
        def __enter__(self): return self
        def __exit__(self, *exc): pass
        def find_by_doi_or_arxiv(self, **kwargs): return {"key": "ITEM1"}
        def create_webdav_attachment(self, key, content, filename, *, mtime):
            calls.append(("metadata", key, content, filename, mtime))
            return "ATTWD"
        def ensure_collection(self, name): return "COLL1"
        def add_to_collection(self, *args): pass

    class WebDAV:
        def __enter__(self): return self
        def __exit__(self, *exc): pass
        def upload(self, key, content, filename, *, mtime):
            calls.append(("webdav", key, content, filename, mtime))

    monkeypatch.setattr(mem_zotero, "_client", lambda *args: Client())
    monkeypatch.setattr(mem_zotero, "_webdav", lambda settings: WebDAV())
    paper = SimpleNamespace(
        revision="r1",
        frontmatter={"artifacts": [{"id": "source-pdf", "uri": "artifact:pdf"}]},
    )
    settings = {
        "api_key_env": "KEY", "library_id": "9999",
        "pdf_attachment_backend": "webdav",
        "webdav_url_env": "DAV_URL", "webdav_username_env": "DAV_USER",
        "webdav_password_env": "DAV_PASSWORD",
    }
    ctx = SimpleNamespace(
        secrets=SimpleNamespace(
            get=lambda key, default=None: settings.get(key, default),
            env=lambda key: {"KEY": "secret", "DAV_URL": "https://dav/root",
                             "DAV_USER": "user", "DAV_PASSWORD": "password"}[key],
        ),
        entities=SimpleNamespace(read=lambda _: paper, save=lambda **kwargs: None),
        artifacts=SimpleNamespace(open=lambda ref: BytesIO(b"%PDF")),
        events=SimpleNamespace(emit=lambda *args: None),
        blobs=tmp_path,
    )
    mem_zotero.file_job(
        {"paper_id": "p1", "pdf_artifact_id": "source-pdf", "title": "Paper"}, ctx)
    metadata, uploaded = calls
    assert metadata[:4] == ("metadata", "ITEM1", b"%PDF", "pdf.pdf")
    assert uploaded[:4] == ("webdav", "ATTWD", b"%PDF", "pdf.pdf")
    assert metadata[4] == uploaded[4]


class FlakyZotero(RecordingZotero):
    """Fails the collection lookup once, so the job raises AFTER create_item
    and is retried -- the real shape of a transient Zotero outage."""

    def __init__(self):
        super().__init__(existing=None)
        self.collection_calls = 0

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if request.method == "GET" and request.url.path.endswith("/collections"):
            self.collection_calls += 1
            if self.collection_calls == 1:
                self.requests.append((request.method, request.url.path, None))
                return httpx.Response(500, json={"error": "transient"})
        return super().__call__(request)


def test_retry_after_partial_failure_does_not_duplicate_untitled_item(tmp_path, monkeypatch):
    """A paper with neither DOI nor arXiv id has no dedupe key, so a retried job
    must not create a second Zotero item for the same paper."""
    monkeypatch.setenv("ZOTERO_KEY_TEST", "secret-key")
    zot = FlakyZotero()
    monkeypatch.setattr(mem_zotero, "plugin_transport", httpx.MockTransport(zot))
    with _harness(tmp_path, CONFIG) as h:
        paper_id = _save_paper(h)
        h.emit("paper.ingested", {"paper_id": paper_id, "title": "A Paper"})
        h.run_jobs()  # attempt 1: creates the item, then dies on /collections
        assert len(zot.created_articles()) == 1
        assert h.service.jobs.list()[0]["status"] == "queued"  # backoff-requeued, not failed
        h.service.jobs.ops.execute("UPDATE jobs SET run_after=NULL")  # backoff window elapses
        h.service.jobs.ops.commit()
        h.run_jobs()  # attempt 2: succeeds -- and must reuse the first item
        assert len(zot.created_articles()) == 1, "retry created a duplicate Zotero item"
        assert h.service.read(paper_id).frontmatter["zotero"]["key"] == "NEWKEY1"


class RejectingZotero(RecordingZotero):
    """Answers every call 403 -- a revoked key, or a library this key cannot write."""

    def __init__(self, status: int = 403):
        super().__init__(existing=None)
        self.status = status

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append((request.method, request.url.path, None))
        return httpx.Response(self.status, json={"error": "Forbidden"})


def test_client_error_fails_the_job_at_once_instead_of_burning_its_retries(
        tmp_path, monkeypatch):
    monkeypatch.setenv("ZOTERO_KEY_TEST", "secret-key")
    zot = RejectingZotero()
    monkeypatch.setattr(mem_zotero, "plugin_transport", httpx.MockTransport(zot))
    with _harness(tmp_path, CONFIG) as h:
        paper_id = _save_paper(h)
        h.emit("paper.ingested", {"paper_id": paper_id, "title": "A Paper"})
        h.run_jobs()
        job = h.service.jobs.list()[0]
        assert job["status"] == "failed" and job["attempts"] == 1  # not requeued twice more
        assert "403" in job["last_error"] and "api_key_env" in job["last_error"]
        assert "HTTPStatusError" in job["last_error"]  # original diagnostic preserved
        calls = len(zot.requests)
        h.service.jobs.ops.execute("UPDATE jobs SET run_after=NULL")
        h.service.jobs.ops.commit()
        h.run_jobs()  # failed stays failed -> no further Zotero traffic
        assert len(zot.requests) == calls


@pytest.mark.parametrize("status,permanent", [
    (400, True), (403, True), (404, True),  # bad request / bad key / wrong library
    (408, False), (429, False), (500, False), (503, False),  # come back later
])
def test_only_client_errors_that_can_never_succeed_are_permanent(status, permanent):
    request = httpx.Request("GET", "https://api.zotero.org/users/9999/items")
    exc = httpx.HTTPStatusError(
        "boom", request=request, response=httpx.Response(status, request=request))
    assert (mem_zotero._permanent(exc) is not None) is permanent


def test_webdav_backend_requires_indirected_credentials():
    settings = {"pdf_attachment_backend": "webdav"}
    ctx = SimpleNamespace(
        secrets=SimpleNamespace(
            get=lambda key, default=None: settings.get(key, default),
            env=lambda key: None,
        )
    )
    with pytest.raises(MemError, match="webdav_url_env"):
        mem_zotero._pdf_attachment_settings(ctx)
