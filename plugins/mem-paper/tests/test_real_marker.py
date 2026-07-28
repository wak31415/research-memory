"""A real process-boundary smoke test; opt in because Marker downloads large models."""
import os

import pytest

from mem_paper.worker import convert_pdf


def _minimal_pdf() -> bytes:
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        (
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 300 144] "
            b"/Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>"
        ),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        b"<< /Length 44 >>\nstream\nBT /F1 18 Tf 40 80 Td (Hello Marker) Tj ET\nendstream",
    ]
    data = bytearray(b"%PDF-1.4\n")
    offsets = [0]
    for number, obj in enumerate(objects, 1):
        offsets.append(len(data))
        data.extend(f"{number} 0 obj\n".encode() + obj + b"\nendobj\n")
    xref = len(data)
    data.extend(f"xref\n0 {len(objects) + 1}\n".encode())
    data.extend(b"0000000000 65535 f \n")
    for offset in offsets[1:]:
        data.extend(f"{offset:010d} 00000 n \n".encode())
    data.extend(
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\n"
        f"startxref\n{xref}\n%%EOF\n".encode()
    )
    return bytes(data)


@pytest.mark.marker
@pytest.mark.skipif(os.getenv("MEM_PAPER_REAL_MARKER") != "1",
                    reason="set MEM_PAPER_REAL_MARKER=1 after installing marker extra")
def test_real_marker_small_pdf():
    result = convert_pdf(_minimal_pdf(), timeout=1800)
    assert "Hello" in result.markdown
    assert result.blocks
