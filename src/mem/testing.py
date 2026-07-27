"""In-process plugin test harness (spec §11). ``PluginHarness`` spins a real
``MemService`` against a tmp vault and applies THIS plugin's ``register()``
through the production contribution path -- categories flow into
``vault.registry``, event handlers into the EventBus, job types into the
JobQueue, actions into the ActionRegistry -- so every surface is live under the
same wiring the service uses at startup. Community plugins (and mem-zotero /
mem-paper) drive events, jobs, actions, and HTTP against these real seams.

The plugin object must expose ``.name`` -- the entry-point key the service would
load it under -- so ``ctx.secrets``/``ctx.blobs`` and ``[plugin.<name>]`` config
tables resolve identically to production; the harness owns its isolation and
restores the process-global embedder registry on ``close()``.
"""
from pathlib import Path

from fastapi.testclient import TestClient

from mem.embed import _REGISTRY as _EMBED_REGISTRY
from mem.embed import Embedder
from mem.errors import MemError
from mem.plugins.registry import PluginContext, PluginRegistry
from mem.server.app import create_app
from mem.service import MemService
from mem.vault import Vault


class PluginHarness:
    def __init__(self, plugin, tmp_path: Path, config_toml: str | None = None,
                 embedder: Embedder | None = None):
        # ``plugin.name`` must be the entry-point key (the name the service would
        # load it under) so ctx.secrets/blobs and [plugin.<name>] line up.
        self.name = getattr(plugin, "name", None)
        if not self.name:
            raise MemError("plugin object must expose .name (the entry-point key) for the harness")
        self._embed_prefixes = set(_EMBED_REGISTRY)  # snapshot: close() pops any added since
        Vault.init(tmp_path)
        if config_toml is not None:  # overlay AFTER init so [plugin.X]/[categories.*] apply
            (tmp_path / ".mem" / "config.toml").write_text(config_toml, encoding="utf-8")
        self.service = MemService(tmp_path, embedder=embedder, plugins=False)
        reg = self.service.plugin_registry
        reg._current = self.name  # tag every contribution with its owning plugin
        try:
            plugin.register(reg)
        finally:
            reg._current = None
        self.service.plugins.append(self.name)
        self.service.plugin_contexts[self.name] = PluginContext(self.name, self.service)
        self.service._apply_contributions()  # wire buffered handlers/jobs/actions with ctx
        # a plugin category may be dated -> refresh the service's dated-category set
        self.service.dated_categories = {
            s.name for s in self.service.vault.registry.all() if s.dated}
        self.registry: PluginRegistry = reg
        self.ctx: PluginContext = self.service.plugin_contexts[self.name]

    def emit(self, name: str, payload: dict) -> None:
        self.service.events.emit(name, payload)

    def run_jobs(self) -> None:
        while self.service.jobs.run_once():  # drain due jobs; backoff-requeued ones stop the loop
            pass

    def invoke(self, action_name: str, payload: dict) -> dict:
        return self.service.actions.invoke(action_name, payload)

    def http(self) -> TestClient:
        return TestClient(create_app(self.service))

    def close(self) -> None:
        # own our isolation: drop any embedder prefixes this plugin added to the
        # process-global registry (callers must not clean up manually).
        for prefix in set(_EMBED_REGISTRY) - self._embed_prefixes:
            _EMBED_REGISTRY.pop(prefix, None)
        self.service.close()

    def __enter__(self) -> "PluginHarness":
        return self

    def __exit__(self, *exc) -> None:
        self.close()
