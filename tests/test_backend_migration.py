import hashlib
import json

import pytest

from mem.backend_migration import cleanup, migrate
from mem.errors import MemError
from mem.storage import ScanBatch, StoredContent
from mem.vault import Vault


TEXT = """\
---
id: 01TESTPAPER0000000000000000
category: paper
title: Test
created: 2026-01-01T00:00:00Z
updated: 2026-01-01T00:00:00Z
relations:
  - {type: references, target: 01OTHER000000000000000000}
artifacts:
  - id: source-pdf
    role: source
    uri: artifact:papers/test/source-pdf
    revision: abc123
---
Body.
"""


class Backend:
    def __init__(self, values=None):
        self.values = dict(values or {})

    @staticmethod
    def revision(content):
        return hashlib.sha256(content.encode()).hexdigest()

    def scan(self):
        return [
            StoredContent(ref, self.revision(content))
            for ref, content in sorted(self.values.items())
        ]

    def read(self, ref):
        content = self.values[ref]
        return StoredContent(ref, self.revision(content), content)

    def create(self, ref, content):
        self.values[ref] = content
        return self.read(ref)

    def delete(self, ref, if_revision):
        assert self.read(ref).revision == if_revision
        del self.values[ref]


def test_copy_verify_cutover_keeps_source_and_prints_cleanup(tmp_path):
    vault = Vault.init(tmp_path / "vault")
    source, target = Backend({"papers/test.md": TEXT}), Backend()
    result = migrate(
        vault, source, target, source_name="file", target_name="notion",
        copy=True, verify=True, cutover=True,
    )
    assert source.values == target.values
    assert result["copied"] == result["verified"] == 1
    assert f"--migration {result['migration_id']} --source --confirm " in (
        result["cleanup_command"]
    )
    assert 'backend = "notion"' in (vault.mem_dir() / "config.toml").read_text()

def test_migration_requires_all_explicit_phases(tmp_path):
    vault = Vault.init(tmp_path / "vault")
    with pytest.raises(MemError, match="--copy --verify --cutover"):
        migrate(
            vault, Backend(), Backend(), source_name="file", target_name="notion",
            copy=True, verify=False, cutover=True,
        )


@pytest.mark.parametrize(("source", "target"), [("file", "obsidian"), ("obsidian", "file")])
def test_migration_rejects_aliases_of_same_physical_store(tmp_path, source, target):
    vault = Vault.init(tmp_path / "vault")
    with pytest.raises(MemError, match="same physical storage"):
        migrate(
            vault, Backend(), Backend(), source_name=source, target_name=target,
            copy=True, verify=True, cutover=True,
        )


def test_cleanup_requires_confirmation_and_unchanged_source(tmp_path):
    vault = Vault.init(tmp_path / "vault")
    source = Backend({"papers/test.md": TEXT})
    result = migrate(
        vault, source, Backend(), source_name="file", target_name="notion",
        copy=True, verify=True, cutover=True,
    )
    with pytest.raises(MemError, match="confirmation"):
        cleanup(
            vault, source, migration_id=result["migration_id"],
            confirm="wrong", source_flag=True,
        )
    source.values["papers/test.md"] = TEXT + "\nchanged"
    workspace = result["cleanup_command"].rsplit(" ", 1)[-1]
    with pytest.raises(MemError, match="source changed"):
        cleanup(
            vault, source, migration_id=result["migration_id"],
            confirm=workspace, source_flag=True,
        )
    assert source.values


def test_cleanup_deletes_only_recorded_source_revisions(tmp_path):
    vault = Vault.init(tmp_path / "vault")
    source = Backend({"papers/test.md": TEXT})
    result = migrate(
        vault, source, Backend(), source_name="file", target_name="notion",
        copy=True, verify=True, cutover=True,
    )
    workspace = result["cleanup_command"].rsplit(" ", 1)[-1]
    cleaned = cleanup(
        vault, source, migration_id=result["migration_id"],
        confirm=workspace, source_flag=True,
    )
    assert cleaned["deleted"] == 1
    assert source.values == {}
    again = cleanup(
        vault, source, migration_id=result["migration_id"],
        confirm=workspace, source_flag=True,
    )
    assert again["already_cleaned"] is True


def test_cleanup_refuses_a_migration_without_completed_cutover(tmp_path):
    vault = Vault.init(tmp_path / "vault")
    source = Backend({"papers/test.md": TEXT})
    result = migrate(
        vault, source, Backend(), source_name="file", target_name="notion",
        copy=True, verify=True, cutover=True,
    )
    path = vault.mem_dir() / "migrations" / f"{result['migration_id']}.json"
    record = json.loads(path.read_text())
    record["cutover"] = False
    path.write_text(json.dumps(record))
    workspace = result["cleanup_command"].rsplit(" ", 1)[-1]
    with pytest.raises(MemError, match="did not complete cutover"):
        cleanup(
            vault, source, migration_id=result["migration_id"],
            confirm=workspace, source_flag=True,
        )
    assert source.values


def test_verification_catches_artifact_revision_mismatch(tmp_path):
    vault = Vault.init(tmp_path / "vault")

    class CorruptingBackend(Backend):
        def create(self, ref, content):
            return super().create(ref, content.replace("abc123", "different"))

    with pytest.raises(MemError, match="target already|artifact revisions"):
        migrate(
            vault, Backend({"papers/test.md": TEXT}), CorruptingBackend(),
            source_name="file", target_name="notion",
            copy=True, verify=True, cutover=True,
        )
    assert 'backend = "file"' in (vault.mem_dir() / "config.toml").read_text()


def test_verification_refuses_unresolved_artifact_revisions(tmp_path):
    vault = Vault.init(tmp_path / "vault")
    unresolved = TEXT.replace("    revision: abc123\n", "")

    with pytest.raises(MemError, match="revision is unresolved"):
        migrate(
            vault, Backend({"papers/test.md": unresolved}), Backend(),
            source_name="file", target_name="notion",
            copy=True, verify=True, cutover=True,
        )

    assert 'backend = "file"' in (vault.mem_dir() / "config.toml").read_text()


def test_migration_consumes_complete_scan_batches(tmp_path):
    vault = Vault.init(tmp_path / "vault")

    class BatchBackend(Backend):
        def scan(self, cursor=None):
            assert cursor is None
            return ScanBatch(super().scan(), cursor="snapshot", complete_snapshot=True)

    result = migrate(
        vault, BatchBackend({"papers/test.md": TEXT}), BatchBackend(),
        source_name="file", target_name="notion",
        copy=True, verify=True, cutover=True,
    )
    assert result["copied"] == result["verified"] == 1


def test_migration_refuses_incremental_scan_batch(tmp_path):
    vault = Vault.init(tmp_path / "vault")

    class IncrementalBackend(Backend):
        def scan(self, cursor=None):
            return ScanBatch(super().scan(), cursor="event", complete_snapshot=False)

    with pytest.raises(MemError, match="complete migration snapshot"):
        migrate(
            vault, IncrementalBackend({"papers/test.md": TEXT}), Backend(),
            source_name="file", target_name="notion",
            copy=True, verify=True, cutover=True,
        )
