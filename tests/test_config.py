import pytest
from pydantic import ValidationError

from mem.config import DEFAULT_CONFIG_TOML, load_config

FULL_TOML = """
[vault]
link_style = "markdown"

[server]
host = "0.0.0.0"
port = 9999
token = "secret"

[search]
embedder = "openai:text-embedding-3-small"

[relations]
suggested = ["custom"]
max_traversal_depth = 3

[categories.problem]
status = ["open", "resolved"]

[plugin.zotero]
library_id = "1234567"
api_key_env = "ZOTERO_API_KEY"
"""

def _write(tmp_path, text):
    mem_dir = tmp_path / ".mem"
    mem_dir.mkdir()
    (mem_dir / "config.toml").write_text(text)
    return tmp_path

def test_missing_file_yields_all_defaults(tmp_path):
    cfg = load_config(tmp_path)
    assert (cfg.storage.backend, cfg.storage.sync_interval_seconds) == ("file", 300)
    assert cfg.storage.notion.parent_page_id_env == "NOTION_PARENT_PAGE_ID"
    assert cfg.artifacts.backend == "local"
    assert cfg.vault.link_style == "wikilink"
    assert (cfg.server.host, cfg.server.port, cfg.server.token) == ("127.0.0.1", 6363, "")
    assert cfg.search.embedder == "local:BAAI/bge-small-en-v1.5"
    assert cfg.relations.suggested == [
        "addresses", "tests", "resolves", "based-on", "references", "relates-to",
    ]
    assert cfg.relations.max_traversal_depth == 5
    assert cfg.categories == {} and cfg.plugin == {}

def test_full_parse_every_section_and_plugin_passthrough(tmp_path):
    root = _write(tmp_path, FULL_TOML)
    cfg = load_config(root)
    assert cfg.vault.link_style == "markdown"
    assert (cfg.server.host, cfg.server.port, cfg.server.token) == ("0.0.0.0", 9999, "secret")
    assert cfg.search.embedder == "openai:text-embedding-3-small"
    assert cfg.relations.suggested == ["custom"] and cfg.relations.max_traversal_depth == 3
    assert cfg.categories["problem"] == {"status": ["open", "resolved"]}
    assert cfg.plugin["zotero"] == {"library_id": "1234567", "api_key_env": "ZOTERO_API_KEY"}

def test_default_config_toml_round_trips_to_defaults_and_presets(tmp_path):
    root = _write(tmp_path, DEFAULT_CONFIG_TOML)
    cfg = load_config(root)
    assert cfg.vault.link_style == "wikilink"
    assert cfg.server.port == 6363
    assert cfg.plugin == {}
    assert set(cfg.categories) == {
        "problem", "bug", "hypothesis", "experiment", "paper", "dataset", "project",
    }
    assert cfg.categories["problem"] == {"status": ["open", "resolved"]}
    assert cfg.categories["bug"] == {"status": ["open", "fixed"]}
    assert cfg.categories["hypothesis"] == {
        "status": ["untested", "testing", "supported", "refuted"], "folder": "hypotheses",
    }
    assert cfg.categories["experiment"] == {
        "dated": True,
        "status": ["open", "thinking", "running", "need-input", "done"],
        "default_status": "open",
    }
    assert cfg.categories["paper"] == {"external": True}
    assert cfg.categories["dataset"] == {"external": True}
    assert cfg.categories["project"] == {
        "status": ["active", "paused", "archived"], "default_status": "active",
    }

def test_invalid_port_raises_validation_error(tmp_path):
    _write(tmp_path, '[server]\nport = "abc"\n')
    with pytest.raises(ValidationError):
        load_config(tmp_path)

def test_negative_sync_interval_is_rejected(tmp_path):
    _write(tmp_path, "[storage]\nsync_interval_seconds = -1\n")
    with pytest.raises(ValidationError):
        load_config(tmp_path)

def test_declared_relation_shapes_parse(tmp_path):
    root = _write(tmp_path, '[[relations.declared]]\ntype="tests"\n'
                  'source="experiment"\ntarget="hypothesis"\n')
    shape = load_config(root).relations.declared[0]
    assert (shape.type, shape.source, shape.target) == ("tests", "experiment", "hypothesis")

def test_suggested_vocabulary_is_enforceable_between_any_two_categories(tmp_path):
    """Issue #118: the suggested vocabulary is the vault's relation contract, so
    every suggested type is a usable shape between any two declared categories."""
    root = _write(tmp_path, DEFAULT_CONFIG_TOML)
    cfg = load_config(root)
    shapes = {(s.type, s.source, s.target) for s in cfg.relations.shapes(cfg.categories)}
    for shape in (("addresses", "hypothesis", "problem"), ("tests", "experiment", "hypothesis"),
                  ("resolves", "bug", "problem"), ("based-on", "paper", "experiment"),
                  ("references", "paper", "dataset"), ("relates-to", "project", "paper")):
        assert shape in shapes
    assert len(shapes) == len(cfg.relations.suggested) * len(cfg.categories) ** 2

def test_declared_shapes_add_custom_typing_and_an_empty_vocabulary_restricts(tmp_path):
    root = _write(tmp_path, '[relations]\nsuggested = []\n\n[categories.paper]\nexternal = true\n'
                  '\n[[relations.declared]]\ntype="cites"\nsource="paper"\ntarget="paper"\n')
    cfg = load_config(root)
    assert [(s.type, s.source, s.target) for s in cfg.relations.shapes(cfg.categories)] == [
        ("cites", "paper", "paper")]

def test_declared_shapes_are_not_duplicated_by_the_vocabulary(tmp_path):
    root = _write(tmp_path, DEFAULT_CONFIG_TOML + '\n[[relations.declared]]\ntype="tests"\n'
                  'source="experiment"\ntarget="hypothesis"\n')
    cfg = load_config(root)
    shapes = [(s.type, s.source, s.target) for s in cfg.relations.shapes(cfg.categories)]
    assert shapes.count(("tests", "experiment", "hypothesis")) == 1

def test_unknown_keys_ignored(tmp_path):
    _write(tmp_path, '[vault]\nlink_style = "wikilink"\nbogus = "nope"\n')
    cfg = load_config(tmp_path)
    assert cfg.vault.link_style == "wikilink"
    assert not hasattr(cfg.vault, "bogus")


def test_default_embedder_names_its_huggingface_org():
    """sentence-transformers resolves a bare model id under its own org, which
    does not host bge-small, so an org-less default 404s and mem serve dies."""
    from mem.config import DEFAULT_CONFIG_TOML, SearchSection

    prefix, _, model = SearchSection().embedder.partition(":")
    assert prefix == "local" and "/" in model
    assert f"embedder = \"local:{model}\"" in DEFAULT_CONFIG_TOML
