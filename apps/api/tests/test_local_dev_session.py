"""Phase 13: local development session tests.

Hermetic core: a scripted model and synthetic deterministic tools; no
inference server and no database required. Knowledge-dependent tests
reuse the synthetic AI-Core fixture over a real local stdio MCP session
and are skipped unless TAPIO_AI_CORE_REPO points at an AI-Core checkout.
The accepted pilot, its frozen hashes and all historical baselines are
untouched by this file; synthetic examples only.
"""

import asyncio
import importlib.util
import json
import os
from datetime import date
from pathlib import Path
from types import SimpleNamespace

import pytest

from tapio.agent.local_dev import (
    FINISH_NAME,
    LocalAssistantSession,
    LocalFinish,
)
from tapio.agent.model import ModelTurn, ToolCall
from tapio.agent.providers.capability import ProviderCapability, ProviderDisclosure
from tapio.agent.providers.ollama import LOCAL_PROVIDER_DISCLOSURE, OllamaError
from tapio.tools.errors import ErrorCode, ToolFailure
from tapio.tools.registry import Registry, Tool
from tapio.tools.schemas import ScenarioQuery, Schema

_REPO = os.environ.get("TAPIO_AI_CORE_REPO", "")


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    # Hermetic sessions must never inherit an ambient trusted configuration.
    monkeypatch.delenv("TAPIO_AI_CORE_MCP_CONFIG", raising=False)
    monkeypatch.delenv("TAPIO_AI_CORE_REPO", raising=False)


KNOWLEDGE = pytest.mark.skipif(
    not _REPO or not (Path(_REPO) / "mcp" / "server.py").is_file(),
    reason="set TAPIO_AI_CORE_REPO to an AI-Core checkout to run these tests",
)

LOCAL = ProviderDisclosure(capability=ProviderCapability.LOCAL)
CLOUD = ProviderDisclosure(capability=ProviderCapability.CLOUD)


class ScriptedModel:
    """Injected model: deterministic turns, recorded requests."""

    disclosure = LOCAL_PROVIDER_DISCLOSURE

    def __init__(self, turns):
        self.turns = list(turns)
        self.requests = []

    async def generate_with_tools(self, messages, tools):
        self.requests.append(json.loads(json.dumps(messages, default=str)))
        item = self.turns.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


class CloudModel(ScriptedModel):
    disclosure = CLOUD


class AnonymousModel:
    async def generate_with_tools(self, messages, tools):
        raise AssertionError("must not be reachable")


class AddInput(Schema):
    a: int
    b: int


class AddOutput(Schema):
    total: int


class SumInput(Schema):
    values: list[float]


class SumOutput(Schema):
    total: float
    count: int


def registry_with_tools(tmp_path):
    registry = Registry(audit_path=tmp_path / "audit.jsonl")
    registry.add(
        Tool(
            "add",
            "Synthetic deterministic addition.",
            AddInput,
            AddOutput,
            lambda args: {"total": args.a + args.b},
        )
    )
    registry.add(
        Tool(
            "sum_values",
            "Synthetic deterministic summation.",
            SumInput,
            SumOutput,
            lambda args: {"total": sum(args.values), "count": len(args.values)},
        )
    )
    return registry


def call(name, **arguments):
    return ModelTurn(call=ToolCall(name=name, arguments=arguments))


def finish(answer="done", handles=(), key="results"):
    return ModelTurn(
        call=ToolCall(
            name=FINISH_NAME,
            arguments={
                "answer": answer,
                "evidence_handles": list(handles),
                "message_key": key,
            },
        )
    )


def test_tool_selection_and_cited_completion(tmp_path):
    registry = registry_with_tools(tmp_path)
    model = ScriptedModel([call("add", a=2, b=3), finish("sum is 5", ["E0"])])
    with LocalAssistantSession.open(registry, model) as session:
        result = asyncio.run(session.ask("what is 2+3?"))
    assert result["status"] == "COMPLETE"
    assert result["answer"] == "sum is 5"
    assert result["citations"] == [{"evidence_handle": "E0", "tool": "add", "call_index": 0}]
    assert result["gaps"] == ["KNOWLEDGE_NOT_CONFIGURED"]
    # The follow-up turn saw the executed result as trusted-marked data.
    second = model.requests[1]
    tool_message = next(m for m in second if m.get("role") == "tool")
    assert json.loads(tool_message["content"])["data"] == {"total": 5}


