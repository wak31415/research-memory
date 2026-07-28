import json
from io import BytesIO
from types import SimpleNamespace

import httpx
import pytest
from mem.errors import MemError

from mem_paper.content import DIGEST_END, DIGEST_START, paper_body
from mem_paper.digest import (
    _anthropic,
    _openai,
    digest_config,
    generate_digest,
    save_digest,
)
from mem_paper.models import DigestGenerateInput, DigestSaveInput


class Secrets:
    def __init__(self, digest):
        self.digest = digest

    def get(self, key, default=None):
        return self.digest if key == "digest" else default


def test_api_config_is_validated_before_use(monkeypatch):
    ctx = SimpleNamespace(secrets=Secrets({"mode": "api", "provider": "openai"}))
    with pytest.raises(MemError, match="model"):
        digest_config(ctx, validate_api=True)
    ctx.secrets.digest["model"] = "gpt-test"
    with pytest.raises(MemError, match="OPENAI_API_KEY"):
        digest_config(ctx, validate_api=True)
    monkeypatch.setenv("OPENAI_API_KEY", "secret")
    assert digest_config(ctx, validate_api=True)["api_key_env"] == "OPENAI_API_KEY"


@pytest.mark.parametrize("provider", ["openai", "anthropic"])
@pytest.mark.parametrize("execution,has_tools", [("call", False), ("agent", True)])
def test_provider_tools_are_agent_only(monkeypatch, provider, execution, has_tools):
    monkeypatch.setenv("TEST_KEY", "secret")
    seen = {}

    def handler(request):
        seen.update(json.loads(request.content))
        if provider == "openai":
            return httpx.Response(200, json={"output_text": "digest"})
        return httpx.Response(200, json={"content": [{"type": "text", "text": "digest"}]})

    config = {
        "model": "test-model", "execution": execution, "api_key_env": "TEST_KEY"
    }
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        result = (
            _openai("paper", config, client)
            if provider == "openai"
            else _anthropic("paper", config, client)
        )
    assert result == "digest"
    assert ("tools" in seen) is has_tools


def test_digest_save_replaces_region_idempotently():
    body = paper_body("full", digest="old")
    saved = []
    paper = SimpleNamespace(
        id="paper-1", revision="r1", body=body,
        frontmatter={"paper": {"digest_status": "action_required"}},
    )
    ctx = SimpleNamespace(
        entities=SimpleNamespace(
            read=lambda _: paper,
            save=lambda **kwargs: saved.append(kwargs),
        )
    )
    save_digest(DigestSaveInput(paper_id="paper-1", digest="new"), ctx)
    rendered = saved[0]["body"]
    assert rendered.count(DIGEST_START) == rendered.count(DIGEST_END) == 1
    assert "new" in rendered and "old" not in rendered


def test_provider_failure_is_recorded_without_losing_paper(monkeypatch):
    monkeypatch.setenv("TEST_KEY", "secret")
    paper = SimpleNamespace(
        id="paper-1", path="papers/p.md", revision="r1", body=paper_body("full"),
        frontmatter={"paper": {"digest_status": "queued"}},
    )
    saves = []
    ctx = SimpleNamespace(
        secrets=Secrets({
            "mode": "api", "provider": "openai", "execution": "call",
            "model": "test-model", "api_key_env": "TEST_KEY",
        }),
        entities=SimpleNamespace(
            read=lambda _: paper,
            save=lambda **kwargs: saves.append(kwargs),
        ),
        artifacts=SimpleNamespace(open=lambda _: BytesIO(b"marker markdown")),
    )
    transport = httpx.MockTransport(
        lambda request: httpx.Response(503, text="provider unavailable")
    )
    with httpx.Client(transport=transport) as client:
        result = generate_digest(DigestGenerateInput(paper_id=paper.id), ctx, client=client)

    assert result.digest_status == "failed"
    assert result.next_action.startswith("mem action invoke paper.digest.generate")
    assert saves[0]["set_fields"]["paper"]["digest_status"] == "failed"
