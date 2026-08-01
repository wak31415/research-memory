from pathlib import Path

import httpx
import pytest
from mem.errors import MemError

from mem_paper.models import PaperIngestInput
from mem_paper.sources import resolve_source


def test_local_pdf(tmp_path: Path):
    path = tmp_path / "paper.pdf"
    path.write_bytes(b"%PDF-1.4\nfixture")
    result = resolve_source(PaperIngestInput(source=str(path), title="Local"))
    assert result.pdf.startswith(b"%PDF")
    assert result.title == "Local"


def test_arxiv_resolves_metadata_and_pdf():
    def handler(request):
        if request.url.host == "export.arxiv.org":
            return httpx.Response(200, content=b"""<feed xmlns="http://www.w3.org/2005/Atom"
              xmlns:a="http://arxiv.org/schemas/atom"><entry><title> A  Paper </title>
              <author><name>Ada Lovelace</name></author>
              <a:doi>10.1/example</a:doi></entry></feed>""")
        return httpx.Response(200, content=b"%PDF-1.7\narxiv")

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        result = resolve_source(PaperIngestInput(source="arXiv:2401.12345"), client)
    assert result.title == "A Paper"
    assert result.arxiv_id == "2401.12345"
    assert result.doi == "10.1/example"
    assert result.authors == ["Ada Lovelace"]


def test_doi_uses_crossref_pdf_link():
    def handler(request):
        if request.url.host == "api.crossref.org":
            return httpx.Response(200, json={"message": {
                "title": ["DOI Paper"],
                "author": [{"given": "Grace", "family": "Hopper"}],
                "link": [{"URL": "https://cdn.example/p.pdf",
                          "content-type": "application/pdf"}],
            }})
        assert str(request.url) == "https://cdn.example/p.pdf"
        return httpx.Response(200, content=b"%PDF-1.5\ncrossref")

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        result = resolve_source(PaperIngestInput(source="doi:10.2/test"), client)
    assert result.title == "DOI Paper"
    assert result.doi == "10.2/test"
    assert result.authors == ["Grace Hopper"]


def test_manual_authors_override_resolved_metadata():
    def handler(request):
        if request.url.host == "export.arxiv.org":
            return httpx.Response(200, content=b"""<feed xmlns="http://www.w3.org/2005/Atom">
              <entry><title>Paper</title><author><name>Remote Author</name></author></entry>
              </feed>""")
        return httpx.Response(200, content=b"%PDF-1.7\narxiv")

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        result = resolve_source(
            PaperIngestInput(source="2401.12345", authors=["Manual Author"]), client
        )
    assert result.authors == ["Manual Author"]


def test_rejects_non_pdf_https():
    transport = httpx.MockTransport(lambda request: httpx.Response(200, text="html"))
    with (
        httpx.Client(transport=transport) as client,
        pytest.raises(MemError, match="did not return a PDF"),
    ):
        resolve_source(PaperIngestInput(source="https://example/paper"), client)
