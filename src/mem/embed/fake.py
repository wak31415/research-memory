"""Deterministic, dependency-free embedder shipped in the real package (not
tests) so the plugin test harness can use it too: vectors derive from the
input text's SHA-256 hash, so equal text always yields an equal vector.
"""
import hashlib

from mem.embed import register_embedder

DIMS = 8


class FakeEmbedder:
    model_id = "fake:test"
    dims = DIMS

    def __init__(self, spec: str = "fake:test"):
        pass  # spec is accepted but ignored: one fixed identity

    def embed(self, texts: list[str]) -> list[list[float]]:
        return [_vector(text) for text in texts]


def _vector(text: str) -> list[float]:
    digest = hashlib.sha256(text.encode("utf-8")).digest()
    return [(b / 127.5) - 1.0 for b in digest[:DIMS]]


register_embedder("fake", FakeEmbedder)
