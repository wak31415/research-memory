"""Pluggable text-embedding providers, selected by a ``"<prefix>:<model>"``
spec string. ``get_embedder("")`` returns ``None`` so callers can fall back to
keyword-only search when no embedder is configured.
"""
from typing import Callable, Protocol

from mem.errors import MemError


class Embedder(Protocol):
    model_id: str
    dims: int
    def embed(self, texts: list[str]) -> list[list[float]]: ...


_REGISTRY: dict[str, Callable[[str], Embedder]] = {}


def register_embedder(prefix: str, factory: Callable[[str], Embedder]) -> None:
    """Register ``factory(spec)`` to build an ``Embedder`` for specs whose prefix is ``prefix``."""
    _REGISTRY[prefix] = factory


def get_embedder(spec: str) -> Embedder | None:
    """Resolve ``spec`` via the prefix before its first ``":"``; "" means no embedder configured."""
    if not spec:
        return None
    prefix, _, _ = spec.partition(":")
    try:
        factory = _REGISTRY[prefix]
    except KeyError:
        known = ", ".join(sorted(_REGISTRY)) or "(none registered)"
        raise MemError(f"Unknown embedder prefix '{prefix}'. Known prefixes: {known}") from None
    return factory(spec)


# Deferred: triggers the shipped providers' registration; they import register_embedder back.
from mem.embed import fake, local, openai  # noqa: E402,F401