def test_multi_step_calculation(tmp_path):
    registry = registry_with_tools(tmp_path)
    model = ScriptedModel(
        [
            call("add", a=1, b=2),
            call("sum_values", values=[1.0, 2.0, 3.0]),
            finish("12 total", ["E0", "E1"]),
        ]
    )
    with LocalAssistantSession.open(registry, model) as session:
        result = asyncio.run(session.ask("multi-step?"))
    assert result["status"] == "COMPLETE"
    assert [c["tool"] for c in result["citations"]] == ["add", "sum_values"]


def test_unknown_tool_is_fed_back_as_data(tmp_path):
    registry = registry_with_tools(tmp_path)
    model = ScriptedModel([call("ghost_tool"), finish("recovered", [], "missing_evidence")])
    with LocalAssistantSession.open(registry, model) as session:
        result = asyncio.run(session.ask("unknown?"))
    assert result["status"] == "COMPLETE"
    assert "ghost_tool:UNKNOWN_TOOL" in result["gaps"]
    assert result["message_key"] == "missing_evidence"


def test_invalid_finish_content_is_rejected(tmp_path):
    registry = registry_with_tools(tmp_path)
    for arguments in (
        {"answer": "", "evidence_handles": [], "message_key": "results"},
        {"answer": "x", "evidence_handles": ["E9"], "message_key": "results"},
        {"answer": "x", "evidence_handles": ["X9"], "message_key": "results"},
        {"answer": "x", "evidence_handles": ["E0", "E0"], "message_key": "results"},
        {"answer": "x", "evidence_handles": [], "message_key": "not_a_key"},
        {"answer": "x", "evidence_handles": [], "message_key": "results", "extra": 1},
    ):
        # One rejection is fed back; a second invalid finish is terminal.
        model = ScriptedModel(
            [
                ModelTurn(call=ToolCall(name=FINISH_NAME, arguments=arguments)),
                ModelTurn(call=ToolCall(name=FINISH_NAME, arguments=arguments)),
            ]
        )
        with LocalAssistantSession.open(registry, model) as session:
            result = asyncio.run(session.ask("bad finish?"))
        assert result["status"] == "INVALID_FINAL_CONTENT"
        assert result["gaps"]


def test_invalid_finish_is_rejected_once_then_recoverable(tmp_path):
    """A stale evidence citation is rejected once with feedback, and a
    corrected finish still completes with valid citations."""
    registry = registry_with_tools(tmp_path)
    model = ScriptedModel(
        [
            call("add", a=2, b=2),
            ModelTurn(
                call=ToolCall(
                    name=FINISH_NAME,
                    arguments={"answer": "4", "evidence_handles": ["E7"], "message_key": "results"},
                )
            ),
            finish("4", ["E0"]),
        ]
    )
    with LocalAssistantSession.open(registry, model) as session:
        result = asyncio.run(session.ask("what is 2+2?"))
    assert result["status"] == "COMPLETE"
    assert [c["evidence_handle"] for c in result["citations"]] == ["E0"]
    rejection = model.requests[2][-1]
    assert "UNKNOWN_EVIDENCE_HANDLE" in rejection["content"]


def test_repeated_calls_stop_as_loop(tmp_path):
    registry = registry_with_tools(tmp_path)
    model = ScriptedModel([call("add", a=1, b=1)] * 3)
    with LocalAssistantSession.open(registry, model, max_rounds=6) as session:
        result = asyncio.run(session.ask("looping?"))
    assert result["status"] == "LOOP_DETECTED"


def test_max_rounds_is_bounded(tmp_path):
    registry = registry_with_tools(tmp_path)
    model = ScriptedModel([call("add", a=i, b=0) for i in range(6)])
    with LocalAssistantSession.open(registry, model, max_rounds=3) as session:
        result = asyncio.run(session.ask("endless?"))
    assert result["status"] == "MAX_ROUNDS"
    assert result["model_rounds"] == 3


def test_unfinished_turn_preserves_question_for_follow_up(tmp_path):
    """An unfinished turn must keep its subject in context, so a follow-up
    question retains its antecedent even when the previous turn failed."""
    registry = registry_with_tools(tmp_path)
    model = ScriptedModel([call("add", a=i, b=0) for i in range(3)] + [finish("4", [])])
    with LocalAssistantSession.open(registry, model, max_rounds=3) as session:
        first = asyncio.run(session.ask("what is the tariff?"))
        second = asyncio.run(session.ask("repeat your answer"))
    assert first["status"] == "MAX_ROUNDS"
    assert second["status"] == "COMPLETE"
    follow_up = model.requests[3]
    assert {"role": "user", "content": "what is the tariff?"} in follow_up
    assert not any(m.get("role") == "tool" for m in follow_up)


