"""Transport-neutral actions (spec §11, §17): one ActionRegistry validates via the
input model, runs inline or as a job, and is reached identically by HTTP, CLI, and
MCP -- same handler, same output. asyncio.run drives the in-process MCP client."""
import asyncio
import json

import pytest
from fastapi.testclient import TestClient
from fastmcp import Client
from pydantic import BaseModel
from typer.testing import CliRunner

from mem.actions import ActionSpec
from mem.cli.main import app
from mem.errors import MemError
from mem.server.app import create_app
from mem.server.mcp import build_mcp
from mem.service import MemService

runner = CliRunner()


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
    # Core transport tests must not depend on which workspace plugins happen
    # to be installed in the development environment.
    s = MemService(tmp_path / "vault", embedder=None, plugins=False)
    yield s
    s.close()


def _mcp_call(mcp, tool, **args):
    async def _c():
        async with Client(mcp) as c:
            return (await c.call_tool(tool, args)).data
    return asyncio.run(_c())


def test_three_transport_parity(svc, cli_transport):
    """§17: the same registered action, invoked via HTTP, CLI, and MCP, runs the
    same handler and returns the same declared output; discovery agrees too."""
    svc.actions.add(_greet([]))
    want = {"text": "hi ada", "by": "core"}
    http = TestClient(create_app(svc)).post("/actions/demo.greet", json={"name": "ada"}).json()
    cli_transport(svc)
    cli = json.loads(runner.invoke(
        app, ["--json", "action", "invoke", "demo.greet", "--input", '{"name": "ada"}']).output)
    mcp = _mcp_call(build_mcp(svc), "action_invoke", name="demo.greet", input={"name": "ada"})
    assert http == cli == mcp == want
    listed = TestClient(create_app(svc)).get("/actions").json()
    assert [a["name"] for a in listed] == ["demo.greet"]  # discovery agrees across transports


def test_action_without_output_model_returns_and_replays(svc):
    """An output_model-less inline action returns its raw handler output (via the
    _Envelope replay carrier) and still replays byte-for-byte under an idempotency key."""
    svc.actions.add(ActionSpec(name="demo.echo", input_model=Greet,
                               handler=lambda inp, ctx: {"echo": inp.name, "by": ctx.name}))
    assert svc.actions.invoke("demo.echo", {"name": "ada"}) == {"echo": "ada", "by": "core"}
    r1 = svc.actions.invoke("demo.echo", {"name": "z"}, idempotency_key="e")
    r2 = svc.actions.invoke("demo.echo", {"name": "z"}, idempotency_key="e")
    assert r1 == r2 == {"echo": "z", "by": "core"}  # replayed from the stored envelope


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
