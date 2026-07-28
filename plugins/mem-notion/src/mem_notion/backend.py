"""Canonical Notion storage backend using one managed data source per category."""
from __future__ import annotations

import hashlib
import json
import os
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from mem.errors import MemError, NotFoundError, RevisionMismatchError, StorageConflictError
from mem.frontmatter import new_document, parse_document, render_document
from mem.storage import InlineAsset, ScanBatch, StoredContent

from .client import NotionClient

STANDARD_PROPERTIES = {
    "Title": {"title": {}},
    "Authors": {"rich_text": {}},
    "Mem ID": {"rich_text": {}},
    "Project": {"rich_text": {}},
    "Tags": {"multi_select": {"options": []}},
    "Status": {"select": {"options": []}},
    "Created": {"date": {}},
    "Updated": {"date": {}},
    "Writer": {"rich_text": {}},
    "Source": {"rich_text": {}},
    "Revision": {"rich_text": {}},
    "Artifact Files": {"files": {}},
    "Mem Manifest": {"rich_text": {}},
}

DEFAULT_HIDDEN_PROPERTIES = frozenset(
    {"Mem ID", "Mem Manifest", "Revision", "Writer"}
)

DIGEST_START = "<!-- mem:digest:start -->"
DIGEST_END = "<!-- mem:digest:end -->"
FULL_TEXT_START = "<!-- mem:full-text:start -->"
FULL_TEXT_END = "<!-- mem:full-text:end -->"
FIGURES_START = "<!-- mem:figures:start -->"
FIGURES_END = "<!-- mem:figures:end -->"


def revision(content: str | bytes) -> str:
    data = content.encode() if isinstance(content, str) else content
    return hashlib.sha256(data).hexdigest()


def normalize_markdown(content: str) -> str:
    """Undo Notion Markdown transformations that make YAML frontmatter invalid."""
    if not content.startswith("---\n"):
        return content
    end = content.find("\n---", 4)
    if end < 0:
        return content
    frontmatter = content[4:end]
    lines = []
    for line in frontmatter.splitlines():
        line = line.replace("\t", "  ", 1) if line.startswith("\t") else line
        flow_item = re.match(r"^(\s*-\s+)\\\{(.*)\\\}$", line)
        if flow_item:
            line = f"{flow_item.group(1)}{{{flow_item.group(2)}}}"
        # Notion linkifies URL scalars even inside the YAML fence. An unquoted
        # Markdown link starts with ``[`` and is parsed as a malformed YAML flow
        # sequence. JSON string quoting is also valid YAML and preserves the value.
        linked_scalar = re.match(
            r"^(?P<prefix>\s*[^:#][^:]*:\s*)"
            r"(?P<value>.*\[[^\]\n]+\]\([^)]+\).*)\s*$",
            line,
        )
        if linked_scalar:
            # Notion autolinks URL-like YAML scalars. It either repeats the
            # scalar as both label and target, or prepends a web scheme to a
            # hostname-looking logical ref such as ``seed-paper.md``.
            # Non-equivalent links may be intentional metadata and are kept.
            value = linked_scalar.group("value")
            def restore(match: re.Match[str]) -> str:
                label, target = match.group("label"), match.group("target")
                if target == label or target in {f"http://{label}", f"https://{label}"}:
                    return label
                return match.group(0)

            value = re.sub(
                r"\[(?P<label>[^\]\n]+)\]\((?P<target>[^)\n]+)\)",
                restore,
                value,
            )
            line = (
                f"{linked_scalar.group('prefix')}"
                f"{json.dumps(value)}"
            )
        lines.append(line)
    normalized = "\n".join(lines)
    return f"---\n{normalized}{content[end:]}"


def _region(body: str, start: str, end: str) -> str | None:
    begin = body.find(start)
    finish = body.find(end, begin + len(start))
    if begin < 0 or finish < 0:
        return None
    return body[begin + len(start) : finish].strip()


def _toggle(title: str, content: str) -> str:
    children = "\n".join(f"\t{line}" if line else "\t<empty-block/>"
                         for line in content.splitlines())
    return f"<details>\n<summary>{title}</summary>\n{children}\n</details>"


def _toggle_heading(title: str, content: str) -> str:
    children = "\n".join(f"\t{line}" if line else "\t<empty-block/>"
                         for line in content.splitlines())
    return f"## {title} {{toggle=\"true\"}}" + (f"\n{children}" if children else "")


def _unwrap_toggle(content: str, title: str) -> str:
    prefix = f"<details>\n<summary>{title}</summary>\n"
    if not content.startswith(prefix) or not content.endswith("\n</details>"):
        return content
    inner = content[len(prefix) : -len("\n</details>")]
    return "\n".join(
        "" if line == "\t<empty-block/>" else line.removeprefix("\t")
        for line in inner.splitlines()
    ).strip()


