"""The ``skills/`` pack is the agent-facing surface of mem, discovered by Claude
Code through ``.claude/skills`` and by Codex/Gemini/Antigravity through
``.agents/skills``. Nothing at runtime validates it, so these tests guard the
parts that break silently: portable frontmatter, the two symlink farms, and the
contract sections every skill must carry.
"""
from pathlib import Path

import pytest
from ruamel.yaml import YAML

from mem.frontmatter import parse_document

REPO = Path(__file__).resolve().parents[1]
PACK = REPO / "skills"
ADAPTER_DIRS = (REPO / ".claude" / "skills", REPO / ".agents" / "skills")
PORTABLE_KEYS = {"name", "description"}  # the intersection all three agents tolerate


def _skill_dirs() -> list[Path]:
    return sorted(p for p in PACK.iterdir() if p.is_dir()) if PACK.is_dir() else []


def _skill_names() -> set[str]:
    return {p.name for p in _skill_dirs()}


def _ids(path: Path) -> str:
    return path.name


def test_pack_is_not_empty():
    assert _skill_names(), "skills/ has no skill directories"


@pytest.mark.parametrize("skill", _skill_dirs(), ids=_ids)
class TestEverySkill:
    def test_frontmatter_is_portable(self, skill):
        doc = parse_document((skill / "SKILL.md").read_text())
        assert set(doc.frontmatter) == PORTABLE_KEYS, (
            f"{skill.name}: frontmatter must be exactly {sorted(PORTABLE_KEYS)}; "
            "agent-specific keys break Codex and Gemini"
        )
        assert doc.frontmatter["name"] == skill.name
        assert len(doc.frontmatter["description"]) <= 1024

    def test_name_is_research_prefixed(self, skill):
        assert skill.name.startswith("research-")

    def test_declares_its_exit_conditions(self, skill):
        body = (skill / "SKILL.md").read_text()
        assert "Before you finish" in body, (
            f"{skill.name}: needs a 'Before you finish' section, or the memory "
            "contract is aspirational rather than enforced"
        )

    def test_declares_whether_it_delegates(self, skill):
        body = (skill / "SKILL.md").read_text()
        assert "Delegation" in body, (
            f"{skill.name}: needs a 'Delegation' line so subagent use is never implicit"
        )

    def test_names_only_skills_that_exist(self, skill):
        body = (skill / "SKILL.md").read_text()
        known = _skill_names()
        for line in body.splitlines():
            for token in _backticked_research_tokens(line):
                assert token in known, f"{skill.name} references unknown skill '{token}'"

    def test_codex_adapter_is_well_formed(self, skill):
        adapter = skill / "agents" / "openai.yaml"
        if not adapter.exists():
            pytest.skip("no Codex adapter")
        interface = YAML(typ="safe").load(adapter.read_text())["interface"]
        assert {"display_name", "short_description", "default_prompt"} <= set(interface)


def _backticked_research_tokens(line: str) -> list[str]:
    """Skill cross-references are written in backticks, which keeps prose and
    paths (``research/<slug>`` branches, ``docs/research-*.md``) out of scope."""
    tokens = []
    for chunk in line.split("`")[1::2]:  # odd chunks are inside backticks
        if chunk.startswith("research-") and chunk.replace("-", "").isalnum():
            tokens.append(chunk)
    return tokens


@pytest.mark.parametrize("adapter_dir", ADAPTER_DIRS, ids=lambda p: p.parent.name)
def test_adapter_dir_mirrors_the_pack_exactly(adapter_dir):
    entries = {p.name: p for p in adapter_dir.iterdir()} if adapter_dir.is_dir() else {}
    assert set(entries) == _skill_names(), (
        f"{adapter_dir.relative_to(REPO)} must mirror skills/ one-for-one"
    )
    for name, entry in entries.items():
        assert entry.is_symlink(), f"{name} must be a symlink, not a copy"
        assert entry.resolve() == (PACK / name).resolve()
