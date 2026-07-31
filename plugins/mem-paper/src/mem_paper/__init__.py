"""mem-paper plugin entry point."""
from mem.actions import ActionSpec

from mem_paper.digest import generate_digest, save_digest
from mem_paper.ingest import ingest
from mem_paper.models import (
    DigestGenerateInput,
    DigestGenerateOutput,
    DigestSaveInput,
    DigestSaveOutput,
    PaperIngestInput,
    PaperIngestOutput,
)
from mem_paper.summary import register_summary_agent, unregister_summary_agent


class PaperPlugin:
    name = "paper"

    def register(self, registry) -> None:
        registry.add_action(ActionSpec(
            name="paper.ingest",
            description="Ingest a local, HTTPS, arXiv, or DOI PDF with Marker",
            cli_path="paper ingest",
            input_model=PaperIngestInput,
            output_model=PaperIngestOutput,
            mode="job",
            handler=ingest,
        ))
        registry.add_action(ActionSpec(
            name="paper.digest.generate",
            description="Generate a paper digest with the configured API provider",
            input_model=DigestGenerateInput,
            output_model=DigestGenerateOutput,
            mode="job",
            handler=generate_digest,
        ))
        registry.add_action(ActionSpec(
            name="paper.digest.save",
            description="Idempotently replace a paper's digest Markdown",
            input_model=DigestSaveInput,
            output_model=DigestSaveOutput,
            mode="inline",
            handler=save_digest,
        ))


plugin = PaperPlugin()

__all__ = [
    "DigestGenerateInput",
    "DigestGenerateOutput",
    "DigestSaveInput",
    "DigestSaveOutput",
    "PaperIngestInput",
    "PaperIngestOutput",
    "ingest",
    "plugin",
    "register_summary_agent",
    "unregister_summary_agent",
]