def _split_paper_page(body: str) -> tuple[str, str | None, str | None] | None:
    matches = list(re.finditer(
        r'(?m)^## (?P<title>Full text|Figures)(?P<toggle> \{toggle="true"\})?\s*$',
        body,
    ))
    if not matches:
        return None
    digest = body[:matches[0].start()].strip()
    sections: dict[str, str] = {}
    for index, match in enumerate(matches):
        end = matches[index + 1].start() if index + 1 < len(matches) else len(body)
        content = body[match.end():end].strip()
        if match.group("toggle"):
            content = "\n".join(
                "" if line == "\t<empty-block/>" else line.removeprefix("\t")
                for line in content.splitlines()
            ).strip()
        sections[match.group("title")] = content
    return digest, sections.get("Full text"), sections.get("Figures")


def rich_text(value: object) -> dict[str, Any]:
    text = "" if value is None else str(value)
    return {
        "rich_text": [
            {"text": {"content": text[index : index + 2000]}}
            for index in range(0, len(text), 2000)
        ]
    }


def date_value(value: object) -> dict[str, Any]:
    return {"date": {"start": str(value)} if value is not None else None}


def _property_text(prop: Mapping[str, Any]) -> str:
    kind = str(prop.get("type") or next(
        (name for name in ("rich_text", "title", "select", "date") if name in prop), ""
    ))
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


def convert_property(prop: Mapping[str, Any], desired: Mapping[str, Any]) -> dict | None:
    """Convert representable values while repairing a managed property's type."""
    target = next(iter(desired))
    if prop.get("type") == target:
        return {target: prop.get(target)}
    text = _property_text(prop)
    if target == "rich_text":
        return rich_text(text)
    if target == "title" and text:
        return {"title": [{"text": {"content": text[:2000]}}]}
    if target == "select":
        return {"select": {"name": text[:100]} if text else None}
    if target == "date":
        return date_value(text or None)
    if target == "multi_select" and prop.get("type") == "select":
        return {"multi_select": [prop["select"]] if prop.get("select") else []}
    if target == "files" and prop.get("type") == "files":
        return {"files": prop.get("files", [])}
    return None


