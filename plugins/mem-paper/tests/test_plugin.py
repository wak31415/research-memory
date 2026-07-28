from mem_paper import plugin
from mem_paper.models import PaperIngestInput, PaperIngestOutput


class Registry:
    def __init__(self):
        self.actions = []

    def add_action(self, action):
        self.actions.append(action)


def test_registers_job_action():
    registry = Registry()
    plugin.register(registry)
    action = registry.actions[0]
    assert action.name == "paper.ingest"
    assert action.cli_path == "paper ingest"
    assert action.mode == "job"
    assert action.input_model is PaperIngestInput
    assert action.output_model is PaperIngestOutput
    assert [(item.name, item.mode) for item in registry.actions[1:]] == [
        ("paper.digest.generate", "job"),
        ("paper.digest.save", "inline"),
    ]


def test_summary_agent_is_off_by_default():
    assert PaperIngestInput(source="paper.pdf").summary_agent is None
