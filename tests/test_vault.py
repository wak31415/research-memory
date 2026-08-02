from datetime import datetime

import pytest

from mem.categories import CategorySpec
from mem.errors import NotFoundError
from mem.vault import Vault

CREATED = datetime(2026, 7, 21, 12, 0, 0)


def test_init_creates_full_layout(tmp_path):
    vault = Vault.init(tmp_path)
    assert isinstance(vault, Vault)
    mem = tmp_path / ".mem"
    assert (mem / "config.toml").is_file()
    assert (mem / "blobs").is_dir()
    assert (mem / ".gitignore").read_text() == "index.db*\nops.db*\n"
    for folder in ("problems", "bugs", "hypotheses", "experiments", "papers", "datasets"):
        assert (tmp_path / folder).is_dir()


def test_init_is_idempotent_and_never_overwrites_edited_config(tmp_path):
    Vault.init(tmp_path)
    config_path = tmp_path / ".mem" / "config.toml"
    config_path.write_text("[vault]\nlink_style = \"markdown\"\n")
    Vault.init(tmp_path)
    assert config_path.read_text() == "[vault]\nlink_style = \"markdown\"\n"


def test_constructor_exposes_root_config_registry(tmp_path):
    vault = Vault(tmp_path)
    assert vault.root == tmp_path
    assert vault.config.vault.link_style == "wikilink"
    assert {s.name for s in vault.registry.all()} == {
        "problem", "bug", "hypothesis", "experiment", "paper", "dataset", "project"}


def test_mem_and_blobs_dirs(tmp_path):
    vault = Vault(tmp_path)
    assert vault.mem_dir() == tmp_path / ".mem"
    assert vault.blobs_dir() == tmp_path / ".mem" / "blobs"


def test_entity_paths_discovers_and_prunes(tmp_path):
    vault = Vault(tmp_path)
    for rel in (
        "problems/a.md", "notes/b.md", "top.md", "problems/a.txt",  # .txt excluded
        "_fulltext/x.md", ".mem/y.md", ".obsidian/z.md", "problems/_drafts/c.md",
    ):
        target = tmp_path / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("x")
    found = list(vault.entity_paths())
    assert found == sorted(found)  # deterministic ordering
    rels = {p.relative_to(tmp_path).as_posix() for p in found}
    assert rels == {"problems/a.md", "notes/b.md", "top.md"}


def test_entity_paths_skips_dot_files(tmp_path):
    vault = Vault(tmp_path)
    for rel in ("problems/real.md", ".hidden.md", "problems/.tmp-attention.md"):
        target = tmp_path / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text("x")
    rels = {p.relative_to(tmp_path).as_posix() for p in vault.entity_paths()}
    assert rels == {"problems/real.md"}


def test_init_writes_lf_bytes(tmp_path):
    Vault.init(tmp_path)
    mem = tmp_path / ".mem"
    assert (mem / ".gitignore").read_bytes() == b"index.db*\nops.db*\n"
    assert b"\r" not in (mem / "config.toml").read_bytes()


def test_path_for_plain(tmp_path):
    vault = Vault(tmp_path)
    spec = CategorySpec(name="paper", external=True)
    assert vault.path_for(spec, "attention", CREATED) == tmp_path / "papers" / "attention.md"


def test_path_for_dated(tmp_path):
    vault = Vault(tmp_path)
    spec = CategorySpec(name="experiment", dated=True)
    expected = tmp_path / "experiments" / "2026-07-21-castle-17.md"
    assert vault.path_for(spec, "castle-17", CREATED) == expected


def test_atomic_write_new_and_overwrite_leaves_no_tmp(tmp_path):
    vault = Vault(tmp_path)
    path = tmp_path / "papers" / "attention.md"
    vault.atomic_write(path, "first")
    assert path.read_text() == "first"
    vault.atomic_write(path, "second")
    assert path.read_text() == "second"
    tmp_siblings = list(path.parent.glob(".tmp-*"))
    assert tmp_siblings == []


def test_atomic_write_leaves_no_tmp_on_failure(tmp_path, monkeypatch):
    vault = Vault(tmp_path)
    path = tmp_path / "papers" / "attention.md"

    def boom(*args, **kwargs):
        raise OSError("replace failed")

    monkeypatch.setattr("mem.vault.os.replace", boom)
    with pytest.raises(OSError):
        vault.atomic_write(path, "data")
    assert list(path.parent.glob(".tmp-*")) == []
    assert not path.exists()


def test_read_document_parses_written_entity(tmp_path):
    vault = Vault(tmp_path)
    path = tmp_path / "papers" / "attention.md"
    vault.atomic_write(path, "---\nid: 01ABC\ntitle: Attention\n---\nbody here\n")
    doc = vault.read_document(path)
    assert doc.frontmatter["title"] == "Attention"
    assert doc.body == "body here\n"


def test_delete_removes_then_missing_raises(tmp_path):
    vault = Vault(tmp_path)
    path = tmp_path / "papers" / "attention.md"
    vault.atomic_write(path, "x")
    vault.delete(path)
    assert not path.exists()
    with pytest.raises(NotFoundError):
        vault.delete(path)