def test_missing_call_gets_one_nudge(tmp_path):
    registry = registry_with_tools(tmp_path)
    model = ScriptedModel([ModelTurn(), finish("after nudge", [])])
    with LocalAssistantSession.open(registry, model) as session:
        result = asyncio.run(session.ask("no call?"))
    assert result["status"] == "COMPLETE"
    assert len(model.requests) == 2
    assert "finish_local_answer" in model.requests[1][-1]["content"]


def test_note_interrupted_keeps_subject_for_follow_up(tmp_path):
    """A cancelled turn keeps its subject, so a follow-up question
    retains its antecedent even though no answer was produced."""
    registry = registry_with_tools(tmp_path)
    model = ScriptedModel([finish("done", [])])
    with LocalAssistantSession.open(registry, model) as session:
        session.note_interrupted("what is the tariff?")
        result = asyncio.run(session.ask("repeat your answer"))
    assert result["status"] == "COMPLETE"
    follow_up = model.requests[0]
    assert {"role": "user", "content": "what is the tariff?"} in follow_up
    assert any(
        m.get("role") == "assistant" and "CANCELLED" in m.get("content", "")
        for m in follow_up
    )


def test_persistent_missing_call_is_invalid(tmp_path):
    registry = registry_with_tools(tmp_path)
    model = ScriptedModel([ModelTurn(), ModelTurn()])
    with LocalAssistantSession.open(registry, model, max_rounds=2) as session:
        result = asyncio.run(session.ask("silent?"))
    assert result["status"] == "INVALID_FINAL_CONTENT"


def test_model_timeout_is_bounded(tmp_path):
    class SlowModel(ScriptedModel):
        async def generate_with_tools(self, messages, tools):
            self.requests.append(messages)
            await asyncio.sleep(5)
            return finish()

    registry = registry_with_tools(tmp_path)
    model = SlowModel([])
    with LocalAssistantSession.open(registry, model, model_timeout=0.05) as session:
        result = asyncio.run(session.ask("slow?"))
    assert result["status"] == "MODEL_TIMEOUT"


def test_provider_errors_are_explicit(tmp_path):
    registry = registry_with_tools(tmp_path)
    model = ScriptedModel([OllamaError("OLLAMA_PROVIDER_UNAVAILABLE")])
    with LocalAssistantSession.open(registry, model) as session:
        result = asyncio.run(session.ask("down?"))
    assert result["status"] == "INVALID_PROVIDER_RESPONSE"


def test_transient_provider_error_is_retried_once(tmp_path):
    """A malformed local response (HTTP 5xx) is fed back once and the
    turn can still complete."""
    registry = registry_with_tools(tmp_path)
    model = ScriptedModel(
        [
            OllamaError("OLLAMA_PROVIDER_HTTP_500"),
            call("add", a=1, b=1),
            finish("2", ["E0"]),
        ]
    )
    with LocalAssistantSession.open(registry, model) as session:
        result = asyncio.run(session.ask("1+1?"))
    assert result["status"] == "COMPLETE"
    assert len(model.requests) == 3
    assert "OLLAMA_PROVIDER_HTTP_500" in model.requests[1][-1]["content"]


def test_persistent_provider_error_stays_terminal(tmp_path):
    registry = registry_with_tools(tmp_path)
    model = ScriptedModel([OllamaError("OLLAMA_PROVIDER_HTTP_500")] * 2)
    with LocalAssistantSession.open(registry, model) as session:
        result = asyncio.run(session.ask("down?"))
    assert result["status"] == "INVALID_PROVIDER_RESPONSE"
    assert result["gaps"] == ["OLLAMA_PROVIDER_HTTP_500"]


