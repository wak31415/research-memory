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

        def schema_import(self, portable):
            return {"imported": []}

        def schema_repair(self, portable, confirmed=False):
            return {"repaired": confirmed}

    svc.storage = Backend()
    assert "paper" in svc.schema_diff()["categories"]
    assert svc.schema_apply()["applied"] == 6
    assert svc.schema_import() == {"imported": []}
    with pytest.raises(MemError, match="confirmation"):
        svc.schema_repair(confirmed=False)
    assert svc.schema_repair(confirmed=True) == {"repaired": True}
    svc.close()
