"""MZ-1 scaffold check: the plugin object satisfies PluginHarness's fail-loud
``.name`` requirement (mem spec §11) even though ``register()`` contributes
nothing yet -- MZ-2 wires the paper.ingested handler and Zotero filing job."""
from mem.testing import PluginHarness

from mem_zotero import plugin


def test_plugin_name_matches_the_entry_point_key():
    assert plugin.name == "zotero"


def test_plugin_registers_cleanly_with_the_harness(tmp_path):
    with PluginHarness(plugin, tmp_path / "vault") as h:
        assert h.name == "zotero"