def test_many_tool_calls_get_one_finish_pressure(tmp_path):
    """A wandering turn is pressured once to finish once it has made many
    tool calls; the pressure never rejects a tool result."""
    from tapio.agent.local_dev import TOOL_CALL_PRESSURE

    registry = registry_with_tools(tmp_path)
    turns = [call("add", a=i, b=0) for i in range(TOOL_CALL_PRESSURE)] + [finish("done", [])]
    model = ScriptedModel(turns)
    with LocalAssistantSession.open(registry, model, max_rounds=6) as session:
        result = asyncio.run(session.ask("wanders?"))
    assert result["status"] == "COMPLETE"
    last_request = model.requests[-1]
    assert any("Finish now with" in str(m.get("content", "")) for m in last_request)


def test_invalid_requests_raise(tmp_path):
    registry = registry_with_tools(tmp_path)
    model = ScriptedModel([])
    with LocalAssistantSession.open(registry, model) as session:
        for question in ("", "   ", "x" * 8001, 42):
            with pytest.raises(ValueError, match="INVALID_LOCAL_REQUEST"):
                asyncio.run(session.ask(question))


def test_cloud_provider_cannot_open_a_session(tmp_path):
    registry = registry_with_tools(tmp_path)
    with pytest.raises(PermissionError, match="LOCAL_PROVIDER_REQUIRED"):
        LocalAssistantSession(registry, CloudModel([]))
    with pytest.raises(PermissionError, match="LOCAL_PROVIDER_REQUIRED"):
        LocalAssistantSession(registry, AnonymousModel())


def test_invalid_round_limits(tmp_path):
    registry = registry_with_tools(tmp_path)
    model = ScriptedModel([])
    for rounds in (0, 7, "3"):
        with pytest.raises(ValueError, match="INVALID_LOCAL_REQUEST_LIMIT"):
            LocalAssistantSession(registry, model, max_rounds=rounds)


def test_follow_up_reuses_conversation_context(tmp_path):
    registry = registry_with_tools(tmp_path)
    model = ScriptedModel(
        [call("add", a=2, b=2), finish("4", ["E0"]), finish("the previous answer was 4", [])]
    )
    with LocalAssistantSession.open(registry, model) as session:
        first = asyncio.run(session.ask("what is 2+2?"))
        second = asyncio.run(session.ask("repeat your answer"))
    assert first["status"] == second["status"] == "COMPLETE"
    follow_up = model.requests[2]
    assert {"role": "user", "content": "what is 2+2?"} in follow_up
    # Evidence is never replayed from history; only the conversation is.
    assert not any(m.get("role") == "tool" for m in follow_up)
    session.clear()
    assert session.conversation == []


def test_local_finish_contract():
    final = LocalFinish.model_validate(
        {"answer": "x", "evidence_handles": ["E0"], "message_key": "results"}
    )
    assert final.evidence_handles == ["E0"]
    defaulted = LocalFinish.model_validate({"answer": "x"})
    assert defaulted.evidence_handles == [] and defaulted.message_key == "results"
    assert defaulted.outcome == "ANSWERED"
    with pytest.raises(ValueError):
        LocalFinish.model_validate({"answer": "x", "message_key": "not_a_key"})


def test_schema_error_feedback_names_invalid_fields(tmp_path):
    """A rejected call returns the invalid field paths as corrective
    feedback, and the turn recovers with a corrected call."""
    registry = registry_with_tools(tmp_path)
    model = ScriptedModel(
        [call("add", a="x", b=1), call("add", a=2, b=3), finish("5", ["E0"])]
    )
    with LocalAssistantSession.open(registry, model) as session:
        result = asyncio.run(session.ask("what is 2+3?"))
    assert result["status"] == "COMPLETE"
    rejection = json.loads(model.requests[1][-1]["content"])
    assert rejection["ok"] is False
    assert rejection["error"]["code"] == "MODEL_TOOL_SCHEMA_ERROR"
    assert [entry["path"] for entry in rejection["error"]["fields"]] == ["a"]
    assert rejection["error"]["fields"][0]["type"]


def test_repeated_unsuccessful_calls_are_refused(tmp_path):
    """After the per-tool failure limit is reached, further calls to the
    same tool are refused without execution; the turn still completes."""
    registry = registry_with_tools(tmp_path)
    model = ScriptedModel(
        [
            call("add", a="x", b=0),
            call("add", a=None, b=0),
            call("add", a=1, b=1),
            finish("done", []),
        ]
    )
    with LocalAssistantSession.open(registry, model, max_rounds=6) as session:
        result = asyncio.run(session.ask("retry?"))
    assert result["status"] == "COMPLETE"
    assert "add:REPEATED_UNSUCCESSFUL_CALL" in result["gaps"]
    # Only the first two attempts reached the registry; the third was
    # refused locally without a new audit record.
    assert sum(1 for _ in open(tmp_path / "audit.jsonl")) == 2


