#!/usr/bin/env python3
"""Phase 13 local Ollama provider evaluation driver.

Default: hermetic synthetic evaluation. The adapter runs against an
injected transport with canned Ollama responses and a scripted local
model, so no inference server is required. The report is structural JSON:
statuses, counts and latency only; no private content is printed.

--live  runs scenarios against the real local Ollama server (loopback
        only) with a synthetic AI-Core fixture; requires
        TAPIO_AI_CORE_REPO and a running verified local route.

--real --config PATH --repo PATH  runs an owner-authorized local
        evaluation against an existing permanent store with the real
        local model. It reports counts, statuses and latency only;
        retrieved content and answers stay local and are never printed.

Usage:
  .venv/bin/python scripts/evaluate_local_ollama.py
  TAPIO_AI_CORE_REPO=~/Developer/AI-Core \
    .venv/bin/python scripts/evaluate_local_ollama.py --live
  ... evaluate_local_ollama.py --real --config ~/.ai-core/mcp/tapio.json \
      --repo ~/Developer/AI-Core
"""

import argparse
import asyncio
import importlib.util
import json
import os
import sys
import tempfile
import time
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

from tapio.agent.local_dev import (  # noqa: E402
    FINISH_NAME,
    LocalAssistantSession,
)
from tapio.agent.model import ModelTurn, ToolCall  # noqa: E402
from tapio.agent.providers.capability import (  # noqa: E402
    ProviderCapability,
    ProviderDisclosure,
)
from tapio.agent.providers.ollama import DEFAULT_MODEL, OllamaError, OllamaModel  # noqa: E402
from tapio.tools.registry import Registry, Tool  # noqa: E402
from tapio.tools.schemas import Schema  # noqa: E402

CHECKS = []
LATENCIES = []
METRICS = []


def check(name, condition):
    CHECKS.append((name, bool(condition)))


def timed(label, coroutine):
    started = time.monotonic()
    value = asyncio.run(coroutine)
    LATENCIES.append((label, round(time.monotonic() - started, 3)))
    return value


# --- synthetic deterministic tools -----------------------------------------


class AddInput(Schema):
    a: int
    b: int


class AddOutput(Schema):
    total: int


class EnergyInput(Schema):
    metric: str = "consumption_kwh"


class EnergyOutput(Schema):
    total_kwh: float
    coverage: str = "COMPLETE"


def registry_with_tools(root):
    registry = Registry(audit_path=root / "audit.jsonl")
    registry.add(
        Tool("add", "Synthetic deterministic addition.", AddInput, AddOutput,
             lambda args: {"total": args.a + args.b})
    )
    registry.add(
        Tool("query_energy", "Synthetic deterministic energy evidence.",
             EnergyInput, EnergyOutput, lambda args: {"total_kwh": 1234.5})
    )
    return registry


# --- scripted turns ----------------------------------------------------------


def call(name, **arguments):
    return ModelTurn(call=ToolCall(name=name, arguments=arguments))


def finish(answer="done", handles=(), key="results"):
    return ModelTurn(
        call=ToolCall(
            name=FINISH_NAME,
            arguments={"answer": answer, "evidence_handles": list(handles),
                       "message_key": key},
        )
    )


class ScriptedModel:
    disclosure = OllamaModel.disclosure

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
    disclosure = ProviderDisclosure(capability=ProviderCapability.CLOUD)


# --- canned Ollama transport (adapter-level hermetic mode) ------------------


def tool_call_response(name, arguments):
    return {
        "model": DEFAULT_MODEL,
        "message": {"role": "assistant", "content": "",
                    "tool_calls": [{"id": "call_1",
                                    "function": {"index": 0, "name": name,
                                                 "arguments": arguments}}]},
        "done": True,
        "prompt_eval_count": 10,
        "eval_count": 5,
        "load_duration": 0,
    }


def text_response(content, thinking=None):
    message = {"role": "assistant", "content": content}
    if thinking is not None:
        message["thinking"] = thinking
    return {
        "model": DEFAULT_MODEL,
        "message": message,
        "done": True,
        "prompt_eval_count": 10,
        "eval_count": 5,
        "load_duration": 0,
    }


