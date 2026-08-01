"""Plugin install flow (spec §11): uv pip subprocess monkeypatched, no network."""
import json
import sys
import types

import pytest
import tomllib
from typer.testing import CliRunner

from mem.cli.client import CliError
from mem.cli.main import app
from mem.plugins import install as core
from mem.vault import Vault

runner = CliRunner()
_OK = types.SimpleNamespace(returncode=0, stderr="", stdout="")

@pytest.fixture
def vault(tmp_path):
    return Vault.init(tmp_path / "vault").root

@pytest.fixture
def dists(monkeypatch):
    """What the PEP 610 name lookup sees after a uv install; empty unless a test fills it."""
    rows: list = []
    monkeypatch.setattr(core, "distributions", lambda: list(rows))
    return rows

@pytest.fixture
def calls(monkeypatch, dists):
    log = []
    monkeypatch.setattr(core.subprocess, "run", lambda cmd, **kw: (log.append(cmd), _OK)[1])
    monkeypatch.setattr(core, "pkg_version", lambda name: "1.2.3")
    return log

def _dist(name, url, subdirectory=None):
    """A distribution carrying the direct_url.json uv writes for a URL requirement."""
    info = json.dumps({"url": url, **({"subdirectory": subdirectory} if subdirectory else {})})
    return types.SimpleNamespace(
        metadata={"Name": name},
        read_text=lambda f: info if f == "direct_url.json" else None)

def _pins(vault):
    return tomllib.loads((vault / ".mem" / "plugins.toml").read_text()).get("plugins", {})

def _cmd(*args):  # every uv pip call targets the interpreter running mem
    return ["uv", "pip", args[0], "--python", sys.executable, *args[1:]]

def _project(path, name):
    path.mkdir(parents=True)
    (path / "pyproject.toml").write_text(f'[project]\nname = "{name}"\nversion = "0.1.0"\n')
    return path

def test_install_update_remove_lifecycle_composes_targets_and_pins(vault, calls, dists, monkeypatch):
    dists.append(_dist("mem-zotero", "https://github.com/acme/mem-zotero.git"))
    d = core.install(vault, "https://github.com/acme/mem-zotero.git")
    assert calls[-1] == _cmd("install", "git+https://github.com/acme/mem-zotero.git")
    assert d == {"name": "mem-zotero", "version": "1.2.3", "hint": core.RESTART_HINT}
    assert _pins(vault)["mem-zotero"]["source"] == "https://github.com/acme/mem-zotero.git"
    quoted = 'https://github.com/x"y/mem-quote.git'  # quote lands in the TOML value, not the name
    dists.append(_dist("mem-quote", quoted))
    core.install(vault, quoted)
    assert _pins(vault)["mem-quote"]["source"] == quoted  # escaped, not corrupted
    d2 = core.install(vault, "mem-paper")
    assert calls[-1] == _cmd("install", "mem-paper") and d2["name"] == "mem-paper"
    monkeypatch.setattr(core, "pkg_version", lambda name: "2.0.0")
    d3 = core.update(vault, "mem-paper")
    assert calls[-1] == _cmd("install", "--reinstall", "mem-paper")
    assert d3["version"] == "2.0.0" and _pins(vault)["mem-paper"]["version"] == "2.0.0"
    d4 = core.remove(vault, "mem-paper")
    assert calls[-1] == _cmd("uninstall", "mem-paper")
    assert d4 == {"name": "mem-paper", "removed": True, "hint": core.RESTART_HINT}
    assert "mem-paper" not in _pins(vault)
    with pytest.raises(CliError, match="not installed"):
        core.update(vault, "mem-paper")

def test_install_from_a_git_url_with_a_subdirectory_names_the_pin_from_what_got_installed(
        vault, calls, dists, monkeypatch):
    repo = "https://github.com/wak31415/research-memory"
    url = f"git+{repo}#subdirectory=plugins/mem-notion"
    dists += [_dist("httpx", "https://files.pythonhosted.org/httpx.whl"),  # a pulled-in dep
              _dist("research-memory", repo),  # the repo ROOT project, same url, no subdirectory
              _dist("mem-notion", repo, "plugins/mem-notion")]
    d = core.install(vault, url)
    assert calls[-1] == _cmd("install", url)  # the #subdirectory= fragment reaches uv untouched
    assert d["name"] == "mem-notion"  # not the repo basename, not the root dist, not a dep
    assert _pins(vault)["mem-notion"] == {"source": url, "version": "1.2.3"}
    core.update(vault, "mem-notion")  # the pinned URL round-trips through update
    assert calls[-1] == _cmd("install", "--reinstall", url)

def test_git_url_name_lookup_ignores_the_ref_and_git_prefix_uv_keeps_out_of_direct_url(
        vault, calls, dists):
    # uv records the url with no `git+`, no `@rev` and no fragment (verified against uv);
    # a pinned branch must still resolve to the same distribution.
    dists.append(_dist("mem-paper", "https://github.com/acme/repo.git", "plugins/mem-paper"))
    d = core.install(vault, "git+https://github.com/acme/repo.git@main#subdirectory=plugins/mem-paper")
    assert d["name"] == "mem-paper"

