"""Plugin install flow (spec §11): `uv pip install` runs as a subprocess into the env of
the RUNNING mem interpreter (trust model is pip's); pin lands in <vault>/.mem/plugins.toml."""
import json
import re
import subprocess
import sys
import tomllib
from importlib import invalidate_caches
from importlib.metadata import (
    PackageNotFoundError, distributions, entry_points, version as pkg_version)
from pathlib import Path

from mem.cli.client import CliError

_NAME = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9._-]*[A-Za-z0-9])?$")  # dist name: also the TOML key
_URL = ("https://", "git+https://")
RESTART_HINT = "restart the server to pick it up"

def _require_vault(vault: Path) -> None:
    if not (vault / ".mem" / "config.toml").exists():
        raise CliError(1, f"error: no vault at {vault}; run 'mem init' first")

def _read_pins(vault: Path) -> dict:
    path = vault / ".mem" / "plugins.toml"
    return tomllib.loads(path.read_text(encoding="utf-8")).get("plugins", {}) if path.exists() else {}

def _escape(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"')

def _write_pins(vault: Path, pins: dict) -> None:
    body = "".join(f'[plugins."{_escape(n)}"]\nsource = "{_escape(p["source"])}"\n'
                   f'version = "{_escape(p["version"])}"\n\n' for n, p in sorted(pins.items()))
    try:
        tomllib.loads(body)  # validate the assembled TOML BEFORE it ever touches disk
    except tomllib.TOMLDecodeError as exc:
        raise CliError(1, f"error: assembled plugins TOML is invalid: {exc}") from exc
    (vault / ".mem" / "plugins.toml").write_text(body, encoding="utf-8")

def _run(*args: str) -> None:
    # --python pins the target to the interpreter running mem (uv tool env, venv, or system)
    # instead of whatever venv the caller happens to have active, which the server never sees.
    cmd = ["uv", "pip", args[0], "--python", sys.executable, *args[1:]]
    result = subprocess.run(cmd, capture_output=True, text=True)
    if result.returncode != 0:
        raise CliError(1, f"error: {(result.stderr or result.stdout).strip()}")

def _local_project(source: str) -> tuple[str, str]:
    """Local checkout (how the official monorepo plugins ship) -> (absolute path, dist name)."""
    path = Path(source).expanduser()
    manifest = path / "pyproject.toml"
    try:
        project = tomllib.loads(manifest.read_text(encoding="utf-8")).get("project", {})
    except (OSError, tomllib.TOMLDecodeError) as exc:
        raise CliError(1, f"error: no Python project at '{source}' ({manifest}: {exc})") from exc
    return str(path.resolve()), str(project.get("name") or "")

def _url_key(url: str) -> str:
    """A URL requirement reduced to what PEP 610 ``direct_url.json`` records for it: no
    ``git+`` scheme prefix, no ``#fragment``, no ``@rev`` (uv files that under vcs_info)."""
    base = url.partition("#")[0]
    base = base[4:] if base.startswith("git+") else base
    head, sep, tail = base.rpartition("/")  # a rev follows the LAST '/', unlike credentials
    return (head + sep + tail.partition("@")[0]).rstrip("/")

def _subdirectory(url: str) -> str:
    fragment = dict(p.split("=", 1) for p in url.partition("#")[2].split("&") if "=" in p)
    return fragment.get("subdirectory", "").strip("/")

def _installed_from(url: str) -> str:
    """Distribution name that this URL actually installed, read back from the PEP 610
    ``direct_url.json`` uv writes. Least fragile of the options: uv's own output names
    nothing when the package was already satisfied ("Checked 1 package"), and a
    before/after metadata diff cannot tell the plugin apart from the deps it pulled in."""
    invalidate_caches()  # the dist-info landed after this process started
    want = (_url_key(url), _subdirectory(url))
    for dist in distributions():
        try:
            recorded = json.loads(dist.read_text("direct_url.json") or "{}")
        except (OSError, ValueError):
            continue
        if not isinstance(recorded, dict):
            continue
        if (_url_key(str(recorded.get("url", ""))),
                str(recorded.get("subdirectory") or "").strip("/")) == want:
            return str(dist.metadata["Name"] or "")
    return ""

def _resolve(source: str) -> tuple[str, str, str | None]:
    """-> (pin source, uv pip target, distribution name) for a path, https URL, or pypi name.
    A URL's name is None: only the install itself knows it (``_installed_from``)."""
    if source.startswith(("http://", "git+http://")):
        raise CliError(1, "error: plugin URLs must use HTTPS")
    if source.startswith(_URL):
        # pass the URL through untouched -- uv already understands `#subdirectory=`, which is
        # how the official monorepo plugins are reached without cloning the repo first
        return source, source if source.startswith("git+") else f"git+{source}", None
    if source.startswith((".", "/", "~")) or "/" in source:  # meant as a local path, not a name
        path, name = _local_project(source)  # pin the ABSOLUTE path so `update` resolves anywhere
        return path, path, name
    return source, source, source  # pypi name: also the pip target and the pin key

def install(vault: Path, source: str, *, reinstall: bool = False) -> dict:
    _require_vault(vault)
    if not source or not source.strip():
        raise CliError(1, "error: source must not be empty")
    source, target, name = _resolve(source)
    if name is not None and not _NAME.match(name):
        raise CliError(1, f"error: invalid plugin name '{name}' derived from '{source}'")
    pins = _read_pins(vault)
    _run(*(("install", "--reinstall", target) if reinstall else ("install", target)))
    if name is None and not _NAME.match(name := _installed_from(target)):
        raise CliError(1, f"error: installed '{source}' but cannot tell which distribution "
                          "it provides; install it by PyPI name or local path instead")
    try:
        installed = pkg_version(name)
    except PackageNotFoundError as exc:
        raise CliError(1, f"error: '{name}' installed but not found by importlib.metadata") from exc
    pins[name] = {"source": source, "version": installed}
    _write_pins(vault, pins)
    return {"name": name, "version": installed, "hint": RESTART_HINT}

def update(vault: Path, name: str) -> dict:
    _require_vault(vault)
    pins = _read_pins(vault)
    if name not in pins:
        raise CliError(1, f"error: plugin '{name}' is not installed")
    return install(vault, pins[name]["source"], reinstall=True)

def remove(vault: Path, name: str) -> dict:
    _require_vault(vault)
    pins = _read_pins(vault)
    if name not in pins:
        raise CliError(1, f"error: plugin '{name}' is not installed")
    _run("uninstall", name)
    del pins[name]
    _write_pins(vault, pins)
    return {"name": name, "removed": True, "hint": RESTART_HINT}

def list_plugins(vault: Path) -> list[dict]:
    _require_vault(vault)
    pins = _read_pins(vault)
    loaded = set()  # key by DISTRIBUTION name (the pin key), not the entry-point name,
    for ep in entry_points(group="mem.plugins"):  # so one dist never splits into two rows
        dist = getattr(ep, "dist", None)  # EntryPoint.dist (3.10+); may be None -> fall back
        loaded.add(dist.name if dist is not None else ep.name)
    return [{"name": n, "source": pins.get(n, {}).get("source"),
            "version": pins.get(n, {}).get("version"), "loaded": n in loaded}
           for n in sorted(set(pins) | loaded)]