def test_a_success_resets_the_failure_counters(tmp_path):
    """New information (a successful tool result) re-opens the tool."""
    registry = registry_with_tools(tmp_path)
    model = ScriptedModel(
        [
            call("add", a="x", b=0),
            call("add", a=None, b=0),
            call("sum_values", values=[1.0]),
            call("add", a=1, b=1),
            finish("done", []),
        ]
    )
    with LocalAssistantSession.open(registry, model, max_rounds=6) as session:
        result = asyncio.run(session.ask("retry after success?"))
    assert result["status"] == "COMPLETE"
    assert not any("REPEATED_UNSUCCESSFUL_CALL" in gap for gap in result["gaps"])
    # Two failures, then a success re-opened the tool for a valid call.
    assert sum(1 for _ in open(tmp_path / "audit.jsonl")) == 4


def test_policy_grounds_relative_dates_in_local_calendar(tmp_path):
    registry = registry_with_tools(tmp_path)
    model = ScriptedModel([finish("ok", [])])
    with LocalAssistantSession.open(registry, model) as session:
        asyncio.run(session.ask("what is the current contract?"))
    system = model.requests[0][0]["content"]
    assert date.today().isoformat() in system
    assert "never in the latest period present in the data" in system
    assert "unavailable for that" in system


def test_tool_failure_details_reach_the_model(tmp_path):
    """Safe corrective details (such as a coverage window) flow through to
    the tool message; record values never do."""

    def refuse(args):
        raise ToolFailure(
            ErrorCode.INCOMPLETE_COVERAGE,
            details={"available_from": "2025-01-01", "available_to": "2025-12-31"},
        )

    registry = Registry(audit_path=tmp_path / "audit.jsonl")
    registry.add(Tool("refuse", "Synthetic refusal.", AddInput, AddOutput, refuse))
    model = ScriptedModel(
        [call("refuse", a=1, b=2), finish("gap named", [], "missing_evidence")]
    )
    with LocalAssistantSession.open(registry, model) as session:
        result = asyncio.run(session.ask("coverage?"))
    assert result["status"] == "COMPLETE"
    payload = json.loads(model.requests[1][-1]["content"])
    assert payload["error"]["code"] == "INCOMPLETE_COVERAGE"
    assert payload["error"]["details"]["available_from"] == "2025-01-01"


def test_policy_preserves_followup_scope_and_forbids_unsupported_reading(tmp_path):
    registry = registry_with_tools(tmp_path)
    model = ScriptedModel([finish("ok", [])])
    with LocalAssistantSession.open(registry, model) as session:
        asyncio.run(session.ask("anything?"))
    system = model.requests[0][0]["content"]
    assert "follow-up question keeps the subject and period" in system
    assert "saved comparisons and" in system
    assert "reduced or standard rate" in system


def test_scenario_query_decodes_a_json_encoded_scenario():
    """A nested argument serialized as a JSON string is normalized
    deterministically; the computation and provenance are unchanged."""
    query = ScenarioQuery.model_validate(
        {
            "date_from": "2025-01-01",
            "date_to": "2025-01-31",
            "scenario": json.dumps(
                {
                    "name": "hypothetical",
                    "import_pricing_type": "fixed",
                    "fixed_import_price": "0.085",
                    "supplier_monthly_fee": "2",
                    "price_basis": "GROSS",
                    "vat_rate": "25.5",
                }
            ),
        }
    )
    assert query.scenario.name == "hypothetical"
    assert str(query.scenario.fixed_import_price) == "0.085"


def test_scenario_query_normalizes_json_numbers_to_decimal_text():
    """A decimal amount written as a JSON number becomes its shortest
    decimal representation; the binary-float guard still holds."""
    query = ScenarioQuery.model_validate(
        {
            "date_from": "2025-01-01",
            "date_to": "2025-01-31",
            "scenario": {
                "name": "hypothetical",
                "import_pricing_type": "fixed",
                "fixed_import_price": 0.085,
                "supplier_monthly_fee": 2,
                "price_basis": "GROSS",
                "vat_rate": 25.5,
            },
        }
    )
    assert str(query.scenario.fixed_import_price) == "0.085"
    assert str(query.scenario.vat_rate) == "25.5"


