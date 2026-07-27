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
_CONTEXT_KEYS = ("url", "token_env", "project")     # the only context keys honored
TRANSPORT_OVERRIDE: httpx.BaseTransport | None = None  # tests inject an ASGI transport

class Settings(BaseModel):
    url: str = _DEFAULT_URL
    token: str = ""
    project: str | None = None

class CliError(Exception):  # exit_code: 1 = API/HTTP error, 2 = transport failure
    def __init__(self, exit_code: int, message: str):
        super().__init__(message)
        self.exit_code = exit_code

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

def resolve_settings(url_flag: str | None = None, token_flag: str | None = None,
                     cwd: Path | None = None, env: Mapping[str, str] | None = None) -> Settings:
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
    return Settings(url=url, token=token, project=ctx.get("project"))

def api_client(settings: Settings) -> httpx.Client:
    headers = {"Authorization": f"Bearer {settings.token}"} if settings.token else {}
    override = {"transport": TRANSPORT_OVERRIDE} if TRANSPORT_OVERRIDE is not None else {}
    return httpx.Client(base_url=settings.url, headers=headers, **override)

def _detail(resp: httpx.Response) -> str:
    try:
        return str(resp.json()["detail"])
    except (ValueError, KeyError, TypeError):
        return resp.text or f"HTTP {resp.status_code}"

def request(client: httpx.Client, method: str, path: str, *, json_body=None,
            params=None, headers=None) -> httpx.Response:
    """Map 4xx/5xx -> CliError(1, JSON detail); transport errors -> CliError(2, URL)."""
    try:
        resp = client.request(method, path, json=json_body, params=params, headers=headers)
    except httpx.TransportError as exc:
        raise CliError(2, f"cannot reach mem server at {client.base_url}: {exc}") from exc
    if resp.status_code >= 400:
        raise CliError(1, f"error: {_detail(resp)}")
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
