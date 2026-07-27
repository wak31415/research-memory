import pytest

from mem.index_db import open_index
from mem.vault import Vault


@pytest.fixture
def vault(tmp_path):
    return Vault.init(tmp_path / "vault")


@pytest.fixture
def index_conn():
    return open_index(":memory:")