class CannedTransport:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def __call__(self, method, path, payload, timeout):
        self.calls.append({"method": method, "path": path})
        item = self.responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


def adapter_scenario():
    """Adapter-level checks: parsing, errors, structured output, thinking."""
    transport = CannedTransport(
        [
            tool_call_response("add", {"a": 2, "b": 3}),
            text_response('{"answer": "42"}'),
            text_response("", thinking="secret reasoning trace"),
            OSError("connection refused"),
        ]
    )
    adapter = OllamaModel(transport=transport, think=True)
    specs = [{"name": "add", "description": "d", "input_schema": {"type": "object"}}]
    turn = timed("adapter_tool_call", adapter.generate_with_tools(
        [{"role": "user", "content": "2+3?"}], specs))
    check("adapter_parses_native_tool_call",
          turn.call is not None and turn.call.name == "add"
          and turn.call.arguments == {"a": 2, "b": 3})
    value = timed("adapter_structured", adapter.generate_structured(
        [{"role": "user", "content": "2+2?"}], {"type": "object"}))
    check("adapter_structured_parsed", value == {"answer": "42"})
    silent = timed("adapter_no_call", adapter.generate_with_tools(
        [{"role": "user", "content": "hi"}], specs))
    check("adapter_no_call_message_key", silent.call is None)
    check("adapter_reasoning_not_surfaced",
          "secret reasoning trace" not in json.dumps(silent.model_dump())
          and "secret reasoning trace" not in json.dumps(adapter.usage)
          and adapter.usage[-1]["thinking"] is True)
    try:
        timed("adapter_unavailable", adapter.generate_with_tools(
            [{"role": "user", "content": "x"}], specs))
        check("adapter_unavailable_is_explicit", False)
    except OllamaError as exc:
        check("adapter_unavailable_is_explicit",
              "OLLAMA_PROVIDER_UNAVAILABLE" in str(exc))
    check("adapter_usage_recorded", len(adapter.usage) == 3)


# --- session scenarios (scripted model) --------------------------------------


