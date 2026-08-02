"""Marker-managed Markdown dashboards derived from canonical project notes."""
from dataclasses import dataclass
from pathlib import Path

from mem.entity import entity_from_document
from mem.errors import MemError
from mem.frontmatter import parse_document

START = "<!-- mem:managed:start -->"
END = "<!-- mem:managed:end -->"


@dataclass(frozen=True)
class Project:
    key: str
    title: str
    canonical_path: str


def _label(value: str) -> str:
    return " ".join(value.split()).replace("|", r"\|").replace("]", r"\]")


def discover_projects(vault) -> list[Project]:
    projects: dict[str, Project] = {}
    for path in vault.entity_paths():
        try:
            entity = entity_from_document(parse_document(path.read_text(encoding="utf-8")))
        except Exception:
            continue
        if entity.category != "project" or entity.project_key is None:
            continue
        if entity.project_key in projects:
            raise MemError(f"duplicate project_key '{entity.project_key}'")
        canonical = path.relative_to(vault.root).with_suffix("").as_posix()
        projects[entity.project_key] = Project(
            entity.project_key, _label(entity.title), canonical)
    return [projects[key] for key in sorted(projects)]


def _managed(body: str) -> str:
    return f"{START}\n{body.rstrip()}\n{END}"


def desired_dashboards(vault) -> dict[str, str]:
    home = _managed("""# Research workspace

## Needs input
![[_views/needs-input.base]]

## Running now
![[_views/running-now.base]]

## Ideas to triage
![[_views/ideas-to-triage.base]]

## Active projects
![[_views/active-projects.base]]

## Recent results
![[_views/recent-results.base]]""")
    desired = {"_dashboards/Home.md": home}
    for project in discover_projects(vault):
        body = f"""# {project.title}

Project: [[{project.canonical_path}|{project.title}]]

## Needs input
![[_views/project-workspace.base#Needs input]]

## Running now
![[_views/project-workspace.base#Running now]]

## Ideas to triage
![[_views/project-workspace.base#Ideas to triage]]

## Recent results
![[_views/project-workspace.base#Recent results]]"""
        desired[f"_dashboards/projects/{project.key}.md"] = _managed(body)
    return desired


def merge_dashboard(path: Path, managed: str) -> str:
    """Replace exactly one managed region, preserving every outside byte."""
    if not path.exists():
        return managed + "\n\n<!-- Personal notes outside the managed region are preserved. -->\n"
    current = path.read_text(encoding="utf-8")
    if current.count(START) != 1 or current.count(END) != 1:
        raise MemError(f"{path}: expected exactly one pair of managed markers")
    start, end = current.index(START), current.index(END)
    if end < start:
        raise MemError(f"{path}: managed markers are out of order")
    return current[:start] + managed + current[end + len(END):]
