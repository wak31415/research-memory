"""Optional, explicitly selected summary-agent provider hook."""
from collections.abc import Callable
from typing import Any

from mem.errors import MemError

SummaryAgent = Callable[[str, Any, Any], str]
_PROVIDERS: dict[str, SummaryAgent] = {}


def register_summary_agent(name: str, provider: SummaryAgent) -> None:
    if not name or name in _PROVIDERS:
        raise ValueError(f"summary agent already registered or invalid: {name!r}")
    _PROVIDERS[name] = provider


def unregister_summary_agent(name: str) -> None:
    _PROVIDERS.pop(name, None)


def summarize(name: str | None, markdown: str, request: Any, ctx: Any) -> str | None:
    if name is None:
        return None
    try:
        provider = _PROVIDERS[name]
    except KeyError as exc:
        raise MemError(f"unknown paper summary agent '{name}'") from exc
    try:
        result = provider(markdown, request, ctx).strip()
    except Exception as exc:
        raise MemError(f"paper summary agent '{name}' failed: {exc}") from exc
    if not result:
        raise MemError(f"paper summary agent '{name}' returned an empty summary")
    return result