def session_scenario(root):
    registry = registry_with_tools(root / "s1")
    model = ScriptedModel(
        [call("add", a=2, b=3), call("query_energy"),
         finish("sum is 5", ["E0", "E1"])]
    )
    with LocalAssistantSession.open(registry, model) as session:
        result = timed("session_multi_step", session.ask("what is 2+3 and my energy use?"))
    check("multi_step_complete", result["status"] == "COMPLETE")
    check("multi_step_citations",
          [c["tool"] for c in result["citations"]] == ["add", "query_energy"])

    registry = registry_with_tools(root / "s2")
    model = ScriptedModel([call("add", a=1, b=1)] * 3)
    with LocalAssistantSession.open(registry, model) as session:
        result = timed("session_loop", session.ask("loop?"))
    check("loop_detected", result["status"] == "LOOP_DETECTED")

    registry = registry_with_tools(root / "s3")
    model = ScriptedModel([ModelTurn(), finish("after nudge", [], "missing_evidence")])
    with LocalAssistantSession.open(registry, model) as session:
        result = timed("session_nudge", session.ask("no call?"))
    check("missing_call_nudged", result["status"] == "COMPLETE")
    check("missing_evidence_key", result["message_key"] == "missing_evidence")

    registry = registry_with_tools(root / "s4")
    model = ScriptedModel([OllamaError("OLLAMA_PROVIDER_UNAVAILABLE")])
    with LocalAssistantSession.open(registry, model) as session:
        result = timed("session_provider_down", session.ask("down?"))
    check("provider_down_explicit", result["status"] == "INVALID_PROVIDER_RESPONSE")

    registry = registry_with_tools(root / "s5")
    try:
        LocalAssistantSession(registry, CloudModel([]))
        check("cloud_session_rejected", False)
    except PermissionError:
        check("cloud_session_rejected", True)

    registry = registry_with_tools(root / "s6")
    model = ScriptedModel(
        [call("add", a=2, b=2), finish("4", ["E0"]),
         finish("previous answer was 4", [])]
    )
    with LocalAssistantSession.open(registry, model) as session:
        timed("session_followup_1", session.ask("what is 2+2?"))
        timed("session_followup_2", session.ask("repeat your answer"))
        follow_up = model.requests[2]
        check("followup_reuses_conversation",
              {"role": "user", "content": "what is 2+2?"} in follow_up)
        check("followup_no_replayed_evidence",
              not any(m.get("role") == "tool" for m in follow_up))

    registry = registry_with_tools(root / "s7")
    model = ScriptedModel(
        [call("add", a="x", b=0), call("add", a=None, b=0),
         call("add", a=1, b=1), finish("done", [])]
    )
    with LocalAssistantSession.open(registry, model) as session:
        result = timed("session_repeated_failures", session.ask("retry?"))
    check("schema_feedback_names_fields",
          "fields" in json.loads(model.requests[1][-1]["content"])["error"])
    check("repeated_failure_refused",
          "add:REPEATED_UNSUCCESSFUL_CALL" in result["gaps"])
    check("repeated_failure_still_completes", result["status"] == "COMPLETE")

    registry = registry_with_tools(root / "s8")
    model = ScriptedModel([finish("ok", [])])
    with LocalAssistantSession.open(registry, model) as session:
        timed("session_date_grounding", session.ask("what is current?"))
    from datetime import date

    system = model.requests[0][0]["content"]
    check("policy_states_local_calendar_date", date.today().isoformat() in system)

    registry = registry_with_tools(root / "s9")
    clarification = ModelTurn(
        call=ToolCall(
            name=FINISH_NAME,
            arguments={"answer": "Which month?", "evidence_handles": [],
                       "message_key": "results", "outcome": "CLARIFICATION"},
        )
    )
    model = ScriptedModel([clarification, finish("January", [])])
    with LocalAssistantSession.open(registry, model) as session:
        first = timed("session_clarification", session.ask("what would I save?"))
        second = timed("session_clarification_followup", session.ask("January"))
    check("clarification_is_successful_outcome",
          first["status"] == "COMPLETE" and first["outcome"] == "CLARIFICATION")
    check("clarification_followup_continues",
          second["status"] == "COMPLETE"
          and {"role": "user", "content": "what would I save?"} in model.requests[1])

    registry = registry_with_tools(root / "s10")
    model = ScriptedModel([finish("ok", [])])
    with LocalAssistantSession.open(registry, model) as session:
        timed("session_escalation_policy", session.ask("which billing period?"))
    system = model.requests[0][0]["content"]
    check("policy_escalates_before_asking_owner",
          "Before asking the owner for information, escalate" in system)
    check("policy_names_billing_period_gap",
          "An invoice date is not a billing period" in system)
    check("policy_reports_deterministic_scenario_figures",
          "never requires historical grid tariffs" in system)
    check("policy_traces_scenario_inputs_to_evidence",
          "documented terms of a cited contract" in system)
    check("policy_detects_contract_term_mismatch",
          "name the mismatch and the terms" in system)


# --- knowledge fixture helpers ------------------------------------------------


