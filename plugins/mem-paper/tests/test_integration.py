import importlib

from mem.testing import PluginHarness

from mem_paper import plugin, register_summary_agent, unregister_summary_agent
from mem_paper.models import ConversionResult, MarkerBlock, ResolvedPaper

ingest_module = importlib.import_module("mem_paper.ingest")


def _mock_conversion(monkeypatch):
    monkeypatch.setattr(
        ingest_module, "resolve_source",
        lambda *args: ResolvedPaper(pdf=b"%PDF-integration", title="Integrated Paper"),
    )
    monkeypatch.setattr(
        ingest_module, "convert_pdf",
        lambda *args, **kwargs: ConversionResult(
            markdown="# Integrated\n\nSearchable content.",
            blocks=[MarkerBlock(text="Searchable content.", page=0)],
        ),
    )


def test_action_job_writes_real_mem_entity_and_artifacts(tmp_path, monkeypatch):
    _mock_conversion(monkeypatch)
    register_summary_agent("test", lambda *_args: "A generated summary.")
    try:
        with PluginHarness(plugin, tmp_path / "vault", embedder=None) as harness:
            handle = harness.invoke(
                "paper.ingest", {"source": "ignored", "summary_agent": "test"})
            assert set(handle) == {"job_id"}
            harness.run_jobs()
            [row] = harness.service.list(category="paper")
            paper = harness.service.read(row.id)
            assert paper.title == "Integrated Paper"
            assert paper.body.startswith(
                "<!-- mem:digest:start -->\nA generated summary."
            )
            assert "Searchable content" in paper.body
            assert {item["id"] for item in paper.frontmatter["artifacts"]} == {
                "source-pdf", "full-text", "blocks",
            }
            full_text = next(
                item for item in paper.frontmatter["artifacts"] if item["id"] == "full-text")
            assert full_text["blocks"].startswith("artifact:")
            indexed = harness.service.index.execute(
                "SELECT page, section_path FROM blocks "
                "WHERE entity_id = ? AND artifact_id = 'full-text'",
                (paper.id,),
            ).fetchone()
            assert tuple(indexed) == (0, "")
            with harness.ctx.artifacts.open(f"{row.path}::source-pdf") as stream:
                assert stream.read() == b"%PDF-integration"
    finally:
        unregister_summary_agent("test")


def test_subscription_returns_action_after_artifacts_are_readable(tmp_path, monkeypatch):
    _mock_conversion(monkeypatch)
    config = "[plugin.paper.digest]\nmode = \"subscription\"\n"
    with PluginHarness(plugin, tmp_path / "vault", config_toml=config, embedder=None) as harness:
        job_id = harness.invoke("paper.ingest", {"source": "ignored"})["job_id"]
        assert harness.service.jobs.run_once()
        result = harness.service.jobs.get(job_id)["result"]
        assert result["digest_status"] == "action_required"
        assert result["next_action"] == f"research-digest-paper {result['paper_id']}"
        assert harness.service.read_artifact(result["paper_id"], "full-text").text


def test_api_mode_queues_digest_only_after_ingest_finishes(tmp_path, monkeypatch):
    _mock_conversion(monkeypatch)
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    config = (
        "[plugin.paper.digest]\nmode = \"api\"\nprovider = \"openai\"\n"
        "execution = \"agent\"\nmodel = \"test-model\"\n"
    )
    with PluginHarness(plugin, tmp_path / "vault", config_toml=config, embedder=None) as harness:
        ingest_job = harness.invoke("paper.ingest", {"source": "ignored"})["job_id"]
        assert harness.service.jobs.run_once()
        result = harness.service.jobs.get(ingest_job)["result"]
        assert result["digest_status"] == "queued"
        digest_job = harness.service.jobs.get(result["digest_job_id"])
        assert digest_job["status"] == "queued"
        assert harness.service.read_artifact(result["paper_id"], "full-text").text
