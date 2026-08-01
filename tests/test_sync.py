import hashlib

from mem.fts import search_keyword
from mem.embed.fake import FakeEmbedder
from mem.index_db import all_entities, get_entity
from mem.storage import ScanBatch, StoredContent
from mem.sync import SyncReport, sync_backend, sync_vault
from mem.service import MemService


def we(vault, rel, *, id, category="paper", title="T", body="body\n",
       created="2026-07-01T00:00:00Z", updated="2026-07-01T00:00:00Z", extra=""):
    text = (f"---\nid: {id}\ncategory: {category}\ntitle: {title}\n"
            f"created: {created}\nupdated: {updated}\n{extra}---\n{body}")
    vault.atomic_write(vault.root / rel, text)


def test_fresh_sync_adds_all_entities(vault, index_conn):
    we(vault, "papers/attention.md", id="01A")
    we(vault, "experiments/2026-07-21-castle.md", id="01B", category="experiment")
    report = sync_vault(vault, index_conn)
    assert report.added == ["experiments/2026-07-21-castle.md", "papers/attention.md"]
    assert report.updated == report.removed == report.errors == report.unmanaged == []
    assert {e.id for e in all_entities(index_conn)} == {"01A", "01B"}
    assert get_entity(index_conn, "castle").id == "01B"  # dated slug strips date prefix
    assert get_entity(index_conn, "01A").frontmatter["created"] == "2026-07-01T00:00:00Z"


def test_resync_unchanged_empty_then_body_edit_updated(vault, index_conn):
    we(vault, "papers/attention.md", id="01A", body="old\n")
    sync_vault(vault, index_conn)
    assert sync_vault(vault, index_conn) == SyncReport()  # unchanged: nothing reported
    we(vault, "papers/attention.md", id="01A", body="new\n")
    report = sync_vault(vault, index_conn)
    assert report.updated == ["papers/attention.md"] and report.added == []


def test_backend_sync_fetches_only_changed_content(vault, index_conn):
    text = ("---\nid: 01A\ncategory: paper\ntitle: Remote\n"
            "created: 2026-07-01T00:00:00Z\nupdated: 2026-07-01T00:00:00Z\n---\nold\n")

    class Backend:
        revision = "r1"
        reads = 0

        def scan(self, cursor=None):
            return [StoredContent("notion/page-1", self.revision)]

        def read(self, ref):
            self.reads += 1
            return StoredContent(ref, self.revision, text.replace("old", self.revision))

    backend = Backend()
    assert sync_backend(vault, backend, index_conn).added == ["notion/page-1"]
    assert backend.reads == 1
    assert sync_backend(vault, backend, index_conn) == SyncReport()
    assert backend.reads == 1
    backend.revision = "r2"
    assert sync_backend(vault, backend, index_conn).updated == ["notion/page-1"]
    assert backend.reads == 2


def test_backend_sync_reembeds_unchanged_blocks_when_model_changes(vault, index_conn):
    text = ("---\nid: 01A\ncategory: paper\ntitle: Remote\n"
            "created: 2026-07-01T00:00:00Z\nupdated: 2026-07-01T00:00:00Z\n"
            "---\nremote vector content\n")

    class Backend:
        def scan(self, cursor=None):
            return [StoredContent("notion/page-1", "r1")]

        def read(self, ref):
            return StoredContent(ref, "r1", text)

    sync_backend(vault, Backend(), index_conn, embedder=FakeEmbedder())
    changed = FakeEmbedder()
    changed.model_id = "fake:remote-v2"
    sync_backend(vault, Backend(), index_conn, embedder=changed)
    assert {row[0] for row in index_conn.execute("SELECT model FROM vectors")} == {
        "fake:remote-v2"
    }


def test_backend_sync_retains_last_good_index_on_transient_read_error(vault, index_conn):
    text = ("---\nid: 01A\ncategory: paper\ntitle: Remote\n"
            "created: 2026-07-01T00:00:00Z\nupdated: 2026-07-01T00:00:00Z\n"
            "---\nlast good content\n")

    class Backend:
        revision = "r1"
        broken = False

        def scan(self, cursor=None):
            return [StoredContent("notion/page-1", self.revision)]

        def read(self, ref):
            if self.broken:
                raise RuntimeError("temporary rate limit")
            return StoredContent(ref, self.revision, text)

    backend = Backend()
    sync_backend(vault, backend, index_conn)
    backend.revision, backend.broken = "r2", True
    report = sync_backend(vault, backend, index_conn)
    assert report.removed == []
    assert "temporary rate limit" in report.errors[0]
    assert get_entity(index_conn, "01A").title == "Remote"


