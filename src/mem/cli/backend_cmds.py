"""Local storage-backend migration commands."""
from pathlib import Path

import typer

from mem.backend_migration import cleanup as cleanup_backend
from mem.backend_migration import migrate as migrate_backend
from mem.errors import MemError
from mem.storage import open_storage_backend_named
from mem.vault import Vault


def migrate(
    ctx: typer.Context,
    to: str = typer.Option(..., "--to"),
    copy: bool = typer.Option(False, "--copy"),
    verify: bool = typer.Option(False, "--verify"),
    cutover: bool = typer.Option(False, "--cutover"),
    vault_path: Path = typer.Option(Path("."), "--vault"),
) -> None:
    from mem.cli.main import out
    try:
        vault = Vault(vault_path)
        source_name = vault.config.storage.backend
        result = migrate_backend(
            vault, open_storage_backend_named(vault, source_name),
            open_storage_backend_named(vault, to), source_name=source_name,
            target_name=to, copy=copy, verify=verify, cutover=cutover,
        )
        out(ctx, result, lambda data: (
            f"migrated {data['copied']} entities to {data['backend']}\n"
            f"optional source cleanup:\n{data['cleanup_command']}"
        ))
    except (MemError, LookupError, ValueError) as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(code=1) from exc


def cleanup(
    ctx: typer.Context,
    migration: str = typer.Option(..., "--migration"),
    source: bool = typer.Option(False, "--source"),
    confirm: str = typer.Option(..., "--confirm"),
    vault_path: Path = typer.Option(Path("."), "--vault"),
) -> None:
    from mem.cli.main import out
    try:
        vault = Vault(vault_path)
        record = __import__("json").loads(
            (vault.mem_dir() / "migrations" / f"{migration}.json").read_text())
        result = cleanup_backend(
            vault, open_storage_backend_named(vault, record["source"]),
            migration_id=migration, confirm=confirm, source_flag=source,
        )
        out(ctx, result, lambda data: f"deleted {data['deleted']} source entities")
    except (MemError, LookupError, ValueError, FileNotFoundError) as exc:
        typer.echo(f"error: {exc}", err=True)
        raise typer.Exit(code=1) from exc
