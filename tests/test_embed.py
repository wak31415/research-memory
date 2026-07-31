"""Tests for the embedder registry and its shipped providers (fake/openai/local)."""
import sys
from types import SimpleNamespace

import pytest

from mem.embed import get_embedder, register_embedder
from mem.embed.fake import FakeEmbedder
from mem.embed.openai import ONLINE_MODEL_DIMS
from mem.errors import MemError


def test_empty_spec_means_no_embedder():
    assert get_embedder("") is None


def test_fake_embedder_is_deterministic_with_eight_dims_in_range():
    embedder = get_embedder("fake:test")
    assert isinstance(embedder, FakeEmbedder) and embedder.dims == 8
    same_a, same_b = embedder.embed(["same text", "same text"])
    assert same_a == same_b and len(same_a) == 8 and all(-1.0 <= x <= 1.0 for x in same_a)
    diff_a, diff_b = embedder.embed(["alpha", "beta"])
    assert diff_a != diff_b


def test_unknown_prefix_names_known_prefixes_and_registering_a_new_one_works():
    with pytest.raises(MemError) as exc_info:
        get_embedder("bogus:whatever")
    message = str(exc_info.value)
    assert "fake" in message and "local" in message and "openai" in message
    register_embedder("custom", lambda spec: FakeEmbedder(spec))
    assert isinstance(get_embedder("custom:anything"), FakeEmbedder)


def test_openai_missing_api_key_raises(monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    with pytest.raises(MemError):
        get_embedder("openai:text-embedding-3-small")


def test_openai_rejects_unknown_model_with_supported_list(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    with pytest.raises(MemError) as exc_info:
        get_embedder("openai:unknown-model")
    message = str(exc_info.value)
    assert "Unsupported online embedding model 'unknown-model'" in message
    assert all(model in message for model in ONLINE_MODEL_DIMS)


def test_openai_embed_posts_expected_request_and_parses_response(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    monkeypatch.setenv("MEM_OPENAI_BASE_URL", "https://example.test/v1")
    captured = {}
    expected = [0.1] * ONLINE_MODEL_DIMS["text-embedding-3-small"]
    response = SimpleNamespace(
        raise_for_status=lambda: None,
        json=lambda: {"data": [{"embedding": expected}]},
    )

    def fake_post(self, url, *, json=None, headers=None):
        captured.update(url=url, json=json, headers=headers)
        return response

    monkeypatch.setattr("httpx.Client.post", fake_post)
    embedder = get_embedder("openai:text-embedding-3-small")
    vectors = embedder.embed(["hello"])

    assert captured["url"] == "https://example.test/v1/embeddings"
    assert captured["json"] == {"model": "text-embedding-3-small", "input": ["hello"]}
    assert captured["headers"]["Authorization"] == "Bearer sk-test"
    assert vectors == [expected] and embedder.dims == 1536


def test_openai_rejects_response_width_mismatch(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "sk-test")
    response = SimpleNamespace(
        raise_for_status=lambda: None,
        json=lambda: {"data": [{"embedding": [0.1, 0.2, 0.3]}]},
    )
    monkeypatch.setattr("httpx.Client.post", lambda *args, **kwargs: response)
    embedder = get_embedder("openai:text-embedding-3-small")
    with pytest.raises(MemError, match="expected 1536"):
        embedder.embed(["hello"])


def test_local_missing_sentence_transformers_raises_with_install_hint(monkeypatch):
    monkeypatch.setitem(sys.modules, "sentence_transformers", None)
    with pytest.raises(MemError) as exc_info:
        get_embedder("local:bge-small-en-v1.5")
    message = str(exc_info.value)
    assert "uv sync --extra embed" in message
    assert "uv tool install 'mem-research[embed]'" in message


def test_local_install_hint_names_real_distribution_and_uv(monkeypatch):
    """`mem` is an unrelated PyPI project: our distribution is `mem-research`,
    and the documented install flows are uv-based, not pip (issue #84).
    """
    monkeypatch.setitem(sys.modules, "sentence_transformers", None)
    with pytest.raises(MemError) as exc_info:
        get_embedder("local:bge-small-en-v1.5")
    message = str(exc_info.value)
    assert "mem[embed]" not in message
    assert "pip install" not in message
