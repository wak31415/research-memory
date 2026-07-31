"""Local sentence-transformers embedder. ``sentence-transformers`` is
imported lazily, at construction time, so the ``embed`` extra is only
required when a vault configures a ``local:`` embedder.
"""
from mem.embed import register_embedder
from mem.errors import MemError


class LocalEmbedder:
    def __init__(self, spec: str):
        _, _, self.model_id = spec.partition(":")
        try:
            from sentence_transformers import SentenceTransformer
        except ImportError as exc:
            raise MemError(
                f"Local embedder '{self.model_id}' requires sentence-transformers. "
                "Install the embed extra with: uv sync --extra embed (from a checkout) "
                "or uv tool install 'mem-research[embed]'"
            ) from exc
        self._model = SentenceTransformer(self.model_id)
        self.dims = self._model.get_sentence_embedding_dimension()

    def embed(self, texts: list[str]) -> list[list[float]]:
        return self._model.encode(texts).tolist()


register_embedder("local", LocalEmbedder)