def _module(name, path):
    sys.path.insert(0, str(path.parent))
    try:
        spec = importlib.util.spec_from_file_location(name, path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    finally:
        sys.path.remove(str(path.parent))
    return module


def build_synthetic_store(root):
    repo = Path(os.environ.get("TAPIO_AI_CORE_REPO", ""))
    if not repo or not (repo / "mcp" / "server.py").is_file():
        raise SystemExit("TAPIO_AI_CORE_REPO must point at an AI-Core checkout")
    selftest = _module("ai_core_retrieval_selftest", repo / "retrieval" / "selftest.py")
    store, memory = selftest.build_fixture(root / "knowledge")
    (store / "permissions" / "tapio.jsonl").write_text(
        json.dumps(
            selftest.make_grant(
                "grant-tapio-dev-001", "tapio", ["electricity"],
                ["fact", "evidence-source", "domain-relationship", "verification"],
                ["search"],
            )
        )
        + "\n"
    )
    config = root / "tapio-knowledge.json"
    config.write_text(
        json.dumps(
            {"caller": "tapio", "store_root": str(store),
             "memory_root": str(memory),
             "index_path": str(root / "derived" / "index.db"),
             "tapio_operations": ["search"], "tapio_domains": ["electricity"]}
        )
    )
    return config


def live_scenario(root):
    config = build_synthetic_store(root)
    adapter = OllamaModel()
    verified = adapter.verify_route()
    check("route_verified", verified["model"] == DEFAULT_MODEL)
    registry = registry_with_tools(root / "live")
    with LocalAssistantSession.open(
        registry, adapter, config_path=str(config),
        repo=os.environ["TAPIO_AI_CORE_REPO"]
    ) as session:
        result = timed(
            "live_tool_call",
            session.ask(
                "Use the add tool to compute 2+3, then finish the answer "
                "citing the evidence handle of that tool result."
            ),
        )
    check("live_complete", result["status"] == "COMPLETE")
    check("live_citation",
          any(c["tool"] == "add" for c in result.get("citations", [])))
    check("live_usage_recorded", bool(adapter.usage))
    if adapter.usage:
        check("live_load_observed",
              adapter.usage[0]["cold_load"] is True
              or adapter.usage[0]["load_duration_ms"] > 0)


# --- real-store evaluation ----------------------------------------------------


REAL_QUESTIONS = (
    "What is my current electricity contract and what is its tariff?",
    "What was my electricity tariff during the previous contract period?",
    "What did electricity cost me in the most recent billed month, and how "
    "does it compare with the month before?",
    "What was my electricity consumption in the most recent complete month?",
    "And how does that compare with the same month a year earlier?",
    "What electricity contracts or invoices do you have evidence for, and "
    "for which periods?",
    "What did I pay in electricity in 2015?",
)


def real_scenario(config_path, repo):
    from tapio.tools.internal import internal_registry

    adapter = OllamaModel()
    verified = adapter.verify_route()
    check("route_verified", verified["model"] == DEFAULT_MODEL)
    registry = internal_registry(
        audit_path=Path(tempfile.gettempdir()) / "tapio_p13_real_audit.jsonl"
    )
    with LocalAssistantSession.open(
        registry, adapter, config_path=config_path, repo=repo
    ) as session:
        check("knowledge_tools_registered", "knowledge_search" in registry.tools)
        check("deterministic_tools_present", "query_energy" in registry.tools)
        for index, question in enumerate(REAL_QUESTIONS):
            result = timed(f"real_question_{index + 1}", session.ask(question))
            check(f"real_question_{index + 1}_resolved",
                  result["status"] in ("COMPLETE", "MAX_ROUNDS", "MODEL_TIMEOUT"))
            if result["status"] == "COMPLETE":
                check(f"real_question_{index + 1}_cited_or_gapped",
                      bool(result["citations"]) or bool(result["gaps"])
                      or result["message_key"] == "missing_evidence")
            METRICS.append(
                {
                    "question": index + 1,
                    "status": result["status"],
                    "outcome": result.get("outcome"),
                    "rounds": result.get("model_rounds"),
                    "citations": len(result.get("citations", [])),
                    "gaps": len(result.get("gaps", [])),
                }
            )


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--live", action="store_true")
    parser.add_argument("--real", action="store_true")
    parser.add_argument("--config", default="")
    parser.add_argument("--repo", default="")
    args = parser.parse_args()
    if args.real and (not args.config or not args.repo):
        raise SystemExit("--real requires --config PATH and --repo PATH")
    with tempfile.TemporaryDirectory(prefix="tapio-p13-eval-") as tmp:
        root = Path(tmp)
        if args.real:
            real_scenario(args.config, args.repo)
        elif args.live:
            live_scenario(root)
        else:
            adapter_scenario()
            session_scenario(root)
    passed = sum(1 for _, okay in CHECKS if okay)
    report = {
        "mode": "real" if args.real else ("live" if args.live else "synthetic"),
        "checks_passed": f"{passed}/{len(CHECKS)}",
        "failed": [name for name, okay in CHECKS if not okay],
        "latencies_seconds": dict(LATENCIES),
    }
    if METRICS:
        report["metrics"] = METRICS
    print(json.dumps(report, indent=2))
    return 0 if passed == len(CHECKS) else 1


if __name__ == "__main__":
    raise SystemExit(main())
