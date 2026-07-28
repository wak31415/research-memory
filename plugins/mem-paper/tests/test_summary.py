import pytest
from mem.errors import MemError

from mem_paper.models import PaperIngestInput
from mem_paper.summary import register_summary_agent, summarize, unregister_summary_agent


def test_default_is_disabled_and_named_provider_is_isolated():
    request = PaperIngestInput(source="paper.pdf")
    assert summarize(None, "full text", request, object()) is None
    calls = []
    register_summary_agent(
        "test", lambda markdown, inp, ctx: calls.append((markdown, inp, ctx)) or " concise ",
    )
    try:
        context = object()
        assert summarize("test", "full text", request, context) == "concise"
        assert calls == [("full text", request, context)]
    finally:
        unregister_summary_agent("test")


def test_unknown_or_failed_summary_agent_is_explicit():
    request = PaperIngestInput(source="paper.pdf", summary_agent="missing")
    with pytest.raises(MemError, match="unknown paper summary agent"):
        summarize(request.summary_agent, "text", request, object())
    register_summary_agent("empty", lambda *_args: "")
    try:
        with pytest.raises(MemError, match="empty summary"):
            summarize("empty", "text", request, object())
    finally:
        unregister_summary_agent("empty")
