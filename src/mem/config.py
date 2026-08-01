"""Vault-local configuration: reads ``<vault>/.mem/config.toml`` (or falls back
to defaults when absent) into typed Pydantic sections. ``[categories.*]`` and
``[plugin.*]`` tables stay raw dicts here; Task 7 parses categories.
"""
import tomllib
from collections.abc import Iterable
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

class VaultSection(BaseModel):
    model_config = ConfigDict(extra="ignore")
    link_style: Literal["wikilink", "markdown"] = "wikilink"

class ServerSection(BaseModel):
    model_config = ConfigDict(extra="ignore")
    host: str = "127.0.0.1"
    port: int = 6363
    token: str = ""

class SearchSection(BaseModel):
    model_config = ConfigDict(extra="ignore")
    embedder: str = "local:BAAI/bge-small-en-v1.5"

class RelationDeclaration(BaseModel):
    type: str
    source: str
    target: str

class RelationsSection(BaseModel):
    model_config = ConfigDict(extra="ignore")
    suggested: list[str] = [
        "addresses", "tests", "resolves", "based-on", "references", "relates-to",
    ]
    max_traversal_depth: int = 5
    declared: list[RelationDeclaration] = []

    def shapes(self, categories: Iterable[str]) -> list[RelationDeclaration]:
        """Every relation shape this vault stands behind: each ``suggested`` type
        between any two of its categories, plus the explicitly ``declared`` shapes.
        The vocabulary is the contract backends provision, so a fresh vault can
        link with it out of the box; ``declared`` adds types outside the
        vocabulary, and trimming ``suggested`` is how a vault gets stricter."""
        names = sorted(categories)
        vocabulary = [RelationDeclaration(type=kind, source=source, target=target)
                      for kind in self.suggested for source in names for target in names]
        known = {(shape.type, shape.source, shape.target) for shape in vocabulary}
        return vocabulary + [shape for shape in self.declared
                             if (shape.type, shape.source, shape.target) not in known]

class NotionStorageSection(BaseModel):
    model_config = ConfigDict(extra="ignore")
    token_env: str = "NOTION_API_TOKEN"
    parent_page_id_env: str = "NOTION_PARENT_PAGE_ID"

class StorageSection(BaseModel):
    model_config = ConfigDict(extra="ignore")
    backend: Literal["file", "notion", "obsidian"] = "file"
    sync_interval_seconds: int = Field(default=300, ge=0)
    notion: NotionStorageSection = NotionStorageSection()

class ArtifactsSection(BaseModel):
    model_config = ConfigDict(extra="ignore")
    backend: Literal["local", "notion"] = "local"

class Config(BaseModel):
    vault: VaultSection
    server: ServerSection
    search: SearchSection
    relations: RelationsSection
    storage: StorageSection = StorageSection()
    artifacts: ArtifactsSection = ArtifactsSection()
    categories: dict[str, dict[str, Any]] = {}  # raw [categories.X] tables (Task 7 parses)
    plugin: dict[str, dict[str, Any]] = {}       # raw [plugin.X] tables

def load_config(vault_root: Path) -> Config:
    path = vault_root / ".mem" / "config.toml"
    data: dict[str, Any] = {}
    if path.exists():
        with path.open("rb") as f:
            data = tomllib.load(f)
    return Config(
        vault=VaultSection(**data.get("vault", {})),
        server=ServerSection(**data.get("server", {})),
        search=SearchSection(**data.get("search", {})),
        relations=RelationsSection(**data.get("relations", {})),
        storage=StorageSection(**data.get("storage", {})),
        artifacts=ArtifactsSection(**data.get("artifacts", {})),
        categories=data.get("categories", {}),
        plugin=data.get("plugin", {}),
    )

DEFAULT_CONFIG_TOML = """\
[vault]
link_style = "wikilink"

[storage]
backend = "file"
sync_interval_seconds = 300

[storage.notion]
token_env = "NOTION_API_TOKEN"
parent_page_id_env = "NOTION_PARENT_PAGE_ID"

[artifacts]
backend = "local"

[server]
host = "127.0.0.1"
port = 6363
token = ""

[search]
embedder = "local:BAAI/bge-small-en-v1.5"

[relations]
suggested = ["addresses", "tests", "resolves", "based-on", "references", "relates-to"]
max_traversal_depth = 5

[categories.problem]
status = ["open", "resolved"]

[categories.bug]
status = ["open", "fixed"]

[categories.hypothesis]
status = ["untested", "testing", "supported", "refuted"]
folder = "hypotheses"

[categories.experiment]
dated = true
status = ["open", "thinking", "running", "need-input", "done"]
default_status = "open"

[categories.paper]
external = true

[categories.dataset]
external = true

[categories.project]
status = ["active", "paused", "archived"]
default_status = "active"
"""
