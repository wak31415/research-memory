"""OpenAI-compatible embeddings provider: POSTs to ``{base}/embeddings`` via
httpx. ``MEM_OPENAI_BASE_URL`` also targets self-hosted, API-compatible servers.
"""
import os

import httpx

from mem.embed import register_embedder
from mem.errors import MemError

ONLINE_MODEL_DIMS: dict[str, int] = {
    "text-embedding-3-small": 1536,
    "text-embedding-3-large": 3072,
    "text-embedding-ada-002": 1536,
    "mistral-embed": 1024,
}


class OpenAIEmbedder:
    def __init__(self, spec: str):
        _, _, self.model_id = spec.partition(":")
        try:
            self.dims = ONLINE_MODEL_DIMS[self.model_id]
        except KeyError:
            supported = ", ".join(sorted(ONLINE_MODEL_DIMS))
            raise MemError(
                f"Unsupported online embedding model '{self.model_id}'. "
                f"Supported models: {supported}"
            ) from None
        api_key = os.environ.get("OPENAI_API_KEY")
        if not api_key:
            raise MemError("OPENAI_API_KEY is not set; required for the openai embedder")
        self._api_key = api_key
        self._base_url = os.environ.get("MEM_OPENAI_BASE_URL", "https://api.openai.com/v1")

    def embed(self, texts: list[str]) -> list[list[float]]:
        with httpx.Client() as client:
            response = client.post(
                f"{self._base_url}/embeddings",
                json={"model": self.model_id, "input": texts},
                headers={"Authorization": f"Bearer {self._api_key}"},
            )
        response.raise_for_status()
        vectors = [item["embedding"] for item in response.json()["data"]]
        bad_widths = sorted({len(vector) for vector in vectors if len(vector) != self.dims})
        if bad_widths:
            raise MemError(
                f"Embedding model '{self.model_id}' returned vector width(s) "
                f"{bad_widths}; expected {self.dims}"
            )
        return vectors


register_embedder("openai", OpenAIEmbedder)