def test_a_url_whose_distribution_cannot_be_identified_errors_instead_of_pinning_a_basename(
        vault, calls, dists):
    hostile = 'https://github.com/x/evil"];pwn=1.git'  # a basename key would corrupt the TOML
    with pytest.raises(CliError, match="which distribution"):
        core.install(vault, hostile)
    assert not (vault / ".mem" / "plugins.toml").exists()

def test_install_targets_the_interpreter_running_mem_not_the_callers_active_venv(vault, calls):
    # A `uv tool install` has no active venv; bare `uv pip` would fail or hit the wrong env.
    core.install(vault, "mem-paper")
    assert calls[-1][:5] == ["uv", "pip", "install", "--python", sys.executable]
    core.remove(vault, "mem-paper")
    assert calls[-1][:5] == ["uv", "pip", "uninstall", "--python", sys.executable]

def test_install_accepts_local_project_directory_and_pins_its_absolute_path(
        vault, calls, tmp_path, monkeypatch):
    src = _project(tmp_path / "checkout" / "plugins" / "mem-notion", "mem-notion")
    monkeypatch.chdir(tmp_path / "checkout")
    d = core.install(vault, "./plugins/mem-notion")  # how the monorepo plugins ship
    assert d["name"] == "mem-notion"  # from the distribution metadata, not the path text
    assert calls[-1] == _cmd("install", str(src.resolve()))  # uv gets an absolute path
    assert _pins(vault)["mem-notion"]["source"] == str(src.resolve())
    monkeypatch.chdir(tmp_path)  # the pin must still resolve from an unrelated cwd
    core.update(vault, "mem-notion")
    assert calls[-1] == _cmd("install", "--reinstall", str(src.resolve()))

def test_local_path_source_that_is_not_a_python_project_is_rejected_before_any_call(
        vault, calls, tmp_path):
    with pytest.raises(CliError, match="pyproject.toml"):
        core.install(vault, str(tmp_path / "nowhere"))
    (tmp_path / "broken").mkdir()
    (tmp_path / "broken" / "pyproject.toml").write_text("[project\n")
    with pytest.raises(CliError, match="pyproject.toml"):
        core.install(vault, str(tmp_path / "broken"))
    unnamed = _project(tmp_path / "unnamed", "")
    with pytest.raises(CliError, match="invalid plugin name"):
        core.install(vault, str(unnamed))
    assert calls == [] and not (vault / ".mem" / "plugins.toml").exists()

def test_list_merges_pins_and_loaded_entry_points(vault, calls, monkeypatch):
    core.install(vault, "mem-paper")  # pinned + loaded
    eps = [types.SimpleNamespace(name="mem-paper"), types.SimpleNamespace(name="dev-plugin")]
    monkeypatch.setattr(core, "entry_points", lambda group: eps if group == "mem.plugins" else [])
    rows = {r["name"]: r for r in core.list_plugins(vault)}
    assert rows["mem-paper"] == {
        "name": "mem-paper", "source": "mem-paper", "version": "1.2.3", "loaded": True}
    assert rows["dev-plugin"] == {
        "name": "dev-plugin", "source": None, "version": None, "loaded": True}

def test_list_merges_entry_point_by_distribution_name_not_entry_point_name(vault, calls, monkeypatch):
    core.install(vault, "mem-zotero")  # pinned under its distribution name
    dist = types.SimpleNamespace(name="mem-zotero")
    ep = types.SimpleNamespace(name="zotero", dist=dist)  # entry-point name != dist name
    monkeypatch.setattr(core, "entry_points",
                        lambda group: [ep] if group == "mem.plugins" else [])
    assert core.list_plugins(vault) == [  # ONE merged row, source/version preserved
        {"name": "mem-zotero", "source": "mem-zotero", "version": "1.2.3", "loaded": True}]


def test_failure_and_invalid_inputs_rejected_before_or_without_any_write(vault, monkeypatch, tmp_path):
    monkeypatch.setattr(core.subprocess, "run", lambda cmd, **kw: types.SimpleNamespace(
        returncode=1, stderr="no matching distribution", stdout=""))
    with pytest.raises(CliError, match="no matching distribution"):
        core.install(vault, "does-not-exist")
    assert not (vault / ".mem" / "plugins.toml").exists()  # failed install never pins
    with pytest.raises(CliError, match="must use HTTPS"):
        core.install(vault, "http://github.com/acme/mem-paper.git")
    with pytest.raises(CliError, match="mem init"):  # same guard reused by list/update/remove
        core.install(tmp_path / "novault", "mem-paper")

def test_cli_wiring_installs_through_the_vault_flag_with_json_output(vault, calls):
    r = runner.invoke(app, ["--json", "plugin", "install", "mem-paper", "--vault", str(vault)])
    assert r.exit_code == 0 and json.loads(r.output) == {
        "name": "mem-paper", "version": "1.2.3", "hint": core.RESTART_HINT}
