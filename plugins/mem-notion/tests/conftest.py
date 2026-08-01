from types import SimpleNamespace

import pytest


@pytest.fixture
def notion_env(monkeypatch):
    monkeypatch.setenv("NOTION_API_TOKEN", "test-token")
    monkeypatch.setenv("NOTION_PARENT_PAGE_ID", "test-parent")


@pytest.fixture
def vault(tmp_path):
    notion = SimpleNamespace(
        token_env="NOTION_API_TOKEN", parent_page_id_env="NOTION_PARENT_PAGE_ID"
    )
    storage = SimpleNamespace(notion=notion)
    return SimpleNamespace(
        root=tmp_path, config=SimpleNamespace(storage=storage, plugin={})
    )
