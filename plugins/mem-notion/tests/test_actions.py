from types import SimpleNamespace

import httpx

from mem_notion import plugin
from mem_notion.backend import NotionStorageBackend
from mem_notion.client import NotionClient


def test_plugin_action_ingests_dirty_page_events(vault, notion_env):
    http = httpx.Client(
        transport=httpx.MockTransport(
            lambda request: httpx.Response(500, json={"unused": True})
        )
    )
    storage = NotionStorageBackend(
        vault, client=NotionClient("x", client=http), event_source=True
    )
    specs = []
    plugin.register(SimpleNamespace(add_action=specs.append))
    spec = specs[0]

    result = spec.handler(
        spec.input_model.model_validate(
            {"cursor": "webhook-4", "events": [{"page_id": "page-4"}]}
        ),
        SimpleNamespace(_service=SimpleNamespace(storage=storage)),
    )

    assert spec.name == "notion.events.ingest"
    assert result == {"accepted": 1, "cursor": "webhook-4"}
    assert list(storage.state["events"]["dirty_pages"]) == ["page-4"]
