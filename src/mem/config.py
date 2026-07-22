"""Vault-local configuration: reads ``<vault>/.mem/config.toml`` (or falls back
to defaults when absent) into typed Pydantic sections. ``[categories.*]`` and
``[plugin.*]`` tables stay raw dicts here; Task 7 parses categories.
"""
import tomllib
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict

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
    embedder: str = "local:bge-small-en-v1.5"

class RelationsSection(BaseModel):
    model_config = ConfigDict(extra="ignore")
    suggested: list[str] = [
        "addresses", "tests", "resolves", "based-on", "references", "relates-to",
    ]
    max_traversal_depth: int = 5

class Config(BaseModel):
    vault: VaultSection
    server: ServerSection
    search: SearchSection
    relations: RelationsSection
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
        categories=data.get("categories", {}),
        plugin=data.get("plugin", {}),
    )

DEFAULT_CONFIG_TOML = """\
[vault]
link_style = "wikilink"

[server]
host = "127.0.0.1"
port = 6363
token = ""

[search]
embedder = "local:bge-small-en-v1.5"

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

[categories.paper]
external = true

[categories.dataset]
external = true
"""
