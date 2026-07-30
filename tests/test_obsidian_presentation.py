from ruamel.yaml import YAML
import pytest

from mem.errors import MemError
from mem.obsidian import ObsidianStorageBackend


def _project(vault, key="castle", title="Castle"):
    vault.atomic_write(
        vault.root / "projects" / f"{key}.md",
        f"---\nid: 01{key.upper()}\ncategory: project\ntitle: {title}\n"
        f"project_key: {key}\ncreated: 2026-07-21T00:00:00Z\n"
        "updated: 2026-07-21T00:00:00Z\n---\nNarrative.\n",
    )


def test_generated_bases_are_valid_byte_stable_and_encode_workspace_rules(vault):
    backend = ObsidianStorageBackend(vault)
    first = backend.reconcile_presentation()
    paths = sorted((vault.root / "_views").glob("*.base"))
    assert {path.name for path in paths} == {
        "active-projects.base", "ideas-to-triage.base", "needs-input.base",
        "project-workspace.base", "recent-results.base", "running-now.base",
    }
    before = {path: path.read_bytes() for path in paths}
    parsed = {
        path.name: YAML(typ="safe").load(path.read_text())
        for path in paths
    }
    assert first["changed"] and backend.reconcile_presentation()["changed"] == []
    assert {path: path.read_bytes() for path in paths} == before

    project_filter = str(parsed["project-workspace.base"]["filters"])
    assert "projects" in project_filter and "project ==" in project_filter
    needs = parsed["needs-input.base"]
    assert "impact_rank" in needs["formulas"]
    assert needs["views"][0]["limit"] == 25
    assert needs["views"][0]["sort"][0] == {
        "property": "formula.impact_rank", "direction": "DESC"}


def test_home_and_project_dashboards_embed_reusable_views(vault):
    _project(vault)
    report = ObsidianStorageBackend(vault).reconcile_presentation()
    home = (vault.root / "_dashboards" / "Home.md").read_text()
    project = (vault.root / "_dashboards" / "projects" / "castle.md").read_text()

    assert "_dashboards/Home.md" in report["changed"]
    assert "<!-- mem:managed:start -->" in home
    assert "![[_views/needs-input.base]]" in home
    assert "[[projects/castle|Castle]]" in project
    assert "![[_views/project-workspace.base#Running now]]" in project


def test_dashboard_reconciliation_preserves_user_regions(vault):
    _project(vault)
    backend = ObsidianStorageBackend(vault)
    backend.reconcile_presentation()
    path = vault.root / "_dashboards" / "projects" / "castle.md"
    original = path.read_text()
    edited = "Personal preface.\n" + original.replace(
        "# Castle", "# stale generated heading") + "\nPersonal appendix.\n"
    path.write_text(edited)

    backend.reconcile_presentation()
    updated = path.read_text()
    assert updated.startswith("Personal preface.\n")
    assert updated.endswith("\nPersonal appendix.\n")
    assert "# Castle" in updated and "# stale generated heading" not in updated


@pytest.mark.parametrize("content", [
    "My existing dashboard\n",
    "<!-- mem:managed:start -->\nbroken\n",
    "<!-- mem:managed:start -->\na\n<!-- mem:managed:start -->\n"
    "<!-- mem:managed:end -->\n",
])
def test_markerless_or_ambiguous_dashboard_collision_fails_without_writes(vault, content):
    path = vault.root / "_dashboards" / "Home.md"
    vault.atomic_write(path, content)
    with pytest.raises(MemError, match="managed markers"):
        ObsidianStorageBackend(vault).reconcile_presentation()
    assert path.read_text() == content
    assert not (vault.root / "_views").exists()


def test_base_collision_requires_the_mem_ownership_marker(vault):
    path = vault.root / "_views" / "needs-input.base"
    vault.atomic_write(path, "views: []\n")
    with pytest.raises(MemError, match="managed base"):
        ObsidianStorageBackend(vault).reconcile_presentation()
    assert path.read_text() == "views: []\n"
