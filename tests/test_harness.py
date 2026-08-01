"""In-process PluginHarness (spec §11): applies a plugin's register() through the
real contribution path and drives categories, events, jobs, actions, and HTTP
against a tmp vault -- the seam community plugins (and mem-zotero/mem-paper) test
against."""
import types

import pytest
from pydantic import BaseModel

from mem.actions import ActionSpec
from mem.categories import CategorySpec
from mem.embed import _REGISTRY as EMBED_REGISTRY
from mem.errors import MemError
from mem.testing import PluginHarness

CONFIG = '[plugin.demo]\napi_key = "secret-123"\n'


class Greet(BaseModel):
    name: str


class Greeting(BaseModel):
    text: str
    by: str


class DemoPlugin:
    """Exercises every contribution surface: a dated category, an event handler,
    a job type, and an inline + a job action -- all owned by plugin name 'demo'."""
    name = "demo"

    def __init__(self):
        self.events_seen: list = []
        self.jobs_seen: list = []

    def register(self, reg):
        reg.add_category(CategorySpec(name="widget", dated=True))
        reg.on_event("entity.saved",
                     lambda p, ctx: self.events_seen.append((p["slug"], ctx.name)))
        reg.add_job_type("demo.reindex",
                         lambda p, ctx: self.jobs_seen.append((p, ctx.name)))
        reg.add_action(ActionSpec(
            name="demo.greet", input_model=Greet, output_model=Greeting,
            handler=lambda inp, ctx: Greeting(text=f"hi {inp.name}", by=ctx.name)))
        reg.add_action(ActionSpec(
            name="demo.enqueue", mode="job", input_model=Greet,
            handler=lambda inp, ctx: self.jobs_seen.append(("action", inp.name, ctx.name))))


def test_harness_applies_register_through_the_real_contribution_path(tmp_path):
    plugin = DemoPlugin()
    with PluginHarness(plugin, tmp_path / "vault", config_toml=CONFIG) as h:
        # config overlay landed after Vault.init -> [plugin.demo] readable via ctx
        assert h.ctx.name == "demo"
        assert h.ctx.secrets.get("api_key") == "secret-123"
        # plugin-contributed dated category is live: a dated save works
        r = h.service.save(category="widget", title="First Widget")
        assert r.created and "widget" in h.service.dated_categories
        # the save emitted entity.saved -> plugin handler fired with its own ctx,
        # and the bus logged an ok outcome
        assert (r.slug, "demo") in plugin.events_seen
        assert any(e["name"] == "entity.saved" and e["outcome"] == "ok"
                   for e in h.service.events.recent())
        # emit drives a registered handler directly too
        h.emit("entity.saved", {"slug": "x", "id": "i", "category": "widget",
                                "revision": "r", "created": False, "actor": "user"})
        assert ("x", "demo") in plugin.events_seen
        # inline action: invoke returns the declared output shape
        assert h.invoke("demo.greet", {"name": "ada"}) == {"text": "hi ada", "by": "demo"}
        # job action returns a handle; run_jobs drains it (handler runs with ctx)
        assert "job_id" in h.invoke("demo.enqueue", {"name": "bob"})
        # plugin job type is runnable through the shared queue
        h.service.jobs.enqueue("demo.reindex", {"n": 1})
        h.run_jobs()
        assert ("action", "bob", "demo") in plugin.jobs_seen
        assert ({"n": 1}, "demo") in plugin.jobs_seen
        # http() serves the live action registry
        assert "demo.greet" in [a["name"] for a in h.http().get("/actions").json()]
        assert h.registry is h.service.plugin_registry

    # close() released the vault's connections: a second harness on the same
    # tmp_path spins up cleanly against the persisted vault
    with PluginHarness(DemoPlugin(), tmp_path / "vault", config_toml=CONFIG) as h2:
        assert h2.invoke("demo.greet", {"name": "z"}) == {"text": "hi z", "by": "demo"}


def test_http_action_route_threads_scope_and_404s_unknown(tmp_path):
    """Folded-in HTTP checks: POST /actions/{name} carries the auth scope +
    idempotency key into invoke (parity with core mutations), and an unknown
    action 404s through the app's NotFoundError handler."""
    with PluginHarness(DemoPlugin(), tmp_path / "vault") as h:
        client = h.http()
        headers = {"idempotency-key": "k1"}
        j1 = client.post("/actions/demo.enqueue", json={"name": "bob"}, headers=headers).json()
        j2 = client.post("/actions/demo.enqueue", json={"name": "bob"}, headers=headers).json()
        assert j1 == j2 and "job_id" in j1  # replayed under the threaded scope + key
        assert client.post("/actions/nope.missing", json={}).status_code == 404


def test_harness_requires_a_named_plugin(tmp_path):
    with pytest.raises(MemError, match="entry-point key"):
        PluginHarness(types.SimpleNamespace(register=lambda reg: None), tmp_path / "v")


def test_close_restores_the_global_embedder_registry(tmp_path):
    class EmbedPlugin:
        name = "emb"
        def register(self, reg):
            reg.add_embedder("harnessdummy", lambda spec: types.SimpleNamespace(
                model_id=spec, dims=1, embed=lambda ts: [[0.0]] * len(ts)))
    with PluginHarness(EmbedPlugin(), tmp_path / "vault") as h:
        assert "harnessdummy" in EMBED_REGISTRY  # live inside the harness
        assert h.name == "emb"
    assert "harnessdummy" not in EMBED_REGISTRY  # close() owns the cleanup
