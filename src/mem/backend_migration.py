"""Safe copy/verify/cutover migrations between canonical storage backends."""
import json
import uuid
from datetime import UTC, datetime
from pathlib import Path

from mem.entity import entity_from_document
from mem.errors import MemError
from mem.frontmatter import parse_document
from mem.storage import ScanBatch


def workspace_id(vault) -> str:
    path = vault.mem_dir() / "workspace-id"
    if not path.exists():
        vault.atomic_write(path, f"{uuid.uuid4()}\n")
    return path.read_text(encoding="utf-8").strip()


def _record_path(vault, migration_id: str) -> Path:
    return vault.mem_dir() / "migrations" / f"{migration_id}.json"


def _semantic(content: str) -> dict:
    entity = entity_from_document(parse_document(content))
    return entity.model_dump(mode="json")


def _verify(source, target, refs: list[str]) -> None:
    for ref in refs:
        before, after = source.read(ref), target.read(ref)
        if before.content is None or after.content is None:
            raise MemError(f"migration verification needs content for '{ref}'")
        left, right = _semantic(before.content), _semantic(after.content)
        for field in ("id", "body", "relations"):
            if left[field] != right[field]:
                raise MemError(f"migration verification failed for {field} in '{ref}'")
        left_artifacts = _artifact_revisions(left["artifacts"], ref, "source")
        right_artifacts = _artifact_revisions(right["artifacts"], ref, "target")
        if left_artifacts != right_artifacts:
            raise MemError(f"migration verification failed for artifact revisions in '{ref}'")
        if left != right:
            raise MemError(f"migration verification failed for content in '{ref}'")


def _artifact_revisions(artifacts: list[dict], ref: str, side: str) -> dict[str, str]:
    revisions = {}
    for artifact in artifacts:
        revision = artifact.get("revision")
        if not isinstance(revision, str) or not revision.strip():
            raise MemError(
                f"migration cannot verify {side} artifact '{artifact['id']}' "
                f"in '{ref}': revision is unresolved")
        revisions[artifact["id"]] = revision
    return revisions


def _snapshot(backend, side: str):
    scanned = backend.scan()
    if isinstance(scanned, ScanBatch):
        if not scanned.complete_snapshot:
            raise MemError(
                f"{side} backend did not provide a complete migration snapshot")
        return [item for item in scanned.items if not item.deleted]
    return list(scanned)


def _cutover(vault, backend: str) -> None:
    path = vault.mem_dir() / "config.toml"
    lines = path.read_text(encoding="utf-8").splitlines(keepends=True)
    in_storage, changed = False, False
    for index, line in enumerate(lines):
        stripped = line.strip()
        if stripped.startswith("[") and stripped.endswith("]"):
            in_storage = stripped == "[storage]"
        elif in_storage and stripped.startswith("backend") and "=" in stripped:
            newline = "\n" if line.endswith("\n") else ""
            lines[index] = f'backend = "{backend}"{newline}'
            changed = True
            break
    if not changed:
        raise MemError("config has no [storage] backend setting")
    vault.atomic_write(path, "".join(lines))


def migrate(vault, source, target, *, source_name: str, target_name: str,
            copy: bool, verify: bool, cutover: bool) -> dict:
    if not (copy and verify and cutover):
        raise MemError("migration requires --copy --verify --cutover")
    if source_name == target_name:
        raise MemError("source and target backends must differ")
    if {source_name, target_name} == {"file", "obsidian"}:
        raise MemError("file and obsidian use the same physical storage")
    items = _snapshot(source, "source")
    refs, revisions = [item.ref for item in items], {item.ref: item.revision for item in items}
    existing = {item.ref for item in _snapshot(target, "target")}
    for item in items:
        stored = source.read(item.ref)
        if stored.content is None:
            raise MemError(f"source returned no content for '{item.ref}'")
        if item.ref in existing:
            if _semantic(target.read(item.ref).content or "") != _semantic(stored.content):
                raise MemError(f"target already contains different content at '{item.ref}'")
        else:
            target.create(item.ref, stored.content)
    _verify(source, target, refs)
    migration_id = uuid.uuid4().hex
    record = {
        "id": migration_id, "workspace_id": workspace_id(vault),
        "source": source_name, "target": target_name, "refs": revisions,
        "created": datetime.now(UTC).isoformat(), "verified": True,
        "cutover": False, "cleaned": False,
    }
    record_path = _record_path(vault, migration_id)
    vault.atomic_write(record_path, json.dumps(record, indent=2, sort_keys=True) + "\n")
    _cutover(vault, target_name)
    record["cutover"] = True
    vault.atomic_write(record_path, json.dumps(record, indent=2, sort_keys=True) + "\n")
    command = (
        f"mem backend cleanup --migration {migration_id} --source "
        f"--confirm {record['workspace_id']}"
    )
    return {"migration_id": migration_id, "copied": len(refs), "verified": len(refs),
            "backend": target_name, "cleanup_command": command}


def cleanup(vault, source, *, migration_id: str, confirm: str, source_flag: bool) -> dict:
    if not source_flag:
        raise MemError("cleanup requires --source")
    path = _record_path(vault, migration_id)
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise MemError(f"unknown migration '{migration_id}'") from exc
    expected = workspace_id(vault)
    if confirm != expected or record["workspace_id"] != expected:
        raise MemError("workspace confirmation does not match")
    if not record.get("cutover"):
        raise MemError("migration did not complete cutover; cleanup refused")
    if record.get("cleaned"):
        return {"migration_id": migration_id, "deleted": 0, "already_cleaned": True}
    for ref, revision in record["refs"].items():
        current = source.read(ref)
        if current.revision != revision:
            raise MemError(f"source changed since migration at '{ref}'; cleanup refused")
    for ref, revision in record["refs"].items():
        source.delete(ref, revision)
    record["cleaned"] = True
    vault.atomic_write(path, json.dumps(record, indent=2, sort_keys=True) + "\n")
    return {"migration_id": migration_id, "deleted": len(record["refs"]),
            "already_cleaned": False}
