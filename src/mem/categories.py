"""Declared-only category registry with composable traits (``dated``,
``status``, ``external``). Specs come from ``Config.categories`` raw tables,
or the six v1 presets when a vault has no seeded config.
"""
import difflib
from typing import Any, Iterable

from pydantic import BaseModel, model_validator

from mem.config import Config
from mem.errors import DuplicateCategoryError, UnknownCategoryError

class CategorySpec(BaseModel):
    name: str
    folder: str
    dated: bool = False
    status: list[str] | None = None  # status trait present iff not None
    default_status: str | None = None
    external: bool = False

    @model_validator(mode="before")
    @classmethod
    def _default_folder(cls, data: Any) -> Any:
        if isinstance(data, dict) and not data.get("folder") and data.get("name"):
            data = {**data, "folder": f"{data['name']}s"}
        return data

    @model_validator(mode="after")
    def _valid_default_status(self) -> "CategorySpec":
        if self.default_status is not None and (
                self.status is None or self.default_status not in self.status):
            raise ValueError("default_status must be one of the category statuses")
        return self

PRESETS: dict[str, CategorySpec] = {
    spec.name: spec
    for spec in (
        CategorySpec(name="problem", status=["open", "resolved"]),
        CategorySpec(name="bug", status=["open", "fixed"]),
        CategorySpec(
            name="hypothesis", folder="hypotheses",
            status=["untested", "testing", "supported", "refuted"],
        ),
        CategorySpec(
            name="experiment", dated=True,
            status=["open", "thinking", "running", "need-input", "done"],
            default_status="open",
        ),
        CategorySpec(name="paper", external=True),
        CategorySpec(name="dataset", external=True),
        CategorySpec(
            name="project", status=["active", "paused", "archived"],
            default_status="active",
        ),
    )
}

_LEGACY_BUILTINS = {
    "problem": {"status": ["open", "resolved"]},
    "bug": {"status": ["open", "fixed"]},
    "hypothesis": {
        "status": ["untested", "testing", "supported", "refuted"],
        "folder": "hypotheses",
    },
    "experiment": {"dated": True},
    "paper": {"external": True},
    "dataset": {"external": True},
}

class CategoryRegistry:
    def __init__(self, specs: Iterable[CategorySpec] = ()):
        self._specs: dict[str, CategorySpec] = {}
        self.manual_additions: list[str] = []
        for spec in specs:
            self.add(spec)

    @classmethod
    def from_config(cls, config: Config) -> "CategoryRegistry":
        if not config.categories or config.categories == _LEGACY_BUILTINS:
            return cls(PRESETS.values())
        specs = (CategorySpec(name=name, **table) for name, table in config.categories.items())
        registry = cls(specs)
        registry.manual_additions = [
            name for name in ("experiment", "project")
            if name not in registry._specs or registry._specs[name] != PRESETS[name]
        ]
        return registry

    def get(self, name: str) -> CategorySpec:
        if name in self._specs:
            return self._specs[name]
        declared = sorted(self._specs)
        match = difflib.get_close_matches(name, declared, n=1, cutoff=0.6)
        raise UnknownCategoryError(name, match[0] if match else None, declared)

    def add(self, spec: CategorySpec) -> None:
        if spec.name in self._specs:
            raise DuplicateCategoryError(spec.name)
        self._specs[spec.name] = spec

    def all(self) -> list[CategorySpec]:
        return [self._specs[name] for name in sorted(self._specs)]
