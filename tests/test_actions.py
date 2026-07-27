"""Transport-neutral action engine (spec §11): one ActionRegistry validates via the
input model, exposes real JSON Schemas, runs inline or as a job, and delivers the
owning PluginContext to each handler. Transport parity lands with those surfaces."""
import pytest
from pydantic import BaseModel

from mem.actions import ActionSpec
from mem.errors import MemError
from mem.service import MemService


class Greet(BaseModel):
    name: str


class Greeting(BaseModel):
    text: str
    by: str


def _greet(calls) -> ActionSpec:
    def handler(inp: Greet, ctx) -> Greeting:
        calls.append((inp.name, ctx.name))
        return Greeting(text=f"hi {inp.name}", by=ctx.name)
    return ActionSpec(name="demo.greet", description="Greet", cli_path="demo greet",
                      input_model=Greet, output_model=Greeting, handler=handler)


@pytest.fixture
def svc(tmp_path):
    s = MemService(tmp_path / "vault", embedder=None)
    yield s
    s.close()


def test_registry_describe_invoke_idempotent_and_duplicates(svc):
    calls = []
    svc.actions.add(_greet(calls))  # no ctx -> default "core" context
    d = svc.actions.describe("demo.greet")
    assert d["mode"] == "inline" and d["input_schema"]["properties"]["name"]["type"] == "string"
    assert set(d["output_schema"]["properties"]) == {"text", "by"}  # real Pydantic schemas
    assert svc.actions.invoke("demo.greet", {"name": "ada"}) == {"text": "hi ada", "by": "core"}
    assert calls == [("ada", "core")]  # handler received the input model + owning ctx
    with pytest.raises(MemError, match="name"):  # bad payload names the missing field
        svc.actions.invoke("demo.greet", {})
    a = svc.actions.invoke("demo.greet", {"name": "z"}, idempotency_key="k")
    b = svc.actions.invoke("demo.greet", {"name": "z"}, idempotency_key="k")
    assert a == b and len(calls) == 2  # replayed: handler ran once for key "k"
    with pytest.raises(MemError, match="duplicate action name"):  # startup guard
        svc.actions.add(_greet([]))
    with pytest.raises(MemError, match="cli_path"):
        svc.actions.add(ActionSpec(name="demo.two", cli_path="demo greet",
                                   input_model=Greet, handler=lambda i, c: {}))


def test_job_mode_returns_handle_and_runs(svc):
    ran = []
    svc.actions.add(ActionSpec(name="demo.async", mode="job", input_model=Greet,
                               handler=lambda inp, ctx: ran.append((inp.name, ctx.name))))
    out = svc.actions.invoke("demo.async", {"name": "bob"})
    assert list(out) == ["job_id"] and ran == []          # deferred: handle returned now
    assert svc.jobs.run_once() is True and ran == [("bob", "core")]  # job runs handler(input, ctx)
