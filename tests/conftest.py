import pytest
from fastapi.testclient import TestClient

from mem.cli import client as client_mod
from mem.index_db import open_index
from mem.server.app import create_app
from mem.vault import Vault


@pytest.fixture
def vault(tmp_path):
    return Vault.init(tmp_path / "vault")


@pytest.fixture
def index_conn():
    return open_index(":memory:")


@pytest.fixture
def cli_transport(monkeypatch):
    """Route ``mem.cli.client`` requests to an in-process ASGI app over ``svc``."""
    def _install(svc, *, raise_server_exceptions: bool = True) -> None:
        # raise_server_exceptions=False keeps a 500 a *response*, as a real server would
        client = TestClient(create_app(svc), raise_server_exceptions=raise_server_exceptions)
        monkeypatch.setattr(client_mod, "TRANSPORT_OVERRIDE", client._transport)
    return _install