def test_incremental_batch_deletes_only_explicit_tombstones(vault, index_conn):
    texts = {
        "remote/a": ("r1", "---\nid: 01A\ncategory: paper\ntitle: A\n"
                     "created: 2026-07-01T00:00:00Z\n"
                     "updated: 2026-07-01T00:00:00Z\n---\na\n"),
        "remote/b": ("r1", "---\nid: 01B\ncategory: paper\ntitle: B\n"
                     "created: 2026-07-01T00:00:00Z\n"
                     "updated: 2026-07-01T00:00:00Z\n---\nb\n"),
    }

    class Backend:
        incremental = False

        def scan(self, cursor=None):
            if self.incremental:
                return ScanBatch(
                    [StoredContent("remote/a", "r2", deleted=True)],
                    cursor="cursor-2", complete_snapshot=False)
            return [StoredContent(ref, rev) for ref, (rev, _) in texts.items()]

        def read(self, ref):
            rev, content = texts[ref]
            return StoredContent(ref, rev, content)

    backend = Backend()
    sync_backend(vault, backend, index_conn)
    backend.incremental = True
    report = sync_backend(vault, backend, index_conn, cursor="cursor-1")
    assert report.removed == ["01A"] and report.next_cursor == "cursor-2"
    assert get_entity(index_conn, "01B") is not None


def test_service_persists_cursor_only_after_successful_batch(tmp_path):
    text = ("---\nid: 01A\ncategory: paper\ntitle: Remote\n"
            "created: 2026-07-01T00:00:00Z\nupdated: 2026-07-01T00:00:00Z\n"
            "---\nremote\n")

    class Backend:
        cursors = []
        broken = False

        def scan(self, cursor=None):
            self.cursors.append(cursor)
            revision = "r2" if self.broken else "r1"
            return ScanBatch(
                [StoredContent("remote/a", revision)],
                cursor="do-not-advance" if self.broken else "cursor-1")

        def read(self, ref):
            if self.broken:
                raise RuntimeError("transient")
            return StoredContent(ref, "r1", text)

    service = MemService(tmp_path / "vault", embedder=None, plugins=False)
    backend = Backend()
    service.storage = backend
    try:
        assert service.sync()[0].errors == []
        backend.broken = True
        assert service.sync()[0].errors
        cursor_path = service.vault.mem_dir() / "cursors" / "file.cursor"
        assert cursor_path.read_text() == "cursor-1"
        assert backend.cursors == [None, "cursor-1"]
    finally:
        service.close()


def test_service_discards_stale_cursor_when_derived_index_is_empty(tmp_path):
    class Backend:
        cursors = []

        def scan(self, cursor=None):
            self.cursors.append(cursor)
            return ScanBatch([], cursor="fresh", complete_snapshot=False)

    service = MemService(tmp_path / "vault", embedder=None, plugins=False)
    backend = Backend()
    service.storage = backend
    cursor_path = service.vault.mem_dir() / "cursors" / "file.cursor"
    service.vault.atomic_write(cursor_path, "stale")
    try:
        service.sync()
        assert backend.cursors == [None]
        assert cursor_path.read_text() == "fresh"
        service.sync()
        assert backend.cursors == [None, "fresh"]
    finally:
        service.close()


def test_backend_sync_reindexes_changed_artifact_store_revision(vault, index_conn):
    from mem.storage import LocalArtifactStore

    store = LocalArtifactStore(vault)
    info = store.put("remote/fulltext", b"v1", "text/plain")
    text = ("---\nid: 01A\ncategory: paper\ntitle: Remote\n"
            "created: 2026-07-01T00:00:00Z\nupdated: 2026-07-01T00:00:00Z\n"
            "artifacts:\n  - id: fulltext\n    role: full-text\n"
            f"    uri: artifact:remote/fulltext\n    revision: {info.revision}\n"
            "---\nremote\n")

    class Backend:
        reads = 0

        def scan(self, cursor=None):
            return [StoredContent("remote/a", "entity-r1")]

        def read(self, ref):
            self.reads += 1
            return StoredContent(ref, "entity-r1", text)

    backend = Backend()
    sync_backend(vault, backend, index_conn, artifact_store=store)
    assert backend.reads == 1
    store.put("remote/fulltext", b"v2", "text/plain")
    report = sync_backend(vault, backend, index_conn, artifact_store=store)
    assert report.updated == ["remote/a"] and backend.reads == 2
    row = index_conn.execute(
        "SELECT revision FROM artifacts WHERE entity_id='01A'").fetchone()
    assert row["revision"] == hashlib.sha256(b"v2").hexdigest()


