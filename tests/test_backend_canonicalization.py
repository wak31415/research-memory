from mem.revision import compute_revision
from mem.service import MemService
from mem.storage import FileStorageBackend


class CanonicalizingBackend(FileStorageBackend):
    @staticmethod
    def canonical(content: str) -> str:
        return content.rstrip() + "\n\nBackend canonical form.\n"

    def create(self, ref: str, content: str):
        return super().create(ref, self.canonical(content))

    def replace(self, ref: str, content: str, if_revision: str):
        return super().replace(ref, self.canonical(content), if_revision)


def test_write_returns_and_indexes_backend_canonical_revision(tmp_path):
    service = MemService(tmp_path / "vault", embedder=None, plugins=False)
    service.storage = CanonicalizingBackend(service.vault)
    try:
        saved = service.save(category="paper", title="Canonical", body="Input body")
        stored = service.storage.read(saved.path)
        assert saved.revision == stored.revision == compute_revision(stored.content)
        assert service.read(saved.id).body.endswith("Backend canonical form.\n")
        assert service.search("canonical form")[0].entity_id == saved.id
        op = service.ops.execute(
            "SELECT after_revision FROM oplog ORDER BY id DESC LIMIT 1"
        ).fetchone()
        assert op["after_revision"] == stored.revision
    finally:
        service.close()
