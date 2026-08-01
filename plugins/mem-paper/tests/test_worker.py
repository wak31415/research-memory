import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from mem.errors import MemError

from mem_paper.marker_worker import (
    TABLE_RECON_FLOOR,
    _parser,
    _walk,
    conversion_warnings,
    dropped_tables,
    marker_config,
)
from mem_paper.worker import convert_pdf

# Trimmed capture of the real Marker Markdown for arXiv:1706.03762 converted with
# `mode="balanced", disable_ocr=True`: Tables 1-3 kept only their captions, and
# Table 4 -- the one reconstruction that cleared balanced mode's 0.75 score floor
# -- kept its body. Captions can carry a leading anchor span, and a body renders
# after its caption here, so the fixture keeps both quirks.
DROPPED_TABLE_MARKDOWN = """\
To this end, we add "positional encodings" to the input embeddings.

<span id="page-5-0"></span>Table 1: Maximum path lengths, per-layer complexity and
minimum number of sequential operations for different layer types.

#### 3.5 Positional Encoding

Table 2: The Transformer achieves better BLEU scores than previous
state-of-the-art models at a fraction of the training cost.

<span id="page-7-0"></span>

Residual Dropout We apply dropout to the output of each sub-layer.

<span id="page-8-0"></span>Table 3: Variations on the Transformer architecture.
We present these results in Table [3.](#page-8-0)

Table 4: The Transformer generalizes well to English constituency parsing

<span id="page-9-4"></span>

| Parser              | Training                 | WSJ 23 F1 |
|---------------------|--------------------------|-----------|
| Vinyals & Kaiser    | WSJ only, discriminative | 88.3      |
| Transformer (4 layers) | semi-supervised       | 92.7      |
"""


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
        "pdftext_workers": 1,
    }
    assert marker_config("balanced", True) == {
        "output_format": "markdown", "mode": "balanced", "force_ocr": True,
    }


def test_marker_config_never_requests_a_cloud_llm_service():
    """`use_llm` routes Marker to GoogleGeminiService; mem-paper stays local-only."""
    for mode in (None, "fast", "balanced"):
        assert "use_llm" not in marker_config(mode, None)
        assert "llm_service" not in marker_config(mode, None)


def test_marker_config_never_sends_markers_cli_only_multiprocessing_flag():
    """`disable_multiprocessing` is CLI sugar for `pdftext_workers=1`.

    Marker's converter config never reads it (only `MarkerConfigParser`
    translates it, in `marker/config/parser.py`), so passing it raw is inert.
    """
    for mode in (None, "fast", "balanced"):
        for ocr in (None, True, False):
            assert "disable_multiprocessing" not in marker_config(mode, ocr)


def test_marker_config_defers_unset_mode_to_markers_device_default():
    assert marker_config(None, None) == {"output_format": "markdown"}
    assert marker_config(None, False) == {
        "output_format": "markdown",
        "disable_ocr": True,
        "min_recon_score": TABLE_RECON_FLOOR,
    }


def test_marker_config_keeps_table_reconstructions_when_ocr_is_disabled():
    """`disable_ocr` removes the fallback that rescues a rejected table (#146).

    Marker's TableProcessor throws away a pdftext table reconstruction scoring
    below `min_recon_score` (0.75 in balanced mode) because it expects to OCR the
    table crop instead -- but `disable_ocr` returns early from that fallback, so
    the table ends up with no body at all and only its caption survives. With no
    fallback left, keep what Marker's own fast path would have kept.
    """
    for mode in (None, "fast", "balanced"):
        assert marker_config(mode, False)["min_recon_score"] == TABLE_RECON_FLOOR
        # OCR available: Marker's own thresholds decide, fallback included.
        assert "min_recon_score" not in marker_config(mode, None)
        assert "min_recon_score" not in marker_config(mode, True)


def test_dropped_table_bodies_are_named_per_paper():
    assert dropped_tables(DROPPED_TABLE_MARKDOWN) == ["Table 1", "Table 2", "Table 3"]
    warning = conversion_warnings(DROPPED_TABLE_MARKDOWN)[0]
    assert "Table 1, Table 2, Table 3" in warning
    assert "Table 4" not in warning


def test_no_table_warning_when_every_caption_kept_its_body():
    intact = (
        "Table 1: Results.\n\n"
        "| Model | BLEU |\n|---|---|\n| Transformer | 28.4 |\n\n"
        "<span id=\"p2\"></span>Table 2: Ablations.\n\n"
        "<table><tr><td>base</td><td>25.8</td></tr></table>\n"
    )
    assert dropped_tables(intact) == []
    assert conversion_warnings(intact) == []
    assert conversion_warnings("No tables here, just prose about Table 3.") == []


def test_worker_omits_mode_flag_when_mode_is_unset(monkeypatch):
    commands = []

    def run(command, **kwargs):
        commands.append(command)
        Path(command[4]).write_text(json.dumps({"markdown": "# R", "blocks": []}))
        return SimpleNamespace(returncode=0, stderr="")

    monkeypatch.setattr("mem_paper.worker.subprocess.run", run)
    convert_pdf(b"%PDF")
    assert "--mode" not in commands[0] and "--vlm" not in commands[0]
    convert_pdf(b"%PDF", mode="balanced")
    assert commands[1][commands[1].index("--mode") + 1] == "balanced"


def test_marker_worker_cli_rejects_stale_accurate_mode():
    parser, argv = _parser(), ["in.pdf", "out.json"]
    assert parser.parse_args(argv).mode is None
    assert parser.parse_args([*argv, "--mode", "balanced"]).mode == "balanced"
    with pytest.raises(SystemExit):
        parser.parse_args([*argv, "--mode", "accurate"])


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
        "pdftext_workers": 1,
        "disable_ocr": True,
        "min_recon_score": TABLE_RECON_FLOOR,
    }
