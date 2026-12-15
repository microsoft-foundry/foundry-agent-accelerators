import pytest

from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from langgraph_runtime import ModelThrottleError, _invoke_model, run_assessment


class FakeModel:
    def __init__(self, plan):
        self.plan = list(plan)
        self.final_messages = None
        self.structured_options = None

    def bind_tools(self, _tools, **_kwargs):
        self.tool_names = {tool.name for tool in _tools}
        return FakeToolModel(self)

    def with_structured_output(self, _schema, **kwargs):
        self.structured_options = kwargs
        return FakeStructuredModel(self)


class FakeToolModel:
    def __init__(self, parent):
        self.parent = parent
        self.turn = 0

    def invoke(self, _messages):
        self.turn += 1
        step = self.parent.plan.pop(0) if self.parent.plan else None
        if step is None:
            return AIMessage(content="ready for structured response")
        names = [step] if isinstance(step, str) else step
        return AIMessage(content="", tool_calls=[
            {
                "name": name,
                "args": ({"query": "incident routing"} if name == "search_policy" else
                         {"doc_id": "DOC-PHOTO-1", "pages": [1]} if name == "read_document" else {}),
                "id": f"tool-{self.turn}-{index}",
                "type": "tool_call",
            }
            for index, name in enumerate(names)
        ])


class FakeStructuredModel:
    def __init__(self, parent):
        self.parent = parent

    def invoke(self, messages):
        self.parent.final_messages = messages
        return {"parsed": {"route": "platform_oncall"}, "raw": AIMessage(content="structured")}


def _run(model, max_tool_calls=6, read_history=lambda: {}, read_document=None):
    return run_assessment(
        model=model,
        facts={"rule_flags": {"major_impact": True}},
        system="Assess safely.",
        schema={"type": "object"},
        record_noun="incident",
        knowledge_label="runbook",
        retrieve=lambda query: (
            [{"section_id": "IT-OPS-100.2", "content": "Major incident guidance"}],
            {"via": "bundled"},
        ),
        read_history=read_history,
        read_document=read_document,
        max_tool_calls=max_tool_calls,
    )


def test_langgraph_reads_history_and_searches_before_structured_assessment():
    model = FakeModel(["inspect_related_history", "search_policy"])

    assessment, usage, sections, metadata, model_ms = _run(model)

    assert assessment == {"route": "platform_oncall"}
    assert model.structured_options["strict"] is True
    assert usage["tool_calls"] == 2
    assert usage["tool_names"] == ["inspect_related_history", "search_policy"]
    assert model.tool_names == {"inspect_related_history", "search_policy"}
    assert "read_document" not in model.final_messages[0].content
    assert usage["model_turns"] == 4
    assert sections[0]["section_id"] == "IT-OPS-100.2"
    assert metadata["via"] == "bundled"
    assert metadata["searches"] == 1
    assert model_ms >= 0
    assert sum(isinstance(message, ToolMessage) for message in model.final_messages) == 2


def test_langgraph_tool_budget_prevents_excess_calls_from_executing():
    model = FakeModel(["search_policy", "inspect_related_history", "search_policy"])

    _, usage, sections, _, _ = _run(model, max_tool_calls=2)

    assert usage["tool_calls"] == 2
    assert len(sections) == 1
    assert sum(isinstance(message, ToolMessage) for message in model.final_messages) == 2


def test_langgraph_history_tool_passes_current_reference_and_related_records_to_model():
    model = FakeModel(["inspect_related_history", "search_policy"])
    history = []

    _run(model, read_history=lambda: history.append("read") or {
        "service": {"id": "S1"}, "prior_records": [{"id": "INC-000001"}],
    })

    assert history == ["read"]
    assert any(isinstance(message, ToolMessage) and '"INC-000001"' in message.content
               for message in model.final_messages)