def test_clarification_outcome_is_first_class_and_continues(tmp_path):
    """A clarification turn is a successful outcome; the owner's reply
    continues the same investigation without repeating the question."""
    registry = registry_with_tools(tmp_path)
    clarification = ModelTurn(
        call=ToolCall(
            name=FINISH_NAME,
            arguments={
                "answer": "Which month should I price?",
                "evidence_handles": [],
                "message_key": "results",
                "outcome": "CLARIFICATION",
            },
        )
    )
    model = ScriptedModel([clarification, finish("January 2025", [])])
    with LocalAssistantSession.open(registry, model) as session:
        first = asyncio.run(session.ask("what would I save?"))
        second = asyncio.run(session.ask("January 2025"))
    assert first["status"] == "COMPLETE"
    assert first["outcome"] == "CLARIFICATION"
    assert second["status"] == "COMPLETE"
    follow_up = model.requests[1]
    assert {"role": "user", "content": "what would I save?"} in follow_up


def test_policy_escalates_before_asking_owner_and_reports_deterministic_figures(tmp_path):
    """Escalation through authorized tools precedes asking the owner, and
    a supplier-scope hypothetical is reported from the deterministic tool
    figure with its components, never from a simple recalculation."""
    registry = registry_with_tools(tmp_path)
    model = ScriptedModel([finish("ok", [])])
    with LocalAssistantSession.open(registry, model) as session:
        asyncio.run(session.ask("which billing period does the invoice cover?"))
    system = model.requests[0][0]["content"]
    assert "Before asking the owner for information, escalate" in system
    assert "billing periods" in system
    assert "An invoice date is not a billing period" in system
    assert "ask one targeted question instead of guessing" in system
    assert "never requires historical grid tariffs" in system
    assert "authoritative" in system
    assert "identify the input the owner's figure would imply" in system


def test_invoice_billing_periods_are_projected_from_the_source_document():
    """Only periods the source document documents are projected; duplicates
    collapse and undocumentable entries are skipped, never inferred."""
    from apps.api.app.services.tool_queries import Queries
    from tapio.tools.schemas import InvoiceSummary

    class Document:
        document_metadata = {
            "bill": {
                "energy": [
                    {"period_start": "2025-01-01", "period_end": "2025-01-31"},
                    {"period_start": "2025-01-01", "period_end": "2025-01-31"},
                    {"period_start": "2024-12-01", "period_end": "2024-12-31"},
                    {"period_start": "not-a-date", "period_end": None},
                    {},
                ]
            }
        }

    periods = Queries.billing_periods(Document())
    assert [(p.period_start, p.period_end) for p in periods] == [
        (date(2025, 1, 1), date(2025, 1, 31)),
        (date(2024, 12, 1), date(2024, 12, 31)),
    ]
    assert InvoiceSummary.model_fields["billing_periods"].default_factory() == []


def test_policy_traces_scenario_pricing_inputs_to_evidence(tmp_path):
    """Scenario pricing inputs must be traceable to an explicitly stated
    hypothetical or a cited contract's documented terms; a mismatch is
    named before a result is presented as the cost under a contract."""
    registry = registry_with_tools(tmp_path)
    model = ScriptedModel([finish("ok", [])])
    with LocalAssistantSession.open(registry, model) as session:
        asyncio.run(session.ask("what would this contract cost?"))
    system = model.requests[0][0]["content"]
    assert "traceable to its" in system
    assert "documented terms of a cited contract" in system
    assert "never reuse" in system
    assert "name the mismatch and the terms" in system
    assert "first check whether it" in system
    assert "different documented contract terms" in system


# --- knowledge-dependent tests (synthetic AI-Core fixture) ----------------


