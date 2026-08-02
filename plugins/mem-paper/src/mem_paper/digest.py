"""Optional subscription/API digest workflows."""
from __future__ import annotations

import os
from typing import Any

import httpx
from mem.errors import MemError

from mem_paper.content import replace_digest
from mem_paper.models import (
    DigestGenerateInput,
    DigestGenerateOutput,
    DigestSaveInput,
    DigestSaveOutput,
)

PROMPT = """Create a concise reimplementation-oriented digest of this research paper.
Use Markdown and cover: contributions; paper and code links; algorithm overview;
rewritten pseudocode; hyperparameters; architecture; training setup; key results;
and practical reimplementation notes. Do not invent missing details. Paper text:

"""


def _paper_fields(paper: Any) -> dict[str, Any]:
    value = paper.frontmatter.get("paper", {})
    return value if isinstance(value, dict) else {}


def digest_config(ctx: Any, *, validate_api: bool = False) -> dict[str, Any]:
    secrets = getattr(ctx, "secrets", None)
    raw = secrets.get("digest", {}) if secrets is not None else {}
    raw = raw or {}
    if not isinstance(raw, dict):
        raise MemError("[plugin.paper.digest] must be a table")
    config = {
        "mode": raw.get("mode", "none"),
        "provider": raw.get("provider", "openai"),
        "execution": raw.get("execution", "call"),
        "model": raw.get("model"),
        "api_key_env": raw.get("api_key_env"),
    }
    if config["mode"] not in {"none", "subscription", "api"}:
        raise MemError("paper digest mode must be none, subscription, or api")
    if config["mode"] == "api" and validate_api:
        if config["provider"] not in {"openai", "anthropic"}:
            raise MemError("paper digest provider must be openai or anthropic")
        if config["execution"] not in {"call", "agent"}:
            raise MemError("paper digest execution must be call or agent")
        if not config["model"]:
            raise MemError("[plugin.paper.digest] model is required for api mode")
        env = config["api_key_env"] or (
            "OPENAI_API_KEY" if config["provider"] == "openai" else "ANTHROPIC_API_KEY"
        )
        config["api_key_env"] = env
        if not os.environ.get(env):
            raise MemError(f"paper digest API key environment variable is not set: {env}")
    return config


def save_digest(inp: DigestSaveInput, ctx: Any) -> DigestSaveOutput:
    paper = ctx.entities.read(inp.paper_id)
    body = replace_digest(paper.body, inp.digest.strip())
    ctx.entities.save(
        id=paper.id, body=body, if_revision=paper.revision,
        set_fields={"paper": {**_paper_fields(paper), "digest_status": "complete"}},
        actor="paper.digest",
    )
    return DigestSaveOutput(paper_id=paper.id)


def _openai(markdown: str, config: dict[str, Any], client: httpx.Client) -> str:
    payload: dict[str, Any] = {"model": config["model"], "input": PROMPT + markdown}
    if config["execution"] == "agent":
        payload["tools"] = [{"type": "web_search"}]
    response = client.post(
        "https://api.openai.com/v1/responses",
        headers={"Authorization": f"Bearer {os.environ[config['api_key_env']]}"},
        json=payload,
    )
    response.raise_for_status()
    data = response.json()
    if isinstance(data.get("output_text"), str):
        return data["output_text"]
    return "\n".join(
        part.get("text", "")
        for item in data.get("output", [])
        for part in item.get("content", [])
        if part.get("type") == "output_text"
    )


def _anthropic(markdown: str, config: dict[str, Any], client: httpx.Client) -> str:
    payload: dict[str, Any] = {
        "model": config["model"],
        "max_tokens": 8000,
        "messages": [{"role": "user", "content": PROMPT + markdown}],
    }
    if config["execution"] == "agent":
        payload["tools"] = [
            {"type": "web_search_20250305", "name": "web_search", "max_uses": 5}
        ]
    response = client.post(
        "https://api.anthropic.com/v1/messages",
        headers={
            "x-api-key": os.environ[config["api_key_env"]],
            "anthropic-version": "2023-06-01",
        },
        json=payload,
    )
    response.raise_for_status()
    return "\n".join(
        block.get("text", "") for block in response.json().get("content", [])
        if block.get("type") == "text"
    )


def generate_digest(
    inp: DigestGenerateInput, ctx: Any, *, client: httpx.Client | None = None
) -> DigestGenerateOutput:
    config = digest_config(ctx, validate_api=True)
    paper = ctx.entities.read(inp.paper_id)
    try:
        with ctx.artifacts.open(f"{paper.path}::full-text.md") as stream:
            markdown = stream.read().decode()
        own_client = client is None
        client = client or httpx.Client(timeout=180)
        try:
            digest = (
                _openai(markdown, config, client)
                if config["provider"] == "openai"
                else _anthropic(markdown, config, client)
            ).strip()
        finally:
            if own_client:
                client.close()
        if not digest:
            raise MemError(f"{config['provider']} returned an empty digest")
        save_digest(DigestSaveInput(paper_id=paper.id, digest=digest), ctx)
        return DigestGenerateOutput(paper_id=paper.id, digest_status="complete")
    except Exception as exc:  # noqa: BLE001 - digest failures must not fail ingested papers
        current = ctx.entities.read(paper.id)
        ctx.entities.save(
            id=current.id, if_revision=current.revision,
            set_fields={
                "paper": {
                    **_paper_fields(current),
                    "digest_status": "failed",
                    "digest_error": str(exc),
                }
            },
            actor="paper.digest",
        )
        return DigestGenerateOutput(
            paper_id=paper.id,
            digest_status="failed",
            next_action=(
                "mem action invoke paper.digest.generate "
                f"--input '{{\"paper_id\":\"{paper.id}\"}}'"
            ),
        )
