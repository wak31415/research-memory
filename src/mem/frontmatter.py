"""Parse and render markdown documents with YAML frontmatter.

Round-trip guarantee: frontmatter whose values were not modified is emitted
byte-for-byte (raw passthrough) even when the body changes, so unknown fields
and comments survive. Change detection compares a canonical-dump baseline taken
at parse -- not copy.deepcopy, which ruamel's TimeStamp.__deepcopy__ corrupts
by dropping tzinfo (rationale in the commit body / review record).
"""

import io
from dataclasses import dataclass, field

from ruamel.yaml import YAML, YAMLError
from ruamel.yaml.comments import CommentedMap

from mem.errors import FrontmatterError

_OPEN_FENCES = ("---\n", "---\r\n")


def _yaml() -> YAML:
    """A fresh YAML per call -- never share one (issue #112).

    ruamel's YAML object is stateful and not reentrant: ``dump_all`` sets
    ``_output``/``_context_manager`` before serializing and clears them only on the
    success path. A module-level instance therefore (a) interleaves its emitter when
    the API thread and the job worker dump at once, and (b) stays poisoned after any
    failed dump -- every later dump then writes into the previous call's stream and
    returns "", silently emptying frontmatter. Construction costs ~13us against a
    ~456us dump and a ~461us vault write, so a fresh object is the cheap, stateless fix.
    """
    yaml = YAML()
    yaml.preserve_quotes = True
    yaml.width = 4096
    yaml.default_flow_style = False
    return yaml


def _dump(mapping: CommentedMap) -> str:
    stream = io.StringIO()
    _yaml().dump(mapping, stream)
    return stream.getvalue()


@dataclass
class Document:
    """A markdown document: a ruamel frontmatter mapping plus a raw body."""

    frontmatter: CommentedMap
    body: str
    _raw: str | None = field(default=None, repr=False, compare=False)
    _baseline: str | None = field(default=None, repr=False, compare=False)


def parse_document(text: str) -> Document:
    """Split ``text`` into frontmatter and body; raise FrontmatterError if malformed."""
    for fence in _OPEN_FENCES:
        if text.startswith(fence):
            start = len(fence)
            break
    else:
        raise FrontmatterError("document does not start with a '---' frontmatter fence")

    i = start
    raw_end = body = None
    while (nl := text.find("\n", i)) != -1:
        line = text[i:nl]
        if (line[:-1] if line.endswith("\r") else line) == "---":
            raw_end = i
            body = text[nl + 1 :]
            break
        i = nl + 1
    if raw_end is None:
        tail = text[i:]  # a closing fence as the final line has no trailing '\n'
        if (tail[:-1] if tail.endswith("\r") else tail) == "---":
            raw_end, body = i, ""
        else:
            raise FrontmatterError("unterminated frontmatter: no closing '---' fence")

    raw = text[start:raw_end]
    try:
        data = _yaml().load(raw)
    except YAMLError as exc:
        raise FrontmatterError(f"invalid YAML frontmatter: {exc}") from exc
    if not isinstance(data, CommentedMap):
        raise FrontmatterError("frontmatter must be a YAML mapping")

    return Document(frontmatter=data, body=body, _raw=raw, _baseline=_dump(data))


def render_document(doc: Document) -> str:
    """Serialize ``doc``; raw-passthrough the frontmatter when unchanged since parse."""
    dumped = _dump(doc.frontmatter)
    yaml_text = doc._raw if doc._raw is not None and dumped == doc._baseline else dumped
    return f"---\n{yaml_text}---\n{doc.body}"


def new_document(fields: dict, body: str) -> Document:
    """Build a new document from ``fields`` (insertion-ordered) and ``body``."""
    fm = CommentedMap()
    for key, value in fields.items():
        fm[key] = value
    return Document(frontmatter=fm, body=body)