def test_rename_updates_path_then_delete_removes_by_id(vault, index_conn):
    we(vault, "papers/attention.md", id="01A")
    sync_vault(vault, index_conn)
    (vault.root / "papers/attention.md").rename(vault.root / "papers/renamed.md")
    r = sync_vault(vault, index_conn)
    assert r.updated == ["papers/renamed.md"] and r.removed == []
    assert get_entity(index_conn, "01A").path == "papers/renamed.md"
    (vault.root / "papers/renamed.md").unlink()
    r = sync_vault(vault, index_conn)
    assert r.removed == ["01A"] and get_entity(index_conn, "01A") is None


def test_files_without_valid_id_frontmatter_are_unmanaged(vault, index_conn):
    vault.atomic_write(vault.root / "notes/plain.md", "just prose\n")
    vault.atomic_write(vault.root / "notes/noid.md", "---\ntitle: No Id\n---\nbody\n")
    report = sync_vault(vault, index_conn)
    assert report.unmanaged == ["notes/noid.md", "notes/plain.md"] and all_entities(index_conn) == []


def test_duplicate_id_first_by_path_wins(vault, index_conn):
    we(vault, "papers/aaa.md", id="01D", title="First")
    we(vault, "papers/zzz.md", id="01D", title="Second")
    report = sync_vault(vault, index_conn)
    assert len(report.errors) == 1 and "papers/zzz.md" in report.errors[0]
    assert report.added == ["papers/aaa.md"] and get_entity(index_conn, "01D").title == "First"


def test_duplicate_project_key_is_contained_during_external_sync(vault, index_conn):
    extra = "project_key: castle\n"
    we(vault, "projects/a.md", id="01A", category="project", title="First", extra=extra)
    we(vault, "projects/b.md", id="01B", category="project", title="Second", extra=extra)
    report = sync_vault(vault, index_conn)
    assert report.added == ["projects/a.md"]
    assert len(report.errors) == 1 and "projects/b.md" in report.errors[0]
    assert get_entity(index_conn, "01A").project_key == "castle"
    assert get_entity(index_conn, "01B") is None


def test_bad_files_are_contained_and_scan_continues(vault, index_conn):
    we(vault, "datasets/keep.md", id="01A", category="dataset", extra="published: 2017-06-12\n")
    we(vault, "papers/badcat.md", id="01B", category="nonsense")  # UnknownCategoryError
    we(vault, "papers/keep.md", id="01C")                         # slug 'keep' -> IntegrityError
    we(vault, "papers/rd.md", id="01D", created="2026-07-01")     # bare req date -> AttributeError
    report = sync_vault(vault, index_conn)  # must not raise
    assert len(report.errors) == 3
    assert all(p in " ".join(report.errors)
               for p in ("papers/badcat.md", "papers/keep.md", "papers/rd.md"))
    assert get_entity(index_conn, "01A").frontmatter["published"] == "2017-06-12"


def test_existing_file_parse_error_retains_last_good_derived_row(vault, index_conn):
    we(vault, "papers/a.md", id="01A", body="last good\n")
    sync_vault(vault, index_conn)
    vault.atomic_write(vault.root / "papers/a.md", "---\ninvalid: [\n")

    report = sync_vault(vault, index_conn)

    assert report.removed == []
    assert report.unmanaged == ["papers/a.md"]
    assert get_entity(index_conn, "01A").title == "T"


def test_crash_mid_index_rolls_back_and_next_sync_recovers(vault, index_conn, monkeypatch):
    we(vault, "papers/a.md", id="01A", body="# Old\n\ngradient descent method\n")
    sync_vault(vault, index_conn)
    rev1 = get_entity(index_conn, "01A").revision
    we(vault, "papers/a.md", id="01A", body="# New\n\neigenvalue decomposition\n")  # would restamp

    def boom(*a, **k):
        raise RuntimeError("crash after upsert_entity, before blocks")
    monkeypatch.setattr("mem.sync.replace_body_blocks", boom)
    report = sync_vault(vault, index_conn)
    assert any("papers/a.md" in e for e in report.errors)      # contained, scan not aborted
    assert get_entity(index_conn, "01A").revision == rev1      # rolled back: OLD revision still stands

    monkeypatch.undo()
    sync_vault(vault, index_conn)                              # next sync must NOT skip the file
    assert get_entity(index_conn, "01A").revision != rev1
    assert search_keyword(index_conn, "eigenvalue")[0].entity_id == "01A"  # blocks + FTS now present


def test_rebuild_restores_truth_from_files(vault, index_conn):
    we(vault, "papers/attention.md", id="01A", title="Attention")
    sync_vault(vault, index_conn)
    index_conn.execute("UPDATE entities SET title = 'CORRUPT' WHERE id = '01A'")
    report = sync_vault(vault, index_conn, rebuild=True)
    assert report.added == ["papers/attention.md"]
    assert get_entity(index_conn, "01A").title == "Attention"
