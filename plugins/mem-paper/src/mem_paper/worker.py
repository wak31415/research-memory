"""Parent-side Marker subprocess boundary."""
import json
import re
import subprocess
import sys
import tempfile
from pathlib import Path

from mem.errors import MemError

from mem_paper.models import ConversionResult

# A traceback's final block starts with a line shaped like "<ExceptionType>: message"
# (dotted module path allowed). Exception messages can themselves span several
# lines, so once found we keep everything through the end of stderr, bounded.
_EXCEPTION_LINE = re.compile(r"^[\w.]*(?:Error|Exception|Warning):\s")
_MAX_DETAIL_LINES = 20


def _error_detail(stderr: str) -> str:
    lines = stderr.strip().splitlines()
    if not lines:
        return "unknown error"
    for index in range(len(lines) - 1, -1, -1):
        if _EXCEPTION_LINE.match(lines[index]):
            return "\n".join(lines[index:][:_MAX_DETAIL_LINES])
    return lines[-1]


def convert_pdf(pdf: bytes, *, mode: str | None = None, ocr: bool | None = None,
                timeout: int = 1800) -> ConversionResult:
    """Convert PDF bytes without importing Marker into the mem server process.

    `mode=None` leaves the choice to Marker, which defaults by device
    ("balanced" on CUDA, "fast" on CPU/MPS).
    """
    with tempfile.TemporaryDirectory(prefix="mem-paper-") as directory:
        root = Path(directory)
        source, output = root / "source.pdf", root / "result.json"
        source.write_bytes(pdf)
        command = [
            sys.executable, "-m", "mem_paper.marker_worker", str(source), str(output),
        ]
        if mode is not None:
            command.extend(["--mode", mode])
        if ocr is not None:
            command.extend(["--ocr", "true" if ocr else "false"])
        completed = subprocess.run(
            command, capture_output=True, text=True, timeout=timeout, check=False
        )
        if completed.returncode:
            detail = _error_detail(completed.stderr) if completed.stderr else "unknown error"
            raise MemError(f"Marker conversion failed: {detail}")
        try:
            data = json.loads(output.read_text(encoding="utf-8"))
            figures = {
                path.name: path.read_bytes()
                for path in sorted((root / "figures").glob("*"))
                if path.is_file()
            }
            return ConversionResult(**data, figures=figures)
        except (OSError, ValueError, json.JSONDecodeError) as exc:
            raise MemError(f"Marker returned an invalid result: {exc}") from exc