def test_langgraph_attaches_read_photo_to_model_and_tracks_page_citation_scope():
    model = FakeModel(["inspect_related_history", "search_policy", "read_document"])

    _, usage, _, metadata, _ = _run(
        model, read_document=lambda doc_id: ("image/jpeg", b"\xff\xd8\xffsynthetic image"))

    image_messages = [message for message in model.final_messages
                      if isinstance(message, HumanMessage) and isinstance(message.content, list)]
    assert usage["tool_names"] == ["inspect_related_history", "search_policy", "read_document"]
    assert "read_document" in model.tool_names
    assert "Use read_document" in model.final_messages[0].content
    assert metadata["document_reads"] == [{"doc_id": "DOC-PHOTO-1", "pages": [1]}]
    assert image_messages[0].content[1]["image_url"]["url"].startswith("data:image/jpeg;base64,")


def test_langgraph_rejects_batch_that_exceeds_budget_before_required_reads():
    model = FakeModel([["search_policy", "inspect_related_history", "search_policy"]])

    with pytest.raises(RuntimeError, match="Tool budget exhausted"):
        _run(model, max_tool_calls=2)

    assert model.final_messages is None


def test_langgraph_can_use_full_tool_budget_and_finish():
    model = FakeModel(["search_policy", "inspect_related_history", "search_policy",
                       "search_policy", "search_policy", "search_policy"])

    _, usage, sections, _, _ = _run(model, max_tool_calls=6)

    assert usage["tool_calls"] == 6
    assert usage["model_turns"] == 8
    assert len(sections) == 1


def test_langgraph_read_tool_failure_aborts_assessment():
    model = FakeModel(["inspect_related_history"])

    def unavailable_history():
        raise RuntimeError("context unavailable")

    with pytest.raises(RuntimeError, match="context unavailable"):
        _run(model, read_history=unavailable_history)


def test_langgraph_reprompts_for_missing_tools():
    model = FakeModel([None, "search_policy", "inspect_related_history"])

    _, usage, _, _, _ = _run(model)

    assert set(usage["tool_names"]) == {"search_policy", "inspect_related_history"}
    assert any(isinstance(message, HumanMessage) and "required read tools" in message.content
               for message in model.final_messages)


def test_langgraph_fails_closed_when_model_refuses_required_tools():
    model = FakeModel([])

    with pytest.raises(RuntimeError, match="did not complete required reads"):
        _run(model)

    assert model.final_messages is None


def test_langgraph_requires_budget_for_both_read_tools():
    with pytest.raises(ValueError, match="both required read tools"):
        _run(FakeModel([]), max_tool_calls=1)


def test_model_429_is_classified_with_retry_after_without_matching_other_errors():
    class ModelResponseError(RuntimeError):
        status_code = 429
        response = type("Response", (), {"headers": {"Retry-After": "17"}})()

    with pytest.raises(ModelThrottleError) as raised:
        _invoke_model(lambda: (_ for _ in ()).throw(ModelResponseError("throttled")))
    assert raised.value.retry_after_seconds == 17

    with pytest.raises(RuntimeError, match="429"):
        _invoke_model(lambda: (_ for _ in ()).throw(RuntimeError("unrelated text mentions 429")))


def test_langgraph_traces_every_model_turn_including_structured_finalize():
    import contextlib
    spans = []

    @contextlib.contextmanager
    def trace_model(node, instructions, messages):
        span = {"node": node, "instructions": instructions, "messages": len(messages)}
        spans.append(span)
        yield span

    run_assessment(
        model=FakeModel(["inspect_related_history", "search_policy"]),
        facts={}, system="Assess.", schema={"type": "object"}, record_noun="incident", knowledge_label="runbook",
        retrieve=lambda q: ([{"section_id": "S1"}], {"via": "bundled"}), read_history=lambda: {},
        trace_model=trace_model,
    )

    assert [s["node"] for s in spans] == ["reason", "reason", "reason", "finalize"]
    assert spans[-1]["output"] == {"route": "platform_oncall"}
    assert all("gen_ai.usage.input_tokens" in s["attributes"] for s in spans)
