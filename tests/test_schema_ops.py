import pytest

from mem.errors import MemError
from mem.service import MemService
from mem.vault import Vault


def test_schema_operations_dispatch_portable_schema(tmp_path):
    root = tmp_path / "vault"
    Vault.init(root)
    svc = MemService(root, embedder=None, plugins=False)

    class Backend:
        def schema_diff(self, portable):
            return {"categories": sorted(portable["categories"])}

        def schema_apply(self, portable):
            return {"applied": len(portable["categories"])}

        def reconcile_presentation(self):
            return {"changed": ["_dashboards/Home.md"]}

        def schema_import(self, portable):
            return {
                **portable,
                "categories": {**portable["categories"], "design": {"folder": "designs"}},
                "relations": [{"type": "implements", "source": "design", "target": "experiment"}],
            }

        def schema_repair(self, portable, confirmed=False):
            return {"repaired": confirmed}

    svc.storage = Backend()
    assert "paper" in svc.schema_diff()["categories"]
    applied = svc.schema_apply()
    assert applied["applied"] == 7
    assert applied["presentation"] == {"changed": ["_dashboards/Home.md"]}
    imported = svc.schema_import()
    assert imported["imported_categories"] == ["design"]
    assert imported["imported_relations"] == 1
    reloaded = __import__("mem.config", fromlist=["load_config"]).load_config(root)
    assert "design" in reloaded.categories
    assert reloaded.relations.declared[0].type == "implements"
    with pytest.raises(MemError, match="confirmation"):
        svc.schema_repair(confirmed=False)
    assert svc.schema_repair(confirmed=True) == {"repaired": True}
    svc.close()


def test_portable_schema_exports_the_whole_relation_vocabulary(tmp_path):
    """Issue #118: a fresh vault ships shapes for the suggested vocabulary, so a
    backend that provisions the portable schema can hold every documented link."""
    root = tmp_path / "vault"
    Vault.init(root)
    svc = MemService(root, embedder=None, plugins=False)
    shapes = {(s["type"], s["source"], s["target"]) for s in svc.portable_schema()["relations"]}
    assert {("addresses", "hypothesis", "problem"), ("addresses", "experiment", "problem"),
            ("tests", "experiment", "hypothesis"), ("resolves", "bug", "problem"),
            ("based-on", "paper", "hypothesis"), ("based-on", "hypothesis", "paper"),
            ("references", "paper", "dataset"), ("relates-to", "dataset", "project")} <= shapes
    added = svc.schema_category_add("decision", status=["proposed", "accepted"])
    grown = {(s["type"], s["source"], s["target"]) for s in svc.portable_schema()["relations"]}
    assert added["name"] == "decision"
    assert ("addresses", "decision", "problem") in grown  # a new category joins the vocabulary
    svc.close()


def test_schema_import_only_records_shapes_the_vocabulary_does_not_cover(tmp_path):
    """Importing a backend's shapes must not copy the whole vocabulary into config."""
    root = tmp_path / "vault"
    Vault.init(root)
    svc = MemService(root, embedder=None, plugins=False)

    class Backend:
        def schema_import(self, portable):
            return {**portable, "relations": [
                {"type": "tests", "source": "experiment", "target": "hypothesis"},
                {"type": "cites", "source": "paper", "target": "paper"},
            ]}

    svc.storage = Backend()
    assert svc.schema_import()["imported_relations"] == 1
    declared = [(s.type, s.source, s.target) for s in svc.vault.config.relations.declared]
    assert declared == [("cites", "paper", "paper")]
    svc.close()
