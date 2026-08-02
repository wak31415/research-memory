"""Resolve local, HTTPS, arXiv, and DOI sources without writing temporary files."""
import re
from pathlib import Path
from urllib.parse import urlparse
from xml.etree import ElementTree

import httpx
from mem.errors import MemError

from mem_paper.models import PaperIngestInput, ResolvedPaper

ARXIV_RE = re.compile(
    r"(?:(?:arxiv:)|(?:arxiv\.org/(?:abs|pdf)/))?"
    r"(?P<id>(?:\d{4}\.\d{4,5}|[a-z-]+(?:\.[A-Z]{2})?/\d{7})(?:v\d+)?)$",
    re.IGNORECASE,
)


def _pdf(response: httpx.Response, source: str) -> bytes:
    response.raise_for_status()
    data = response.content
    if not data.startswith(b"%PDF-"):
        raise MemError(f"source did not return a PDF: {source}")
    return data


def _arxiv_id(source: str) -> str | None:
    candidate = source.strip().removesuffix(".pdf")
    match = ARXIV_RE.search(candidate)
    return match.group("id") if match else None


def _arxiv_metadata(
    arxiv_id: str, client: httpx.Client
) -> tuple[str | None, str | None, list[str]]:
    response = client.get("https://export.arxiv.org/api/query", params={"id_list": arxiv_id})
    response.raise_for_status()
    root = ElementTree.fromstring(response.content)
    ns = {"atom": "http://www.w3.org/2005/Atom"}
    entry = root.find("atom:entry", ns)
    if entry is None:
        return None, None, []
    title = entry.findtext("atom:title", namespaces=ns)
    doi = entry.findtext("{http://arxiv.org/schemas/atom}doi")
    authors = [
        " ".join(name.split())
        for author in entry.findall("atom:author", ns)
        if (name := author.findtext("atom:name", namespaces=ns))
    ]
    return (" ".join(title.split()) if title else None), doi, authors


def _doi_metadata(doi: str, client: httpx.Client) -> tuple[str | None, str, list[str]]:
    response = client.get(f"https://api.crossref.org/works/{doi}")
    response.raise_for_status()
    message = response.json()["message"]
    title = next(iter(message.get("title", [])), None)
    links = message.get("link", [])
    pdf_url = next(
        (link["URL"] for link in links if link.get("content-type") == "application/pdf"),
        f"https://doi.org/{doi}",
    )
    authors = [
        " ".join(part for part in (author.get("given"), author.get("family")) if part)
        for author in message.get("author", [])
    ]
    return title, pdf_url, [author for author in authors if author]


def resolve_source(inp: PaperIngestInput, client: httpx.Client | None = None) -> ResolvedPaper:
    own_client = client is None
    client = client or httpx.Client(follow_redirects=True, timeout=60)
    try:
        path = Path(inp.source).expanduser()
        if path.is_file():
            data = path.read_bytes()
            if not data.startswith(b"%PDF-"):
                raise MemError(f"source is not a PDF: {path}")
            return ResolvedPaper(
                pdf=data, title=inp.title, doi=inp.doi, arxiv_id=inp.arxiv_id,
                authors=inp.authors if inp.authors is not None else [],
            )

        arxiv_id = inp.arxiv_id or _arxiv_id(inp.source)
        if arxiv_id:
            title, doi, authors = _arxiv_metadata(arxiv_id, client)
            url = f"https://arxiv.org/pdf/{arxiv_id}"
            return ResolvedPaper(
                pdf=_pdf(client.get(url), url), title=inp.title or title,
                doi=inp.doi or doi, arxiv_id=arxiv_id, source_url=url,
                authors=inp.authors if inp.authors is not None else authors,
            )

        if inp.doi or inp.source.lower().startswith(("doi:", "https://doi.org/")):
            doi = inp.doi or inp.source.split("doi.org/", 1)[-1].removeprefix("doi:")
            title, url, authors = _doi_metadata(doi, client)
            return ResolvedPaper(
                pdf=_pdf(client.get(url, headers={"Accept": "application/pdf"}), url),
                title=inp.title or title, doi=doi, source_url=url,
                authors=inp.authors if inp.authors is not None else authors,
            )

        parsed = urlparse(inp.source)
        if parsed.scheme == "https":
            return ResolvedPaper(
                pdf=_pdf(client.get(inp.source), inp.source), title=inp.title,
                doi=inp.doi, arxiv_id=inp.arxiv_id, source_url=inp.source,
                authors=inp.authors if inp.authors is not None else [],
            )
        raise MemError("source must be a local PDF, HTTPS URL, arXiv id/URL, or DOI")
    finally:
        if own_client:
            client.close()