def _module(name, path):
    import sys

    sys.path.insert(0, str(path.parent))
    try:
        spec = importlib.util.spec_from_file_location(name, path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    finally:
        sys.path.remove(str(path.parent))
    return module


def _write_jsonl(path, records):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("".join(json.dumps(record) + "\n" for record in records))


def _grant(selftest, grant_id, scope, record_types, operations, revoked_at=None):
    return selftest.make_grant(
        grant_id, "tapio", scope, record_types, operations, revoked_at=revoked_at
    )


@pytest.fixture()
def env(tmp_path):
    selftest = _module("ai_core_retrieval_selftest", Path(_REPO) / "retrieval" / "selftest.py")
    root = tmp_path / "knowledge"
    store, memory = selftest.build_fixture(root)
    grants = store / "permissions" / "tapio.jsonl"
    _write_jsonl(
        grants,
        [
            _grant(
                selftest,
                "grant-tapio-dev-001",
                ["electricity"],
                ["fact", "evidence-source", "domain-relationship", "verification"],
                ["search"],
            ),
        ],
    )
    config = tmp_path / "tapio-knowledge.json"
    config.write_text(
        json.dumps(
            {
                "caller": "tapio",
                "store_root": str(store),
                "memory_root": str(memory),
                "index_path": str(tmp_path / "derived" / "index.db"),
                "tapio_operations": ["search"],
                "tapio_domains": ["electricity"],
            }
        )
    )
    return SimpleNamespace(root=root, store=store, memory=memory, config=config, selftest=selftest)


@KNOWLEDGE
def test_session_with_documentary_evidence(env, tmp_path):
    registry = registry_with_tools(tmp_path)
    model = ScriptedModel(
        [
            call("knowledge_search", query="sähkösopimus", domains=["electricity"]),
            finish("tariff found", ["E0"]),
        ]
    )
    with LocalAssistantSession.open(
        registry, model, config_path=str(env.config), repo=_REPO
    ) as session:
        result = asyncio.run(session.ask("current electricity contract?"))
    assert result["status"] == "COMPLETE"
    assert result["gaps"] == []
    assert result["citations"] == [
        {"evidence_handle": "E0", "tool": "knowledge_search", "call_index": 0}
    ]


@KNOWLEDGE
def test_revocation_during_session_blocks_and_clears(env, tmp_path):
    registry = registry_with_tools(tmp_path)
    turns = [
        call("knowledge_search", query="sähkösopimus", domains=["electricity"]),
        finish("first", ["E0"]),
        call("knowledge_search", query="sähkösopimus", domains=["electricity"]),
        finish("second", ["E0"]),
    ]
    model = ScriptedModel(turns)
    with LocalAssistantSession.open(
        registry, model, config_path=str(env.config), repo=_REPO
    ) as session:
        first = asyncio.run(session.ask("first question?"))
        assert first["status"] == "COMPLETE"
        _write_jsonl(
            env.store / "permissions" / "tapio.jsonl",
            [
                _grant(
                    env.selftest,
                    "grant-tapio-dev-001",
                    ["electricity"],
                    ["fact", "evidence-source", "domain-relationship", "verification"],
                    ["search"],
                    revoked_at=date.today().isoformat(),
                ),
            ],
        )
        with pytest.raises(PermissionError, match="KNOWLEDGE_ACCESS_DENIED"):
            asyncio.run(session.ask("second question?"))
        # Revoked context is not reusable afterwards.
        assert session.conversation == []


@KNOWLEDGE
def test_unavailable_service_is_a_named_gap(env, tmp_path, monkeypatch):
    registry = registry_with_tools(tmp_path)
    model = ScriptedModel([finish("deterministic only", [], "missing_evidence")])
    broken = tmp_path / "broken.json"
    broken.write_text("{not json")
    with LocalAssistantSession.open(
        registry, model, config_path=str(broken), repo=_REPO
    ) as session:
        result = asyncio.run(session.ask("anything?"))
    assert result["status"] == "COMPLETE"
    assert result["gaps"] == ["KNOWLEDGE_SERVICE_UNAVAILABLE"]


@KNOWLEDGE
def test_failed_construction_deregisters_knowledge_tools(env, tmp_path):
    registry = registry_with_tools(tmp_path)
    model = ScriptedModel([])
    with pytest.raises(ValueError, match="INVALID_LOCAL_REQUEST_LIMIT"):
        with LocalAssistantSession.open(
            registry, model, config_path=str(env.config), repo=_REPO, max_rounds=0
        ):
            pass
    # A failed construction must not leave stale tools bound to a closed client.
    assert "knowledge_search" not in registry.tools


@KNOWLEDGE
def test_clean_shutdown_removes_knowledge_tools(env, tmp_path):
    registry = registry_with_tools(tmp_path)
    model = ScriptedModel([])
    with LocalAssistantSession.open(
        registry, model, config_path=str(env.config), repo=_REPO
    ) as session:
        assert "knowledge_search" in registry.tools
    assert "knowledge_search" not in registry.tools
    assert session.conversation == []
