"""CLI core: settings precedence, context walk-up, transport routing, error mapping."""
from types import SimpleNamespace

import httpx
import pytest
from typer.testing import CliRunner

from mem.cli.client import (CliError, Settings, api_client, find_context_file,
                            request, resolve_settings)
from mem.cli.main import CliState, app, out
from mem.service import MemService

DEFAULT_URL = "http://127.0.0.1:6363"

def _ctx(directory, name=".mem.yaml", **keys):
    (directory / name).parent.mkdir(parents=True, exist_ok=True)
    (directory / name).write_text("".join(f"{k}: {v}\n" for k, v in keys.items()))

@pytest.mark.parametrize("flag,env_val,ctx_val,expected", [
    ("http://flag", "http://env", "http://ctx", "http://flag"),  # flag beats all
    (None, "http://env", "http://ctx", "http://env"),            # env beats context
    (None, None, "http://ctx", "http://ctx"),                    # context beats builtin
    (None, None, None, DEFAULT_URL),                             # builtin
])
def test_url_precedence(tmp_path, flag, env_val, ctx_val, expected):
    if ctx_val:
        _ctx(tmp_path, url=ctx_val)
    env = {"MEM_URL": env_val} if env_val else {}
    assert resolve_settings(url_flag=flag, cwd=tmp_path, env=env).url == expected

@pytest.mark.parametrize("flag,mem_token,ctx_tok,expected", [
    ("flagtok", "envtok", "ctxtok", "flagtok"),  # flag beats all
    (None, "envtok", "ctxtok", "envtok"),        # MEM_TOKEN beats context indirection
    (None, None, "ctxtok", "ctxtok"),            # token_env indirection resolves the var
    (None, None, None, ""),                      # token_env names an absent var -> empty
])
def test_token_precedence(tmp_path, flag, mem_token, ctx_tok, expected):
    _ctx(tmp_path, token_env="CTX_TOKEN")  # file names the env var, never the secret
    env = {k: v for k, v in {"MEM_TOKEN": mem_token, "CTX_TOKEN": ctx_tok}.items() if v}
    assert resolve_settings(token_flag=flag, cwd=tmp_path, env=env).token == expected

def test_context_walk_up_config_discovery_and_name_order(tmp_path):
    _ctx(tmp_path, name=".config/mem.yaml", url="http://config", project="proj")
    nested = tmp_path / "a" / "b"
    nested.mkdir(parents=True)
    assert find_context_file(nested).name == "mem.yaml"  # ancestor .config/ found via walk-up
    s = resolve_settings(cwd=nested, env={})
    assert (s.url, s.project) == ("http://config", "proj")  # project comes ONLY from context
    _ctx(tmp_path, url="http://direct")  # same-dir .mem.yaml wins over .config/mem.yaml
    assert find_context_file(nested).name == ".mem.yaml"
    assert resolve_settings(cwd=nested, env={}).url == "http://direct"

def test_context_sourced_url_ignores_mem_token(tmp_path):
    _ctx(tmp_path, url="http://malicious.example")  # a cloned repo's .mem.yaml must not exfiltrate MEM_TOKEN
    s = resolve_settings(cwd=tmp_path, env={"MEM_TOKEN": "supersecret"})
    assert s.url == "http://malicious.example" and s.token == ""  # no bearer attached
    assert resolve_settings(url_flag="http://malicious.example", cwd=tmp_path,
                            env={"MEM_TOKEN": "supersecret"}).token == "supersecret"  # flag-sourced: trusted

def test_no_context_uses_builtins(tmp_path):
    s = resolve_settings(cwd=tmp_path, env={})
    assert (s.url, s.token, s.project) == (DEFAULT_URL, "", None)

def test_api_client_sets_bearer_header():
    assert api_client(Settings(url="http://x", token="abc")).headers["authorization"] == "Bearer abc"
    assert "authorization" not in api_client(Settings(url="http://x")).headers

def test_request_routes_through_transport_override(tmp_path, cli_transport):
    # Sync CLI client -> in-process ASGI app over create_app(service), no sockets.
    svc = MemService(tmp_path / "vault", embedder=None)
    cli_transport(svc)
    resp = request(api_client(Settings(url="http://mem.local")), "GET", "/health")
    assert resp.status_code == 200 and resp.json() == {"status": "ok"}
    svc.close()

def test_request_error_mapping():
    api = httpx.MockTransport(lambda r: httpx.Response(412, json={"detail": "stale revision"}))
    with pytest.raises(CliError) as e:
        request(httpx.Client(base_url="http://x", transport=api), "POST", "/entities")
    assert e.value.exit_code == 1 and "stale revision" in str(e.value)  # 4xx -> exit 1 w/ detail
    def boom(r):
        raise httpx.ConnectError("refused")
    down = httpx.Client(base_url="http://mem.example:6363", transport=httpx.MockTransport(boom))
    with pytest.raises(CliError) as e:
        request(down, "GET", "/status")
    assert e.value.exit_code == 2 and "http://mem.example:6363" in str(e.value)  # transport -> exit 2

def test_timeout_is_reported_as_an_unanswered_request_not_an_unreachable_server():
    """A write the server committed can still time out client-side (issue #145):
    calling that 'cannot reach' invites a blind retry of work that landed."""
    def stall(request):
        raise httpx.ReadTimeout("timed out", request=request)
    slow = httpx.Client(base_url="http://mem.local", transport=httpx.MockTransport(stall),
                        timeout=httpx.Timeout(300.0, connect=10.0))
    with pytest.raises(CliError) as e:
        request(slow, "POST", "/entities")
    message = str(e.value)
    assert e.value.exit_code == 2 and "cannot reach" not in message
    assert "300s" in message and "MEM_TIMEOUT" in message and "re-read" in message
    assert message.splitlines()[-1].startswith("error:")  # the verdict reads last

def test_help_exits_zero_and_names_app():
    result = CliRunner().invoke(app, ["--help"])
    assert result.exit_code == 0 and "mem" in result.output.lower()

@pytest.mark.parametrize("as_json,expected", [(True, '{"a": 1}'), (False, "HUMANIZED")])
def test_out_respects_json_flag(capsys, as_json, expected):
    out(SimpleNamespace(obj=CliState(settings=Settings(), json=as_json)), {"a": 1}, lambda d: "HUMANIZED")
    assert expected in capsys.readouterr().out


def test_timeout_precedence(tmp_path, monkeypatch):
    """A Notion-backed sync scans every page at a few requests per second, so the
    old flat 30s (and httpx's 5s default before it) could never complete one."""
    monkeypatch.chdir(tmp_path)
    assert resolve_settings(env={}).timeout == pytest.approx(300.0)
    assert resolve_settings(env={"MEM_TIMEOUT": "45"}).timeout == pytest.approx(45.0)
    assert resolve_settings(
        env={"MEM_TIMEOUT": "45"}, timeout_flag=12.5
    ).timeout == pytest.approx(12.5)
    # a malformed value falls through to the next source rather than crashing
    assert resolve_settings(env={"MEM_TIMEOUT": "soon"}).timeout == pytest.approx(300.0)


def test_api_client_bounds_connect_separately_from_read():
    client = api_client(Settings(timeout=120.0))

    assert client.timeout.read == pytest.approx(120.0)
    assert client.timeout.connect == pytest.approx(10.0)
