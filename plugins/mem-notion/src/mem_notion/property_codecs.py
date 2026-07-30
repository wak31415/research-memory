"""Lossless codecs for mem fields promoted to native Notion properties."""
from __future__ import annotations

import json
import math
from collections.abc import Mapping, Sequence
from typing import Any

from .schema import IMPACTS, OUTCOMES


def rich_text(value: object) -> dict[str, Any]:
    text = "" if value is None else str(value)
    return {
        "rich_text": [
            {"text": {"content": text[index : index + 2000]}}
            for index in range(0, len(text), 2000)
        ]
    }


def property_text(prop: Mapping[str, Any]) -> str:
    kind = str(
        prop.get("type") or next(
            (name for name in ("rich_text", "title", "select", "date") if name in prop), "")
    )
    value = prop.get(kind)
    if kind in {"rich_text", "title"}:
        return "".join(
            item.get("plain_text") or item.get("text", {}).get("content", "")
            for item in value or []
        )
    if kind == "select":
        return str((value or {}).get("name", ""))
    if kind == "date":
        return str((value or {}).get("start", ""))
    return ""


def canonical_project_keys(fields: Mapping[str, Any]) -> list[str]:
    value = fields.get("projects")
    if value is None:
        legacy = fields.get("project")
        value = [] if legacy is None else [legacy]
    if isinstance(value, str) or not isinstance(value, Sequence):
        raise ValueError("projects must be a list of project keys")
    keys: list[str] = []
    for item in value:
        key = str(item)
        if key and key not in keys:
            keys.append(key)
    return keys


def encode_project_keys(keys: Sequence[str]) -> dict[str, Any]:
    return rich_text(json.dumps(list(keys), separators=(",", ":"), ensure_ascii=False))


def decode_project_keys(prop: Mapping[str, Any]) -> list[str]:
    text = property_text(prop)
    if not text:
        return []
    try:
        value = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ValueError("Project Keys must contain a JSON list") from exc
    if not isinstance(value, list) or not all(isinstance(key, str) and key for key in value):
        raise ValueError("Project Keys must contain a JSON list of non-empty strings")
    return list(dict.fromkeys(value))


def encode_managed_fields(
    category: str,
    fields: Mapping[str, Any],
    *,
    project_page_ids: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Encode category-specific fields; unresolved keys remain in Project Keys."""
    if category == "project":
        key = fields.get("project_key")
        return {"Project Key": rich_text(key)} if key is not None else {}

    keys = canonical_project_keys(fields)
    result: dict[str, Any] = {"Project Keys": encode_project_keys(keys)}
    pages = project_page_ids or {}
    result["Projects"] = {"relation": [{"id": pages[key]} for key in keys if key in pages]}
    if category != "experiment":
        return result

    outcome = fields.get("outcome")
    if outcome is not None and outcome not in OUTCOMES:
        raise ValueError(f"outcome must be one of {', '.join(OUTCOMES)}")
    impact = fields.get("estimated_impact")
    if impact is not None and impact not in IMPACTS:
        raise ValueError(f"estimated_impact must be one of {', '.join(IMPACTS)}")
    gpu_hours = fields.get("estimated_gpu_hours")
    if gpu_hours is not None:
        gpu_hours = float(gpu_hours)
        if not math.isfinite(gpu_hours) or gpu_hours < 0:
            raise ValueError("estimated_gpu_hours must be finite and non-negative")
    result.update(
        {
            "Outcome": {"select": {"name": outcome} if outcome is not None else None},
            "Est. GPU hours": {"number": gpu_hours},
            "Est. impact": {"select": {"name": impact} if impact is not None else None},
        }
    )
    return result


def decode_managed_fields(
    category: str,
    properties: Mapping[str, Any],
    *,
    project_keys_by_page: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    if category == "project":
        key = property_text(properties.get("Project Key", {}))
        return {"project_key": key} if key else {}

    keys = decode_project_keys(properties.get("Project Keys", {}))
    if not keys:
        lookup = project_keys_by_page or {}
        keys = [
            lookup[item["id"]]
            for item in properties.get("Projects", {}).get("relation", [])
            if item.get("id") in lookup
        ]
    if not keys:
        legacy = property_text(properties.get("Project", {}))
        keys = [legacy] if legacy else []
    result: dict[str, Any] = {"projects": keys} if keys else {}
    if category == "experiment":
        outcome = property_text(properties.get("Outcome", {}))
        impact = property_text(properties.get("Est. impact", {}))
        gpu_hours = properties.get("Est. GPU hours", {}).get("number")
        if outcome:
            result["outcome"] = outcome
        if impact:
            result["estimated_impact"] = impact
        if gpu_hours is not None:
            result["estimated_gpu_hours"] = gpu_hours
    return result
