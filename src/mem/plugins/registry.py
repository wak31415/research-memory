"""Plugin registry + runtime context (spec §11). A plugin package exposes a
``mem.plugins`` entry point whose object has ``.register(registry)`` and may
contribute categories, relation types, embedders, event handlers, job types, and
actions (opaque until Task 48). Each loaded plugin gets a ``PluginContext``."""
import logging
import os
from importlib.metadata import entry_points
from pathlib import Path
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, Callable

from mem.categories import CategorySpec
from mem.embed import register_embedder
from mem.errors import MemError

if TYPE_CHECKING:
    from mem.service import MemService


class PluginRegistry:
    """Routes plugin contributions to the live vault/events/jobs/embedder targets."""

    def __init__(self, categories, events, jobs):
        self._categories = categories  # CategoryRegistry (vault.registry)
        self._events = events          # EventBus
        self._jobs = jobs              # JobQueue
        self._current: str | None = None  # plugin whose register() is running now
        self.relation_types: list[str] = []
        self.actions: list[Any] = []       # (plugin, ActionSpec)
        self.event_handlers: list[Any] = []  # (plugin, name, handler, handler_name)
        self.job_types: list[Any] = []       # (plugin, job_type, handler)

    def add_category(self, spec: CategorySpec) -> None:
        self._categories.add(spec)  # DuplicateCategoryError on a name clash

    def add_relation_types(self, *names: str) -> None:
        self.relation_types.extend(names)

    def add_action(self, spec: Any) -> None:  # ActionSpec; wired in service after contexts exist
        self.actions.append((self._current, spec))

    def add_embedder(self, prefix: str, factory: Callable[[str], Any]) -> None:
        register_embedder(prefix, factory)  # -> global embedder provider registry

    def add_job_type(self, job_type: str, handler: Callable[[dict], None]) -> None:
        self.job_types.append((self._current, job_type, handler))  # ctx-wrapped in service

    def on_event(self, name: str, handler: Callable[[dict], None],
                 handler_name: str | None = None) -> None:
        """Register a handler for event ``name``. Handlers run synchronously on the
        write path (inside the single-writer lock), so a handler MUST NOT call a write
        verb (``ctx.entities.save``/``link``/...) synchronously -- that would re-enter
        the non-reentrant lock and is refused with an error. To react with a write,
        enqueue a job via ``ctx.jobs`` instead."""
        self.event_handlers.append((self._current, name, handler, handler_name))


def load_plugins(registry: PluginRegistry, group: str = "mem.plugins") -> list[str]:
    """Run each entry point's ``.register(registry)``; a failure aborts startup
    with a MemError naming the plugin. Returns the loaded plugin names."""
    loaded: list[str] = []
    for ep in entry_points(group=group):
        registry._current = ep.name  # tag every contribution with its owning plugin
        try:
            ep.load().register(registry)
        except Exception as exc:
            raise MemError(f"plugin '{ep.name}' failed to register: {exc}") from exc
        loaded.append(ep.name)
    registry._current = None
    return loaded


class _Secrets:  # a plugin's [plugin.<name>] config table plus a process-env helper
    def __init__(self, table: dict, configured: bool):
        self._table = table
        self.configured = configured  # True iff the vault declares a [plugin.<name>] table

    def get(self, key: str, default: Any = None) -> Any:
        return self._table.get(key, default)

    def env(self, key: str, default: str | None = None) -> str | None:
        return os.environ.get(key, default)


class PluginContext:
    """Runtime access for a plugin's handlers/jobs (spec §11): service-bound
    entity/relation verbs, shared events/jobs, a lazy ``.mem/blobs/<name>/``, secrets.

    Write-path event handlers must not call the entity/relation verbs synchronously
    (the write lock is not reentrant -- a synchronous nested write is refused); enqueue
    a job via ``self.jobs`` to react with a write instead. Job handlers may write freely."""

    def __init__(self, name: str, service: "MemService"):
        self.name = name
        self._service = service
        self.entities = SimpleNamespace(save=service.save, read=service.read,
                                        list=service.list, search=service.search)
        self.relations = SimpleNamespace(
            link=service.link,
            unlink=lambda *a, **k: service.link(*a, remove=True, **k))
        self.artifacts = SimpleNamespace(attach=service.attach_artifact,
                                         read=service.read_artifact,
                                         put=service.artifact_store.put,
                                         open=service.artifact_store.open,
                                         stat=service.artifact_store.stat,
                                         delete=service.artifact_store.delete)
        self.presentation = SimpleNamespace(put=service.put_inline_asset)
        self.events = service.events
        self.jobs = service.jobs
        self.logger = logging.getLogger(f"mem.plugin.{name}")

    @property
    def blobs(self) -> Path:
        path = self._service.vault.blobs_dir() / self.name
        path.mkdir(parents=True, exist_ok=True)  # lazy: created on first access
        return path

    @property
    def secrets(self) -> _Secrets:
        plugin_config = self._service.vault.config.plugin
        return _Secrets(plugin_config.get(self.name, {}), self.name in plugin_config)