class NotionStorageBackend:
    def __init__(
        self,
        vault,
        *,
        client: NotionClient | None = None,
        event_source: bool | None = None,
    ):
        section = vault.config.storage.notion
        token = os.environ.get(section.token_env)
        parent = os.environ.get(section.parent_page_id_env)
        if not token or not parent:
            raise MemError("Notion storage requires configured token and parent page environment")
        self.vault, self.parent_page_id = vault, parent
        self.client = client or NotionClient(token)
        self.resource_prefix = os.environ.get("MEM_NOTION_RESOURCE_PREFIX", "mem")
        self.state_path = Path(vault.root) / ".mem" / "notion-provider.json"
        self.state = self._load_state()
        self._scan_content: dict[str, str] = {}
        configured = os.environ.get("MEM_NOTION_EVENT_MODE", "").lower() in {
            "1", "true", "yes",
        }
        if event_source is not None or configured:
            self.configure_event_source(configured if event_source is None else event_source)

    def _load_state(self) -> dict[str, Any]:
        try:
            return json.loads(self.state_path.read_text())
        except FileNotFoundError:
            return {"categories": {}, "databases": {}, "pages": {}}

    def _save_state(self) -> None:
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        self.state_path.write_text(json.dumps(self.state, sort_keys=True))

    def configure_event_source(self, active: bool = True) -> None:
        """Select webhook-backed scans; disabling restores full snapshot scans."""
        events = self.state.setdefault("events", {})
        events["active"] = active
        events.setdefault("dirty_pages", {})
        self._save_state()

    def ingest_events(
        self, events: list[Mapping[str, object]], *, cursor: str
    ) -> None:
        """Durably mark Notion pages dirty from an authenticated event receiver.

        The caller owns webhook authentication and normalization. Only opaque
        page IDs, cursor values, event hashes, and deletion flags are persisted.
        Repeated page events coalesce to the newest state.
        """
        state = self.state.setdefault("events", {})
        state["active"] = True
        state["source_cursor"] = cursor
        dirty = state.setdefault("dirty_pages", {})
        for event in events:
            page_id = event.get("page_id")
            if not isinstance(page_id, str) or not page_id:
                raise ValueError("Notion event requires a non-empty page_id")
            deleted = bool(event.get("deleted", False))
            token = revision(
                json.dumps(
                    {"cursor": cursor, "page_id": page_id, "deleted": deleted},
                    sort_keys=True,
                )
            )
            dirty[page_id] = {"hash": token, "deleted": deleted}
        self._save_state()

    def _ack_event_batch(self, cursor: str | None) -> None:
        events = self.state["events"]
        if cursor is None or cursor != events.get("emitted_cursor"):
            return
        dirty = events.get("dirty_pages", {})
        for page_id, emitted in events.pop("emitted_pages", {}).items():
            if dirty.get(page_id, {}).get("hash") != emitted["hash"]:
                continue
            dirty.pop(page_id, None)
            if emitted["deleted"]:
                ref = self._ref_for_page(page_id)
                if ref is not None:
                    self.state["pages"].pop(ref, None)
        events.pop("emitted_cursor", None)
        self._save_state()

    def _ref_for_page(self, page_id: str) -> str | None:
        return next(
            (
                ref for ref, page in self.state["pages"].items()
                if page.get("page_id") == page_id
            ),
            None,
        )

    def _register_event_page(self, page_id: str) -> str | None:
        page = self.client.request("GET", f"pages/{page_id}").json()
        if page.get("in_trash") or page.get("archived"):
            return None
        props = page.get("properties", {})
        try:
            manifest = json.loads(self._plain_text(props.get("Mem Manifest", {})))
            ref = manifest["_mem_ref"]
        except (KeyError, json.JSONDecodeError):
            return None
        source_id = page.get("parent", {}).get("data_source_id")
        category = next(
            (name for name, value in self.state["categories"].items() if value == source_id),
            None,
        )
        if category is None:
            return None
        self.state["pages"][ref] = {
            "page_id": page_id,
            "revision": self._plain_text(props.get("Revision", {})),
            "category": category,
            "entity_id": manifest.get("id"),
            "properties": props,
        }
        return ref

    def _scan_events(self, cursor: str | None) -> ScanBatch:
        self._ack_event_batch(cursor)
        events = self.state["events"]
        emitted = {}
        items = []
        for page_id, event in sorted(events.get("dirty_pages", {}).items()):
            ref = self._ref_for_page(page_id)
            deleted = bool(event["deleted"])
            if ref is None and not deleted:
                ref = self._register_event_page(page_id)
            emitted[page_id] = {"hash": event["hash"], "deleted": deleted}
            if ref is None:
                continue
            if deleted:
                items.append(
                    StoredContent(ref, self.state["pages"][ref].get("revision", ""), deleted=True)
                )
                continue
            markdown = normalize_markdown(
                self.client.request("GET", f"pages/{page_id}/markdown").json()["markdown"]
            )
            properties = self.state["pages"][ref].get("properties", {})
            canonical = self._canonical_content(markdown, properties, ref=ref)
            self._scan_content[ref] = canonical
            items.append(StoredContent(ref, revision(canonical)))
        digest = revision(
            json.dumps(
                {"source": events.get("source_cursor"), "pages": emitted},
                sort_keys=True,
            )
        )
        next_cursor = f"notion-events:{digest}"
        events["emitted_cursor"] = next_cursor
        events["emitted_pages"] = emitted
        self._save_state()
        return ScanBatch(items=items, cursor=next_cursor, complete_snapshot=False)

    def provision(self, category: str) -> str:
        if category in self.state["categories"]:
            database_id = self.state.get("databases", {}).get(category)
            if (
                database_id is not None
                and category not in self.state.get("configured_views", {})
            ):
                self._configure_default_view(category, database_id)
            return self.state["categories"][category]
        payload = {
            "parent": {"type": "page_id", "page_id": self.parent_page_id},
            "title": [{"text": {"content": f"{self.resource_prefix} · {category}"}}],
            "is_inline": True,
            "initial_data_source": {"properties": STANDARD_PROPERTIES},
        }
        data = self.client.request("POST", "databases", json=payload).json()
        source_id = data["data_sources"][0]["id"]
        self.state["categories"][category] = source_id
        self.state.setdefault("databases", {})[category] = data["id"]
        self._save_state()
        self._configure_default_view(category, data["id"])
        return source_id

    def _configure_default_view(self, category: str, database_id: str) -> str:
        """Hide synchronization-only properties in the database's initial view."""
        response = self.client.request(
            "GET", "views", params={"database_id": database_id, "page_size": 100}
        ).json()
        views = response.get("results", [])
        if not views:
            raise MemError(f"Notion database {database_id} has no configurable view")
        view_id = views[0]["id"]
        properties = [
            {
                "property_id": name,
                "visible": name not in DEFAULT_HIDDEN_PROPERTIES,
            }
            for name in STANDARD_PROPERTIES
        ]
        self.client.request(
            "PATCH",
            f"views/{view_id}",
            json={
                "configuration": {
                    "type": "table",
                    "properties": properties,
                }
            },
        )
        self.state.setdefault("configured_views", {})[category] = view_id
        self._save_state()
        return view_id

    def schema(self) -> Mapping[str, object]:
        actual = {}
        for category, source_id in self.state["categories"].items():
            actual[category] = self.client.request("GET", f"data_sources/{source_id}").json()
        return {"categories": actual}

    def schema_diff(self, portable_schema: Mapping[str, object] | None = None) -> dict[str, Any]:
        del portable_schema
        missing = {}
        for category, source in self.schema()["categories"].items():
            names = set(source.get("properties", {}))
            absent = sorted(set(STANDARD_PROPERTIES) - names)
            if absent:
                missing[category] = absent
        return {"missing_properties": missing}

    def apply_schema(self) -> dict[str, list[str]]:
        """Create missing managed properties; never remove or rename user properties."""
        applied = {}
        for category, source_id in self.state["categories"].items():
            source = self.client.request("GET", f"data_sources/{source_id}").json()
            missing = set(STANDARD_PROPERTIES) - set(source.get("properties", {}))
            relation_props = {
                f"{kind} · {target}": {
                    "relation": {
                        "data_source_id": self.state["categories"][target],
                        "single_property": {},
                    }
                }
                for kind, origin, target in self.state.get("relations", [])
                if origin == category
            }
            desired = {**{name: STANDARD_PROPERTIES[name] for name in missing}, **relation_props}
            if desired:
                self.client.request(
                    "PATCH", f"data_sources/{source_id}", json={"properties": desired}
                )
                applied[category] = sorted(desired)
        return applied

    def schema_apply(self, portable_schema: Mapping[str, object]) -> dict[str, list[str]]:
        categories = portable_schema.get("categories", {})
        names = categories if isinstance(categories, list) else categories.keys()
        for category in names:
            self.provision(str(category))
        for relation in portable_schema.get("relations", []):
            if isinstance(relation, Mapping):
                self.declare_relation(
                    str(relation["type"]),
                    str(relation.get("source", relation.get("from"))),
                    str(relation.get("target", relation.get("to"))),
                )
        return self.apply_schema()

    def schema_import(
        self, portable_schema: Mapping[str, object]
    ) -> dict[str, object]:
        """Adopt only structures representable by mem's portable schema."""
        result = dict(portable_schema)
        categories = dict(result.get("categories", {}))
        for category in self.state["categories"]:
            categories.setdefault(category, {})
        result["categories"] = categories
        result["relations"] = [
            {"type": kind, "source": origin, "target": target}
            for kind, origin, target in self.state.get("relations", [])
        ]
        return result

    def schema_repair(
        self, portable_schema: Mapping[str, object], confirmed: bool = False
    ) -> dict[str, list[str]]:
        if not confirmed:
            raise MemError("schema repair requires explicit confirmation")
        repaired = {}
        for category, source in self.schema()["categories"].items():
            wrong = {
                name: prop
                for name, prop in source.get("properties", {}).items()
                if name in STANDARD_PROPERTIES
                and prop.get("type") not in STANDARD_PROPERTIES[name]
            }
            if not wrong:
                continue
            source_id = self.state["categories"][category]
            pages = list(self.client.paginate("POST", f"data_sources/{source_id}/query"))
            migrated = {
                page["id"]: {
                    name: converted
                    for name, prop in wrong.items()
                    if (
                        converted := convert_property(
                            page.get("properties", {}).get(name, {}), STANDARD_PROPERTIES[name]
                        )
                    )
                    is not None
                }
                for page in pages
            }
            properties = {}
            for name, prop in wrong.items():
                properties[prop["id"]] = {"name": f"Legacy {name}"}
                properties[name] = STANDARD_PROPERTIES[name]
            self.client.request(
                "PATCH", f"data_sources/{source_id}", json={"properties": properties}
            )
            for page_id, values in migrated.items():
                if values:
                    self.client.request(
                        "PATCH", f"pages/{page_id}", json={"properties": values}
                    )
            repaired[category] = sorted(wrong)
        self.schema_apply(portable_schema)
        return repaired

    def declare_relation(self, kind: str, origin: str, target: str) -> None:
        self.provision(origin)
        self.provision(target)
        shape = [kind, origin, target]
        relations = self.state.setdefault("relations", [])
        if shape not in relations:
            relations.append(shape)
            self._save_state()
        self.apply_schema()

    def _properties(
        self, content: str, rev: str, *, ref: str | None = None
    ) -> tuple[str, dict[str, Any]]:
        document = parse_document(content)
        fields = document.frontmatter
        category = str(fields["category"])
        manifest = {k: v for k, v in fields.items() if k not in {"title", "project", "tags"}}
        if ref is not None:
            manifest["_mem_ref"] = ref
        props = {
            "Title": {"title": [{"text": {"content": str(fields["title"])[:2000]}}]},
            "Authors": rich_text("\n".join(str(author) for author in fields.get("authors", []))),
            "Mem ID": rich_text(fields["id"]),
            "Project": rich_text(fields.get("project")),
            "Tags": {"multi_select": [{"name": str(tag)[:100]} for tag in fields.get("tags", [])]},
            "Status": {
                "select": {"name": str(fields["status"])} if fields.get("status") else None
            },
            "Created": date_value(fields.get("created")),
            "Updated": date_value(fields.get("updated")),
            "Writer": rich_text((fields.get("provenance") or {}).get("writer")),
            "Source": rich_text((fields.get("provenance") or {}).get("source")),
            "Revision": rich_text(rev),
            "Mem Manifest": rich_text(
                json.dumps(manifest, default=str, separators=(",", ":"), ensure_ascii=False)
            ),
        }
        for relation in fields.get("relations", []):
            target_id = str(relation["target"])
            target = next(
                (
                    page
                    for page in self.state["pages"].values()
                    if page.get("entity_id") == target_id
                ),
                None,
            )
            if target is None:
                raise NotFoundError(target_id)
            kind = str(relation["type"])
            shape = [kind, category, target["category"]]
            if shape not in self.state.get("relations", []):
                raise MemError(
                    f"undeclared relation {kind}: {category} -> {target['category']}"
                )
            prop = f"{kind} · {target['category']}"
            props.setdefault(prop, {"relation": []})["relation"].append(
                {"id": target["page_id"]}
            )
        return category, props

    def _full_text_mode(self) -> str:
        paper = self.vault.config.plugin.get("paper", {})
        page = paper.get("page", {}) if isinstance(paper, dict) else {}
        mode = page.get("full_text", "collapsed") if isinstance(page, dict) else "collapsed"
        if mode not in {"collapsed", "expanded", "omit"}:
            raise MemError("paper page full_text must be collapsed, expanded, or omit")
        return mode

    def _page_markdown(self, content: str, *, ref: str | None = None) -> str:
        document = parse_document(content)
        if document.frontmatter.get("category") != "paper":
            body = document.body
            if ref is not None and self.state.get("pages", {}).get(ref, {}).get("inline_images"):
                body = re.sub(
                    r"(?m)^!\[[^\]]*\]\(notion-upload://[^)]+\)\s*$", "", body
                )
            return body
        body = document.body
        digest = _region(body, DIGEST_START, DIGEST_END)
        full_text = _region(body, FULL_TEXT_START, FULL_TEXT_END)
        figures = _region(body, FIGURES_START, FIGURES_END)
        if digest is None and full_text is None and figures is None:
            return body
        sections = []
        if digest:
            sections.append(digest)
        mode = self._full_text_mode()
        if full_text is not None and mode != "omit":
            rendered = (
                _toggle_heading("Full text", full_text)
                if mode == "collapsed"
                else f"## Full text\n\n{full_text}"
            )
            sections.append(rendered)
        native_figures = (
            self.state.get("pages", {}).get(ref, {}).get("inline_images", [])
            if ref is not None else []
        )
        if figures or native_figures:
            sections.append(_toggle_heading("Figures", "" if native_figures else figures or ""))
        return "\n\n".join(sections) + ("\n" if sections else "")

    @staticmethod
    def _image_payload(image: Mapping[str, str]) -> dict[str, Any]:
        return {
            "caption": [{
                "type": "text",
                "text": {"content": image["caption"][:2000]},
            }] if image.get("caption") else [],
            "type": "file_upload",
            "file_upload": {"id": image["upload_id"]},
        }

    @staticmethod
    def _upload_ids(markdown: str) -> list[str]:
        pattern = re.compile(
            r"!\[[^\]]*\]\(notion-upload://(?P<markdown>[^)\s]+)\)"
            r"|<img\b[^>]*?\bsrc=[\"']notion-upload://(?P<html>[^\"']+)[\"'][^>]*>",
            re.IGNORECASE,
        )
        return [
            match.group("markdown") or match.group("html")
            for match in pattern.finditer(markdown)
        ]

    def _empty_image_slots(
        self,
        parent_id: str,
        blocks: list[Mapping[str, Any]],
    ) -> list[tuple[str, Mapping[str, Any]]]:
        found = []
        for block in blocks:
            image = block.get("image", {}) if block.get("type") == "image" else {}
            subtype = image.get("type")
            if subtype == "external" and not (image.get("external") or {}).get("url"):
                found.append((parent_id, block))
            if block.get("has_children"):
                children = list(
                    self.client.paginate("GET", f"blocks/{block['id']}/children")
                )
                found.extend(self._empty_image_slots(str(block["id"]), children))
        return found

    def _restore_upload_refs(self, markdown: str, ref: str) -> str:
        """Replace expiring Notion file URLs with stable backend upload references."""
        images = self.state.get("pages", {}).get(ref, {}).get("inline_images", [])
        uploads = {
            image.get("caption") or image["name"]: image["upload_id"]
            for image in images
        }

        def restore(match: re.Match[str]) -> str:
            upload_id = uploads.get(match.group("alt"))
            if upload_id is None:
                return match.group(0)
            return f"![{match.group('alt')}](notion-upload://{upload_id})"

        return re.sub(
            r"!\[(?P<alt>[^\]]*)\]\((?P<url>[^)\s]+)\)",
            restore,
            markdown,
        )

    def _append_inline_images(self, ref: str, rendered_markdown: str) -> None:
        page = self.state["pages"][ref]
        images = page.get("inline_images", [])
        if not images:
            return
        blocks = list(self.client.paginate("GET", f"blocks/{page['page_id']}/children"))
        full_text_index = next(
            (
                index for index, block in enumerate(blocks)
                if block.get("type") == "heading_2"
                and "".join(
                    item.get("plain_text", "")
                    for item in block.get("heading_2", {}).get("rich_text", [])
                ) == "Full text"
            ),
            None,
        )
        figures = next(
            (
                block for block in blocks
                if block.get("type") == "heading_2"
                and "".join(
                    item.get("plain_text", "")
                    for item in block.get("heading_2", {}).get("rich_text", [])
                ) == "Figures"
            ),
            None,
        )
        upload_ids = self._upload_ids(rendered_markdown)
        if upload_ids and full_text_index is not None:
            full_text = blocks[full_text_index]
            if full_text.get("has_children"):
                inline_parent_id = str(full_text["id"])
                inline_scope = list(
                    self.client.paginate(
                        "GET", f"blocks/{full_text['id']}/children"
                    )
                )
            else:
                inline_parent_id = str(page["page_id"])
                figures_index = blocks.index(figures) if figures is not None else len(blocks)
                inline_scope = blocks[full_text_index + 1 : figures_index]
            empty_slots = self._empty_image_slots(inline_parent_id, inline_scope)
            if len(empty_slots) != len(upload_ids):
                raise MemError(
                    "Notion rendered an unexpected number of inline figure blocks "
                    f"({len(empty_slots)} for {len(upload_ids)} uploads)"
                )
            images_by_upload = {image["upload_id"]: image for image in images}
            for (parent_id, block), upload_id in zip(
                empty_slots, upload_ids, strict=True
            ):
                try:
                    image = images_by_upload[upload_id]
                except KeyError as exc:
                    raise MemError(
                        f"Notion inline figure references unknown upload {upload_id}"
                    ) from exc
                self.client.request(
                    "PATCH",
                    f"blocks/{parent_id}/children",
                    json={
                        "children": [{
                            "type": "image",
                            "image": self._image_payload(image),
                        }],
                        "position": {
                            "type": "after_block",
                            "after_block": {"id": block["id"]},
                        },
                    },
                )
                self.client.request("DELETE", f"blocks/{block['id']}")
        target_id = figures["id"] if figures is not None else page["page_id"]
        children = [
            {
                "type": "image",
                "image": self._image_payload(image),
            }
            for image in images
        ]
        for index in range(0, len(children), 100):
            self.client.request(
                "PATCH", f"blocks/{target_id}/children",
                json={"children": children[index:index + 100]},
            )

    def _canonical_content(
        self,
        markdown: str,
        properties: Mapping[str, Any],
        *,
        ref: str | None = None,
    ) -> str:
        if ref is not None:
            markdown = self._restore_upload_refs(markdown, ref)
        manifest_text = self._plain_text(dict(properties.get("Mem Manifest", {})))
        legacy = parse_document(markdown) if markdown.startswith(("---\n", "---\r\n")) else None
        if not manifest_text:
            if legacy is not None:
                return markdown
            raise MemError("Notion page is missing its Mem Manifest")
        try:
            fields = json.loads(manifest_text)
        except json.JSONDecodeError as exc:
            raise MemError("Notion page has an invalid Mem Manifest") from exc
        if legacy is not None:
            fields = {**dict(legacy.frontmatter), **fields}
        fields.pop("_mem_ref", None)
        fields["id"] = self._plain_text(dict(properties.get("Mem ID", {}))) or fields.get("id")
        fields["title"] = self._plain_text(dict(properties.get("Title", {}))) or fields.get("title")
        project = self._plain_text(dict(properties.get("Project", {})))
        if project:
            fields["project"] = project
        else:
            fields.pop("project", None)
        tags_prop = properties.get("Tags", {})
        tags = [
            item.get("name", "") for item in tags_prop.get("multi_select", [])
            if item.get("name")
        ]
        if tags:
            fields["tags"] = tags
        else:
            fields.pop("tags", None)
        authors = self._plain_text(dict(properties.get("Authors", {})))
        if authors:
            fields["authors"] = [item.strip() for item in authors.splitlines() if item.strip()]
        else:
            fields.pop("authors", None)
        for field, prop_name in (("status", "Status"), ("created", "Created"),
                                 ("updated", "Updated")):
            value = _property_text(properties.get(prop_name, {}))
            if value:
                fields[field] = value
        writer = self._plain_text(dict(properties.get("Writer", {})))
        source = self._plain_text(dict(properties.get("Source", {})))
        if writer or source:
            fields["provenance"] = {
                key: value for key, value in (("writer", writer), ("source", source)) if value
            }

        body = legacy.body if legacy is not None else markdown
        full_text = _region(body, FULL_TEXT_START, FULL_TEXT_END)
        figures = _region(body, FIGURES_START, FIGURES_END)
        digest = _region(body, DIGEST_START, DIGEST_END)
        if any(value is not None for value in (digest, full_text, figures)):
            if full_text is not None:
                full_text = _unwrap_toggle(full_text, "Full text")
                full_text = full_text.removeprefix("## Full text").strip()
            if figures is not None:
                figures = _unwrap_toggle(figures, "Figures")
        elif (presentation := _split_paper_page(body)) is not None:
            digest, full_text, figures = presentation
        if any(value is not None for value in (digest, full_text, figures)):
            body = "\n\n".join(
                (
                    f"{DIGEST_START}\n{digest or ''}\n{DIGEST_END}",
                    f"{FULL_TEXT_START}\n{full_text or ''}\n{FULL_TEXT_END}",
                    f"{FIGURES_START}\n{figures or ''}\n{FIGURES_END}",
                )
            ) + "\n"
        return render_document(new_document(fields, body))

    @staticmethod
    def _plain_text(prop: dict[str, Any]) -> str:
        kind = prop.get("type") or ("title" if "title" in prop else "rich_text")
        items = prop.get(kind, [])
        return "".join(
            item.get("plain_text") or item.get("text", {}).get("content", "")
            for item in items
        )

    def _page_id(self, ref: str) -> str:
        try:
            return self.state["pages"][ref]["page_id"]
        except KeyError as exc:
            raise NotFoundError(ref) from exc

    def scan(self, cursor: str | None = None) -> ScanBatch:
        """Return a complete hash snapshot.

        Notion currently provides no cursor that reliably includes direct
        enhanced-Markdown edits: page timestamps can remain unchanged. We
        therefore ignore the prior cursor, hash remote Markdown, and return a
        complete snapshot. Content is retained only in this process until
        ``read`` consumes it.
        """
        if self.state.get("events", {}).get("active"):
            return self._scan_events(cursor)
        del cursor
        seen = set()
        items = []
        for category, source_id in self.state["categories"].items():
            for page in self.client.paginate("POST", f"data_sources/{source_id}/query"):
                props = page.get("properties", {})
                manifest_text = self._plain_text(props.get("Mem Manifest", {}))
                try:
                    manifest = json.loads(manifest_text)
                    ref = manifest["_mem_ref"]
                except (KeyError, json.JSONDecodeError):
                    continue
                rev = self._plain_text(props.get("Revision", {}))
                known = self.state["pages"].get(ref, {})
                edited = page.get("last_edited_time", "")
                known.update(
                    page_id=page["id"],
                    revision=known.get("revision", rev),
                    category=category,
                    entity_id=manifest.get("id"),
                    pending_last_edited_time=edited,
                    properties=props,
                )
                self.state["pages"][ref] = known
                seen.add(ref)
                # Neither query nor retrieve-page last_edited_time reliably changes
                # after enhanced-Markdown edits. Hash remote Markdown for correctness;
                # cache it only in memory so sync does not fetch a changed page twice.
                markdown = normalize_markdown(
                    self.client.request(
                        "GET", f"pages/{page['id']}/markdown"
                    ).json()["markdown"]
                )
                canonical = self._canonical_content(markdown, props, ref=ref)
                self._scan_content[ref] = canonical
                scan_revision = revision(canonical)
                items.append(StoredContent(ref, scan_revision))
        for ref in set(self.state["pages"]) - seen:
            del self.state["pages"][ref]
        self._save_state()
        fingerprint = revision(
            "\n".join(f"{item.ref}\0{item.revision}" for item in items)
        )
        return ScanBatch(items=items, cursor=f"snapshot:{fingerprint}", complete_snapshot=True)

    def read(self, ref: str) -> StoredContent:
        page_id = self._page_id(ref)
        content = self._scan_content.pop(ref, None)
        if content is None:
            data = self.client.request("GET", f"pages/{page_id}/markdown").json()
            markdown = normalize_markdown(data["markdown"])
            content = self._canonical_content(
                markdown,
                self.state["pages"][ref].get("properties", {}),
                ref=ref,
            )
        current = revision(content)
        self.state["pages"][ref]["revision"] = current
        pending = self.state["pages"][ref].pop("pending_last_edited_time", None)
        if pending is not None:
            self.state["pages"][ref]["last_edited_time"] = pending
        self._save_state()
        return StoredContent(ref, current, content)

    def create(self, ref: str, content: str) -> StoredContent:
        if ref in self.state["pages"]:
            raise MemError(f"content already exists: {ref}")
        rev = revision(content)
        document = parse_document(content)
        category, properties = self._properties(content, rev, ref=ref)
        source_id = self.provision(category)
        payload = {
            "parent": {"type": "data_source_id", "data_source_id": source_id},
            "properties": properties,
            "markdown": self._page_markdown(content, ref=ref),
        }
        page = self.client.request("POST", "pages", json=payload).json()
        self.state["pages"][ref] = {
            "page_id": page["id"],
            "revision": rev,
            "category": category,
            "entity_id": str(document.frontmatter["id"]),
            "last_edited_time": page.get("last_edited_time", ""),
            "properties": properties,
        }
        self._save_state()
        canonical = self.read(ref)
        if canonical.revision != rev:
            _, canonical_props = self._properties(
                canonical.content or "", canonical.revision, ref=ref
            )
            self.client.request(
                "PATCH", f"pages/{page['id']}", json={"properties": canonical_props}
            )
        return canonical

    def _check(self, ref: str, expected: str) -> StoredContent:
        current = self.read(ref)
        if current.revision != expected:
            raise RevisionMismatchError(expected, current.revision)
        return current

    def replace(self, ref: str, content: str, if_revision: str) -> StoredContent:
        self._check(ref, if_revision)
        page_id = self._page_id(ref)
        page_markdown = self._page_markdown(content, ref=ref)
        result = self.client.request(
            "PATCH",
            f"pages/{page_id}/markdown",
            json={"type": "replace_content", "replace_content": {"new_str": page_markdown}},
        ).json()
        actual = normalize_markdown(result.get("markdown", page_markdown))
        # Notion canonicalizes Markdown. Verify replacement before appending
        # native uploaded image children, whose Markdown appears only afterward.
        immediate = normalize_markdown(
            self.client.request("GET", f"pages/{page_id}/markdown").json()["markdown"]
        )
        if revision(immediate) != revision(actual):
            raise StorageConflictError(revision(actual), revision(immediate))
        self._append_inline_images(ref, page_markdown)
        actual = normalize_markdown(
            self.client.request("GET", f"pages/{page_id}/markdown").json()["markdown"]
        )
        _, provisional = self._properties(content, revision(content), ref=ref)
        canonical = self._canonical_content(actual, provisional, ref=ref)
        rev = revision(canonical)
        _, properties = self._properties(canonical, rev, ref=ref)
        self.client.request("PATCH", f"pages/{page_id}", json={"properties": properties})
        self.state["pages"][ref]["revision"] = rev
        self.state["pages"][ref]["properties"] = properties
        self._save_state()
        return StoredContent(ref, rev, canonical)

    def update(
        self, ref: str, fields: Mapping[str, object], if_revision: str
    ) -> StoredContent:
        current = self._check(ref, if_revision)
        document = parse_document(current.content or "")
        document.frontmatter.update(fields)
        return self.replace(ref, render_document(document), current.revision)

    def delete(self, ref: str, if_revision: str) -> None:
        self._check(ref, if_revision)
        self.client.request("PATCH", f"pages/{self._page_id(ref)}", json={"in_trash": True})
        del self.state["pages"][ref]
        self._save_state()

    def put_inline_asset(
        self, ref: str, name: str, content: bytes, media_type: str
    ) -> InlineAsset:
        from .artifacts import notion_filename, upload_file

        self._page_id(ref)
        upload_id = upload_file(self.client, notion_filename(name), content, media_type)
        images = self.state["pages"][ref].setdefault("inline_images", [])
        images[:] = [image for image in images if image["name"] != name]
        images.append({"name": name, "caption": name, "upload_id": upload_id})
        self._save_state()
        return InlineAsset(f"notion-upload://{upload_id}", revision(content))
