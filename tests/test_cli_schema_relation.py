"""`mem schema relation list` is local-only (reads <vault>/.mem/config.toml, like
`relation add`): it renders the suggested vocabulary one line per type instead of
its category cross-product, and names the declared shapes the vocabulary misses."""
import json

from typer.testing import CliRunner

from mem.cli.main import app
from mem.vault import Vault

runner = CliRunner()

def _vault(tmp_path):
    return str(Vault.init(tmp_path / "vault").root)

def _add(vault, *args):
    return runner.invoke(app, ["schema", "relation", "add", *args, "--vault", vault])

def test_relation_list_renders_one_line_per_vocabulary_type_not_the_cross_product(tmp_path):
    r = runner.invoke(app, ["schema", "relation", "list", "--vault", _vault(tmp_path)])
    assert r.exit_code == 0
    lines = r.output.strip().splitlines()
    assert len(lines) == 7  # 6 suggested types + a summary, never 294 shape rows
    assert lines[0].startswith("addresses") and "addresses: problem -> problem" not in r.output
    assert "vocabulary (any of " in lines[0] and "hypothesis" in lines[0] and "paper" in lines[0]
    assert lines[-1] == "total shapes: 294 (6 vocabulary types across 7 categories)"

def test_relation_list_json_names_declared_extras_and_skips_covered_ones(tmp_path):
    vault = _vault(tmp_path)
    assert _add(vault, "cites", "--from", "paper", "--to", "paper").exit_code == 0
    assert _add(vault, "tests", "--from", "experiment", "--to", "hypothesis").exit_code == 0
    d = json.loads(runner.invoke(
        app, ["--json", "schema", "relation", "list", "--vault", vault]).output)
    assert d["vocabulary"] == ["addresses", "tests", "resolves",
                              "based-on", "references", "relates-to"]
    assert d["categories"][:2] == ["bug", "dataset"] and len(d["categories"]) == 7
    # 'tests: experiment -> hypothesis' is already vocabulary, so only 'cites' is an extra
    assert d["declared"] == [{"type": "cites", "source": "paper", "target": "paper"}]
    assert d["shapes"] == 295
    human = runner.invoke(app, ["schema", "relation", "list", "--vault", vault]).output
    assert f"{'cites':<12} declared (paper -> paper)" in human
    assert human.strip().splitlines()[-1].endswith("across 7 categories, plus 1 declared)")

def test_relation_list_reflects_a_trimmed_vocabulary(tmp_path):
    vault = _vault(tmp_path)
    config = tmp_path / "vault" / ".mem" / "config.toml"
    config.write_text(config.read_text().replace(
        'suggested = ["addresses", "tests", "resolves", "based-on", "references", "relates-to"]',
        "suggested = []"))
    _add(vault, "cites", "--from", "paper", "--to", "paper")
    r = runner.invoke(app, ["schema", "relation", "list", "--vault", vault])
    assert r.output.strip().splitlines() == [
        f"{'cites':<12} declared (paper -> paper)",
        "total shapes: 1 (0 vocabulary types across 7 categories, plus 1 declared)"]

def test_relation_commands_without_a_vault_exit_1_cleanly(tmp_path):
    missing = str(tmp_path / "novault")
    for argv in (["schema", "relation", "list", "--vault", missing],
                 ["schema", "relation", "add", "cites", "--from", "paper",
                  "--to", "paper", "--vault", missing]):
        r = runner.invoke(app, argv)
        assert r.exit_code == 1 and "mem init" in r.output
        assert "Traceback" not in r.output  # CliError is guarded, never raised at the user
