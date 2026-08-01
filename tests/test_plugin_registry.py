"""Plugin registry (spec §11): entry-point discovery, contribution surfaces, and
per-plugin runtime context. Entry points are faked via monkeypatch -- no pip."""
import types

import pytest

from mem.categories import CategorySpec
from mem.embed import _REGISTRY as EMBED_REGISTRY, get_embedder
from mem.errors import MemError
from mem.plugins.registry import PluginContext
from mem.service import MemService
from mem.vault import Vault


def _fake_eps(monkeypatch, **plugins):
    """Install fake ``mem.plugins`` entry points: name -> plugin object."""
    eps = [types.SimpleNamespace(name=n, load=lambda o=obj: o) for n, obj in plugins.items()]
    monkeypatch.setattr("mem.plugins.registry.entry_points",
                        lambda group: eps if group == "mem.plugins" else [])


def test_load_plugins_applies_every_contribution_surface(monkeypatch, tmp_path):
    fired = []
    class Plug:
        def register(self, reg):
            reg.add_category(CategorySpec(name="sweep", dated=True))
            reg.add_relation_types("sweeps", "tunes")
            reg.add_embedder("dummy", lambda spec: types.SimpleNamespace(
                model_id=spec, dims=1, embed=lambda ts: [[0.0]] * len(ts)))
            # handlers now receive (payload, ctx) -- ctx is the owning plugin's context
            reg.on_event("entity.saved", lambda p, ctx: fired.append((p["slug"], ctx.name)))
            reg.add_job_type("reindex", lambda p, ctx: fired.append(("job", p, ctx.name)))
    _fake_eps(monkeypatch, sweep=Plug())
    svc = MemService(tmp_path / "vault", embedder=None)
    try:
        assert svc.plugins == ["sweep"]
        r = svc.save(category="sweep", title="First Sweep")  # category usable before any save
        assert r.created and "sweep" in svc.dated_categories
        assert (r.slug, "sweep") in fired  # event handler fired with its plugin's ctx
        assert {"sweeps", "tunes"} <= set(svc.plugin_registry.relation_types)
        svc.jobs.enqueue("reindex", {"n": 1})  # job type runnable through the shared queue
        assert svc.jobs.run_once() is True and ("job", {"n": 1}, "sweep") in fired
        assert get_embedder("dummy:x").model_id == "dummy:x"  # embedder prefix resolves
    finally:
        EMBED_REGISTRY.pop("dummy", None)
        svc.close()


def test_failing_plugin_aborts_startup_with_memerror_naming_it(monkeypatch, tmp_path):
    class Bad:
        def register(self, reg):
            raise RuntimeError("boom")
    _fake_eps(monkeypatch, wonky=Bad())
    with pytest.raises(MemError, match="wonky"):
        MemService(tmp_path / "vault", embedder=None)


def test_plugins_false_skips_loading(monkeypatch, tmp_path):
    class Plug:
        def register(self, reg):
            reg.add_category(CategorySpec(name="sweep"))
    _fake_eps(monkeypatch, sweep=Plug())
    svc = MemService(tmp_path / "vault", embedder=None, plugins=False)
    try:
        assert svc.plugins == []
        with pytest.raises(MemError):  # category was never registered
            svc.save(category="sweep", title="Nope")
    finally:
        svc.close()


def test_context_blobs_created_lazily_and_secrets_read_plugin_config(tmp_path):
    root = tmp_path / "vault"
    Vault.init(root)
    (root / ".mem" / "config.toml").write_text(
        '[plugin.zotero]\napi_key = "secret-123"\n', encoding="utf-8")
    svc = MemService(root, embedder=None)
    try:
        ctx = PluginContext("zotero", svc)
        blobs = svc.vault.blobs_dir() / "zotero"
        assert not blobs.exists()  # not created until accessed
        assert ctx.blobs == blobs and blobs.is_dir()
        assert ctx.entities.save == svc.save  # facade binds service verbs
        assert ctx.presentation.put == svc.put_inline_asset
        assert ctx.secrets.get("api_key") == "secret-123"
        assert ctx.secrets.get("missing", "d") == "d"
        assert ctx.secrets.configured is True
    finally:
        svc.close()


def test_context_secrets_not_configured_when_plugin_table_absent(tmp_path):
    root = tmp_path / "vault"
    Vault.init(root)  # default config.toml has no [plugin.zotero] table
    svc = MemService(root, embedder=None)
    try:
        ctx = PluginContext("zotero", svc)
        assert ctx.secrets.configured is False
    finally:
        svc.close()
