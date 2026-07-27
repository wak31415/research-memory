"""Plugin install flow (spec §11): `uv pip install` runs as a subprocess into the
CURRENT env (trust model is pip's); pin lands in <vault>/.mem/plugins.toml."""
import re
import subprocess
import tomllib
from importlib.metadata import PackageNotFoundError, entry_points, version as pkg_version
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
    result = subprocess.run(["uv", "pip", *args], capture_output=True, text=True)
    if result.returncode != 0:
        raise CliError(1, f"error: {(result.stderr or result.stdout).strip()}")

def install(vault: Path, source: str, *, reinstall: bool = False) -> dict:
    _require_vault(vault)
    if not source or not source.strip():
        raise CliError(1, "error: source must not be empty")
    if source.startswith(("http://", "git+http://")):
        raise CliError(1, "error: plugin URLs must use HTTPS")
    if not source.startswith(_URL):  # pypi name: also the pip target
        name = target = source
    else:
        target = source if source.startswith("git+") else f"git+{source}"
        base = source.rstrip("/").rsplit("/", 1)[-1]  # github URL: repo basename, .git stripped
        name = base[:-4] if base.endswith(".git") else base
    if not name or not _NAME.match(name):
        raise CliError(1, f"error: invalid plugin name '{name}' derived from '{source}'")
    pins = _read_pins(vault)
    _run(*(("install", "--reinstall", target) if reinstall else ("install", target)))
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
