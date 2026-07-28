"""Parent-side Marker subprocess boundary."""
import json
import subprocess
import sys
import tempfile
from pathlib import Path

from mem.errors import MemError

from mem_paper.models import ConversionResult


def convert_pdf(pdf: bytes, *, mode: str = "fast", ocr: bool | None = None,
                vlm: bool = False, timeout: int = 1800) -> ConversionResult:
    """Convert PDF bytes without importing Marker into the mem server process."""
    with tempfile.TemporaryDirectory(prefix="mem-paper-") as directory:
        root = Path(directory)
        source, output = root / "source.pdf", root / "result.json"
        source.write_bytes(pdf)
        command = [
            sys.executable, "-m", "mem_paper.marker_worker",
            str(source), str(output), "--mode", mode,
            "--vlm", "true" if vlm else "false",
        ]
        if ocr is not None:
            command.extend(["--ocr", "true" if ocr else "false"])
        completed = subprocess.run(
            command, capture_output=True, text=True, timeout=timeout, check=False
        )
        if completed.returncode:
            detail = completed.stderr.strip().splitlines()[-1] if completed.stderr else "unknown error"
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
