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
