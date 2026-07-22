"""OpenAI-compatible embeddings provider: POSTs to ``{base}/embeddings`` via
httpx. ``MEM_OPENAI_BASE_URL`` also targets self-hosted, API-compatible servers.
"""
import os

import httpx

from mem.embed import register_embedder
from mem.errors import MemError


class OpenAIEmbedder:
    def __init__(self, spec: str):
        _, _, self.model_id = spec.partition(":")
        api_key = os.environ.get("OPENAI_API_KEY")
        if not api_key:
            raise MemError("OPENAI_API_KEY is not set; required for the openai embedder")
        self._api_key = api_key
        self._base_url = os.environ.get("MEM_OPENAI_BASE_URL", "https://api.openai.com/v1")
        self.dims = 0  # unknown until the first response is parsed

    def embed(self, texts: list[str]) -> list[list[float]]:
        with httpx.Client() as client:
            response = client.post(
                f"{self._base_url}/embeddings",
                json={"model": self.model_id, "input": texts},
                headers={"Authorization": f"Bearer {self._api_key}"},
            )
        response.raise_for_status()
        vectors = [item["embedding"] for item in response.json()["data"]]
        if vectors:
            self.dims = len(vectors[0])
        return vectors


register_embedder("openai", OpenAIEmbedder)
