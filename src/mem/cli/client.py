"""CLI transport + settings resolution over the WP-D HTTP API. Precedence:
flags > MEM_URL/MEM_TOKEN env > context file (walk-up .mem.yaml / .config/mem.yaml)
> builtins. Tests set TRANSPORT_OVERRIDE to an in-process ASGI transport over
create_app(service) -- real end-to-end, no sockets."""
import os
from collections.abc import Mapping
from functools import wraps
from pathlib import Path

import httpx
import typer
from pydantic import BaseModel
from ruamel.yaml import YAML

_DEFAULT_URL = "http://127.0.0.1:6363"
_CONTEXT_NAMES = (".mem.yaml", ".config/mem.yaml")  # per-dir walk-up search order
_CONTEXT_KEYS = ("url", "token_env", "project", "timeout")  # the only context keys honored
# Admin work on a Notion-backed vault (sync, reindex, schema apply/repair)
# scans every page at a few requests per second, so minutes is normal. Still
# bounded, so a genuinely hung server fails instead of hanging forever.
_DEFAULT_TIMEOUT = 300.0
_CONNECT_TIMEOUT = 10.0
TRANSPORT_OVERRIDE: httpx.BaseTransport | None = None  # tests inject an ASGI transport

class Settings(BaseModel):
    url: str = _DEFAULT_URL
    token: str = ""
    project: str | None = None
    timeout: float = _DEFAULT_TIMEOUT

class CliError(Exception):  # exit_code: 1 = API/HTTP error, 2 = transport failure
    def __init__(self, exit_code: int, message: str, status: int | None = None):
        super().__init__(message)
        self.exit_code = exit_code
        self.status = status  # HTTP status when the server answered, else None

def find_context_file(start: Path) -> Path | None:
    start = start.resolve()
    for directory in (start, *start.parents):
        for name in _CONTEXT_NAMES:
            if (candidate := directory / name).is_file():
                return candidate
    return None

def load_context(path: Path) -> dict:
    with path.open() as f:
        data = YAML(typ="safe").load(f)
    return {k: data[k] for k in _CONTEXT_KEYS if k in data} if isinstance(data, dict) else {}

def _timeout(flag: float | None, env: Mapping[str, str], ctx: Mapping[str, object]) -> float:
    for value in (flag, env.get("MEM_TIMEOUT"), ctx.get("timeout")):
        if value in (None, ""):
            continue
        try:
            return float(value)
        except (TypeError, ValueError):
            continue
    return _DEFAULT_TIMEOUT


def resolve_settings(url_flag: str | None = None, token_flag: str | None = None,
                     cwd: Path | None = None, env: Mapping[str, str] | None = None,
                     timeout_flag: float | None = None) -> Settings:
    """token via env[token_env]; project comes ONLY from context; env defaults to os.environ.
    Security: MEM_TOKEN is skipped when the URL came from a (possibly malicious) context file."""
    env = os.environ if env is None else env
    path = find_context_file(Path.cwd() if cwd is None else cwd)
    ctx = load_context(path) if path is not None else {}
    env_url = env.get("MEM_URL")
    url_from_context = not url_flag and not env_url and bool(ctx.get("url"))
    url = url_flag or env_url or ctx.get("url") or _DEFAULT_URL
    mem_token = "" if url_from_context else env.get("MEM_TOKEN") or ""
    token = token_flag or mem_token
    if not token and ctx.get("token_env"):
        token = env.get(ctx["token_env"], "")  # indirection: file names the env var
    return Settings(url=url, token=token, project=ctx.get("project"),
                    timeout=_timeout(timeout_flag, env, ctx))

def api_client(settings: Settings) -> httpx.Client:
    headers = {"Authorization": f"Bearer {settings.token}"} if settings.token else {}
    override = {"transport": TRANSPORT_OVERRIDE} if TRANSPORT_OVERRIDE is not None else {}
    timeout = httpx.Timeout(
        settings.timeout, connect=_CONNECT_TIMEOUT, write=_CONNECT_TIMEOUT
    )
    return httpx.Client(
        base_url=settings.url, headers=headers, timeout=timeout, **override
    )

# 428 = a conditional write arrived without a revision. The server's detail speaks
# HTTP ("If-Match"), so the CLI names its own flag and where a revision comes from.
# The hint goes FIRST: the last line of a failure is always the error itself, so
# `| tail -1` and log scrapers read the verdict (issue #119).
_IF_MATCH_HINT = ("hint: pass --if-revision <revision>; "
                  "get the current one from 'mem read <id>'\n")

def _detail(resp: httpx.Response) -> str:
    """``{"detail": ...}`` for handled errors; ``{"error": ..., "request_id": ...}`` for
    an unhandled 500 -- render the id so it can be matched to the server-side traceback."""
    try:
        body = resp.json()
    except ValueError:
        return resp.text or f"HTTP {resp.status_code}"
    if isinstance(body, dict) and "error" in body:
        request_id = body.get("request_id")
        return f"{body['error']} (request {request_id})" if request_id else str(body["error"])
    try:
        return str(body["detail"])
    except (KeyError, TypeError):
        return resp.text or f"HTTP {resp.status_code}"

# A request that never answered is not a request that never landed: the server
# commits a write before it renders the response, so a client-side timeout can
# report FAIL for a save that succeeded, and a blind retry re-applies it (issue
# #145). Say so, and name the deadline that was hit and where to raise it. The
# hint goes first for the same reason ``_IF_MATCH_HINT`` does.
_TIMEOUT_HINT = ("hint: the server may have applied this request already; re-read before "
                 "retrying, and raise the deadline with --timeout or MEM_TIMEOUT\n")

def _timed_out(exc: httpx.TransportError) -> bool:
    """A deadline hit after the request went out -- a connect timeout means it never did."""
    return isinstance(exc, httpx.TimeoutException) and not isinstance(exc, httpx.ConnectTimeout)

def request(client: httpx.Client, method: str, path: str, *, json_body=None,
            params=None, headers=None) -> httpx.Response:
    """Map 4xx/5xx -> CliError(1, JSON detail); transport errors -> CliError(2, URL)."""
    try:
        resp = client.request(method, path, json=json_body, params=params, headers=headers)
    except httpx.TransportError as exc:
        if _timed_out(exc):
            deadline = client.timeout.read
            raise CliError(2, f"{_TIMEOUT_HINT}error: no answer from mem server at "
                              f"{client.base_url}"
                              + (f" within {deadline:g}s" if deadline else "")) from exc
        raise CliError(2, f"cannot reach mem server at {client.base_url}: {exc}") from exc
    if resp.status_code >= 400:
        hint = _IF_MATCH_HINT if resp.status_code == 428 else ""
        raise CliError(1, f"{hint}error: {_detail(resp)}", status=resp.status_code)
    return resp

def cli_guard(fn):
    """Turn a command's CliError into a stderr message + matching exit code (no traceback)."""
    @wraps(fn)
    def wrapped(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except CliError as exc:
            typer.echo(str(exc), err=True)
            raise typer.Exit(exc.exit_code) from exc
    return wrapped
