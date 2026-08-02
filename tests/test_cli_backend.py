from types import SimpleNamespace

import typer
from typer.testing import CliRunner

from mem.cli import backend_cmds
from mem.vault import Vault

from test_backend_migration import Backend, TEXT


def _app():
    app = typer.Typer()

    @app.callback()
    def callback(ctx: typer.Context):
        ctx.obj = SimpleNamespace(json=False)

    backend = typer.Typer()
    backend.command("migrate")(backend_cmds.migrate)
    backend.command("cleanup")(backend_cmds.cleanup)
    app.add_typer(backend, name="backend")
    return app


def test_cli_migrate_prints_exact_cleanup_and_cli_cleanup_uses_it(tmp_path, monkeypatch):
    vault_path = tmp_path / "vault"
    Vault.init(vault_path)
    source, target = Backend({"papers/test.md": TEXT}), Backend()
    providers = {"file": source, "notion": target}
    monkeypatch.setattr(
        backend_cmds, "open_storage_backend_named",
        lambda vault, name: providers[name],
    )
    runner, app = CliRunner(), _app()
    migrated = runner.invoke(app, [
        "backend", "migrate", "--to", "notion", "--copy", "--verify", "--cutover",
        "--vault", str(vault_path),
    ])
    assert migrated.exit_code == 0, migrated.output
    cleanup_command = migrated.output.strip().splitlines()[-1]
    assert cleanup_command.startswith("mem backend cleanup --migration ")
    args = cleanup_command.split()[3:]
    cleaned = runner.invoke(app, ["backend", "cleanup", *args, "--vault", str(vault_path)])
    assert cleaned.exit_code == 0, cleaned.output
    assert source.values == {}


def test_cli_refuses_incomplete_migration(tmp_path, monkeypatch):
    vault_path = tmp_path / "vault"
    Vault.init(vault_path)
    backend = Backend()
    monkeypatch.setattr(
        backend_cmds, "open_storage_backend_named", lambda vault, name: backend,
    )
    result = CliRunner().invoke(_app(), [
        "backend", "migrate", "--to", "notion", "--copy", "--vault", str(vault_path),
    ])
    assert result.exit_code == 1
    assert "--copy --verify --cutover" in result.output
