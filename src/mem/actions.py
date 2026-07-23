"""Transport-neutral plugin actions (spec §11). An ActionSpec pairs Pydantic input/
output models -- whose JSON Schemas drive discovery + validation everywhere -- with a
``handler(input, ctx)`` run inline or dispatched as a job. Every transport resolves the
SAME spec through one ActionRegistry: discovery, validation, output, idempotency match."""
from collections.abc import Callable
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, RootModel, ValidationError

from mem.errors import MemError, NotFoundError
from mem.idempotency import run_idempotent
from mem.jobs import JobQueue


class ActionSpec(BaseModel):
    model_config = ConfigDict(arbitrary_types_allowed=True)  # handler + model classes
    name: str                       # dotted, globally unique
    description: str = ""
    cli_path: str | None = None     # e.g. "paper ingest" (unique; v1 CLI: action invoke)
    input_model: type[BaseModel]
    output_model: type[BaseModel] | None = None
    mode: Literal["inline", "job"] = "inline"
    handler: Callable               # (input_model_instance, ctx) -> output


class _Envelope(RootModel[Any]):  # replay carrier for an output_model-less inline result
    pass


class ActionRegistry:
    """Unique name/cli_path store (a clash raises MemError at startup). ``invoke``
    validates the payload via ``input_model``, then inline-runs the handler and
    dumps its output, or (job mode) enqueues ``action.<name>`` and returns the
    handle; both replay under ``run_idempotent(op="action.<name>")``."""

    def __init__(self, jobs: JobQueue, core_ctx: Any):
        self._jobs = jobs
        self._core = core_ctx   # ctx for actions registered outside a plugin (name "core")
        self._specs: dict[str, ActionSpec] = {}
        self._ctx: dict[str, Any] = {}
        self._paths: dict[str, str] = {}

    def add(self, spec: ActionSpec, ctx: Any = None) -> None:
        if spec.name in self._specs:
            raise MemError(f"duplicate action name '{spec.name}'")
        if spec.cli_path and spec.cli_path in self._paths:
            raise MemError(f"duplicate action cli_path '{spec.cli_path}'")
        ctx = ctx or self._core
        self._specs[spec.name] = spec
        self._ctx[spec.name] = ctx
        if spec.cli_path:
            self._paths[spec.cli_path] = spec.name
        if spec.mode == "job":  # queue is payload-only; the wrapper closes over spec + ctx
            self._jobs.register(f"action.{spec.name}", lambda p, s=spec, c=ctx:
                                s.handler(s.input_model.model_validate(p), c))

    def _spec(self, name: str) -> ActionSpec:
        spec = self._specs.get(name)
        if spec is None:
            raise NotFoundError(f"action '{name}' not found")
        return spec

    def describe(self, name: str) -> dict:
        spec = self._spec(name)
        return {"name": spec.name, "description": spec.description, "mode": spec.mode,
                "cli_path": spec.cli_path,
                "input_schema": spec.input_model.model_json_schema(),
                "output_schema": (spec.output_model.model_json_schema()
                                  if spec.output_model else None)}

    def all(self) -> list[dict]:
        return [self.describe(n) for n in self._specs]

    def invoke(self, name: str, payload: dict, *, idempotency_key: str | None = None,
               scope: str = "local") -> dict:
        spec = self._spec(name)
        try:
            inp = spec.input_model.model_validate(payload)  # ValidationError names the field
        except ValidationError as exc:
            raise MemError(f"invalid input for action '{name}': {exc}") from exc
        op, data = f"action.{name}", inp.model_dump(mode="json")
        if spec.mode == "job":  # handle now; idempotency rides the enqueue's replay
            return {"job_id": self._jobs.enqueue(op, data, idempotency_key=idempotency_key,
                                                 scope=scope)}

        def _run() -> BaseModel:
            out = spec.handler(inp, self._ctx[name])
            if spec.output_model is None:
                return _Envelope(out)
            return out if isinstance(out, spec.output_model) else spec.output_model.model_validate(out)
        result, _ = run_idempotent(self._jobs.ops, scope, op, idempotency_key,
                                   {"payload": data}, _run, spec.output_model or _Envelope)
        return result.model_dump()
