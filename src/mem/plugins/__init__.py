"""Plugin system: entry-point discovery, contribution registry, runtime context."""
from mem.plugins.registry import PluginContext, PluginRegistry, load_plugins

__all__ = ["PluginContext", "PluginRegistry", "load_plugins"]
