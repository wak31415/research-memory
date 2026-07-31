import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from mem.errors import MemError

from mem_paper.marker_worker import _walk, marker_config
from mem_paper.worker import convert_pdf


def test_marker_is_mocked_at_process_boundary(monkeypatch):
    def run(command, **kwargs):
        source, output = Path(command[3]), Path(command[4])
        assert source.read_bytes() == b"%PDF-fixture"
        (output.parent / "figures").mkdir()
        (output.parent / "figures" / "plot.png").write_bytes(b"png")
        output.write_text(json.dumps({
            "markdown": "# Result", "blocks": [{"text": "Result", "page": 0}],
        }))
        return SimpleNamespace(returncode=0, stderr="")

    monkeypatch.setattr("mem_paper.worker.subprocess.run", run)
    result = convert_pdf(b"%PDF-fixture", mode="fast")
    assert result.markdown == "# Result"
    assert result.blocks[0].page == 0
    assert result.figures == {"plot.png": b"png"}


def test_worker_failure_is_a_mem_error(monkeypatch):
    monkeypatch.setattr(
        "mem_paper.worker.subprocess.run",
        lambda *a, **k: SimpleNamespace(returncode=1, stderr="model crashed\n"),
    )
    with pytest.raises(MemError, match="model crashed"):
        convert_pdf(b"%PDF")


def test_worker_failure_surfaces_full_final_exception_block(monkeypatch):
    stderr = (
        "Traceback (most recent call last):\n"
        '  File "worker.py", line 10, in run\n'
        "    convert()\n"
        "surya.recognition.util.SpawnError: llama-server binary not found."
        " Install with: brew install llama.cpp\n"
        "Alternatively, provide the full path to the binary by setting LLAMA_CPP_BINARY.\n"
        "in your PATH, or download a release from https://github.com/ggml-org/llama.cpp.\n"
        "Or set LLAMA_CPP_BINARY in your env to the binary path.\n"
    )
    monkeypatch.setattr(
        "mem_paper.worker.subprocess.run",
        lambda *a, **k: SimpleNamespace(returncode=1, stderr=stderr),
    )
    with pytest.raises(MemError) as exc_info:
        convert_pdf(b"%PDF")
    message = str(exc_info.value)
    assert "brew install llama.cpp" in message
    assert "Or set LLAMA_CPP_BINARY in your env to the binary path." in message


def test_marker_config_honors_mode_without_llm_in_fast_path():
    assert marker_config("fast", None) == {
        "output_format": "markdown",
        "mode": "fast",
        "disable_multiprocessing": True,
        "use_llm": False,
    }
    assert marker_config("accurate", True) == {
        "output_format": "markdown", "mode": "accurate", "force_ocr": True,
        "use_llm": False,
    }
    assert marker_config("accurate", None, vlm=True)["use_llm"] is True


def test_marker_tree_preserves_available_page_bbox_and_section():
    blocks = list(_walk({
        "block_type": "SectionHeader", "text": "Results", "heading_level": 1,
        "page_id": 4, "bbox": [1, 2, 30, 40],
        "children": [{"block_type": "Text", "text": "Measured.", "page": 4,
                      "bbox": [2, 10, 28, 20]}],
    }))
    assert blocks[0].page == 4 and blocks[0].bbox == [1.0, 2.0, 30.0, 40.0]
    assert blocks[1].page == 4 and blocks[1].bbox == [2.0, 10.0, 28.0, 20.0]
    assert blocks[1].section_path == ["Results"]
    assert marker_config("fast", False) == {
        "output_format": "markdown",
        "mode": "fast",
        "disable_multiprocessing": True,
        "use_llm": False,
        "disable_ocr": True,
    }
