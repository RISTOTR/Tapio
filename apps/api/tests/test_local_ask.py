"""Graphical local Ask integration tests.

Hermetic core: a scripted local model and synthetic deterministic tools;
no inference server and no database required. The accepted OpenAI pilot
path and its frozen hashes are untouched by this file; synthetic examples
only.
"""

import asyncio
import json

import pytest
from fastapi.testclient import TestClient
from test_local_dev_session import CloudModel, ScriptedModel, call, finish, registry_with_tools

from tapio.agent.providers.ollama import LOCAL_PROVIDER_DISCLOSURE, OllamaError
from tapio.pilot import api, local_ask


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    # Hermetic sessions must never inherit an ambient trusted configuration.
    monkeypatch.delenv("TAPIO_AI_CORE_MCP_CONFIG", raising=False)
    monkeypatch.delenv("TAPIO_AI_CORE_REPO", raising=False)


def service(tmp_path, turns):
    return local_ask.LocalAskService(
        model=ScriptedModel(turns), registry=registry_with_tools(tmp_path)
    )


def test_ask_maps_answer_evidence_and_session(tmp_path):
    svc = service(tmp_path, [call("add", a=2, b=3), finish("sum is 5", ["E0"])])
    result = asyncio.run(svc.ask("what is 2+3?"))
    assert result["status"] == "COMPLETE"
    assert result["answer"] == "sum is 5"
    assert result["outcome"] == "ANSWERED"
    assert result["evidence"] == [
        {"evidence_handle": "E0", "tool": "add", "call_index": 0}
    ]
    assert result["gaps"] == ["KNOWLEDGE_NOT_CONFIGURED"]
    assert result["rounds"] == 2
    assert result["session"]["id"]
    assert result["session"]["latency_seconds"] >= 0
    assert set(result) == {
        "status",
        "answer",
        "outcome",
        "evidence",
        "gaps",
        "rounds",
        "session",
    }


def test_follow_up_keeps_conversation_and_new_conversation_clears_it(tmp_path):
    svc = service(
        tmp_path,
        [
            call("add", a=1, b=1),
            finish("2", ["E0"]),
            finish("repeated", []),
            finish("fresh", []),
        ],
    )
    asyncio.run(svc.ask("what is 1+1?"))
    second = asyncio.run(svc.ask("repeat your answer"))
    assert second["status"] == "COMPLETE"
    follow_up = svc._model.requests[2]
    assert {"role": "user", "content": "what is 1+1?"} in follow_up
    assert svc.new_conversation() == {"cleared": True, "active": True}
    third = asyncio.run(svc.ask("a new subject"))
    assert third["status"] == "COMPLETE"
    fresh = svc._model.requests[3]
    assert not any(m.get("content") == "what is 1+1?" for m in fresh)


class BlockingModel:
    """Blocks the first turn until cancelled; then answers normally."""

    disclosure = LOCAL_PROVIDER_DISCLOSURE

    def __init__(self):
        self.started = asyncio.Event()
        self.requests = []
        self.calls = 0

    async def generate_with_tools(self, messages, tools):
        self.calls += 1
        self.requests.append(json.loads(json.dumps(messages, default=str)))
        if self.calls == 1:
            self.started.set()
            await asyncio.sleep(30)
        return finish("5", [])


def test_cancelled_turn_preserves_subject_for_follow_up(tmp_path):
    model = BlockingModel()
    svc = local_ask.LocalAskService(model=model, registry=registry_with_tools(tmp_path))

    async def run():
        task = asyncio.create_task(svc.ask("what is the tariff?"))
        await asyncio.wait_for(model.started.wait(), timeout=5)
        assert svc.cancel() == {"cancelled": True}
        return await asyncio.wait_for(task, timeout=5)

    result = asyncio.run(run())
    assert result["status"] == "CANCELLED"
    assert result["answer"] == ""
    assert svc.cancel() == {"cancelled": False}
    follow_up = asyncio.run(svc.ask("repeat your answer"))
    assert follow_up["status"] == "COMPLETE"
    second = model.requests[-1]
    assert {"role": "user", "content": "what is the tariff?"} in second


class UnavailableModel:
    disclosure = LOCAL_PROVIDER_DISCLOSURE

    def verify_route(self):
        raise OllamaError("OLLAMA_PROVIDER_UNAVAILABLE")

    async def generate_with_tools(self, messages, tools):
        raise AssertionError("must not be reached")


def test_status_reports_route_and_knowledge_without_content(tmp_path):
    svc = local_ask.LocalAskService(
        model=UnavailableModel(), registry=registry_with_tools(tmp_path)
    )
    status = asyncio.run(svc.status())
    assert status["provider"] == "local"
    assert status["route"] == {
        "available": False,
        "detail": "OLLAMA_PROVIDER_UNAVAILABLE",
    }
    assert status["knowledge"]["configured"] is False
    assert status["session"] == {"active": False, "conversation_turns": 0}


def test_injected_provider_status_is_available(tmp_path):
    svc = service(tmp_path, [finish("ok", [])])
    status = asyncio.run(svc.status())
    assert status["route"]["available"] is True
    assert status["route"]["detail"] == "INJECTED_PROVIDER"


def test_local_endpoints_are_gated_by_pilot_mode():
    # Without TAPIO_PILOT_MODE every route stays disabled.
    response = TestClient(api.app).post("/pilot/local/ask", json={"question": "hello"})
    assert response.status_code == 503
    assert response.json()["detail"] == "Pilot mode is disabled."


def test_http_status_ask_reset_and_cancel(tmp_path, monkeypatch):
    monkeypatch.setenv("TAPIO_PILOT_MODE", "true")
    svc = service(tmp_path, [call("add", a=2, b=3), finish("sum is 5", ["E0"])])
    monkeypatch.setattr(local_ask, "_SERVICE", svc)
    client = TestClient(api.app)
    status = client.get("/pilot/local/status")
    assert status.status_code == 200
    assert status.json()["route"]["available"] is True
    asked = client.post("/pilot/local/ask", json={"question": "what is 2+3?"})
    assert asked.status_code == 200
    data = asked.json()
    assert data["provider"] == "local"
    assert data["status"] == "COMPLETE"
    assert data["answer"] == "sum is 5"
    assert data["evidence"][0]["tool"] == "add"
    assert client.post("/pilot/local/new").json() == {"cleared": True, "active": True}
    assert client.post("/pilot/local/cancel").json() == {"cancelled": False}


def test_cloud_model_is_refused(tmp_path, monkeypatch):
    monkeypatch.setenv("TAPIO_PILOT_MODE", "true")
    svc = local_ask.LocalAskService(
        model=CloudModel([finish("hi", [])]), registry=registry_with_tools(tmp_path)
    )
    monkeypatch.setattr(local_ask, "_SERVICE", svc)
    response = TestClient(api.app).post("/pilot/local/ask", json={"question": "hello"})
    assert response.status_code == 403


def test_blank_question_is_rejected(tmp_path, monkeypatch):
    monkeypatch.setenv("TAPIO_PILOT_MODE", "true")
    svc = service(tmp_path, [finish("x", [])])
    monkeypatch.setattr(local_ask, "_SERVICE", svc)
    response = TestClient(api.app).post("/pilot/local/ask", json={"question": "   "})
    assert response.status_code == 422


def test_ask_page_offers_provider_choice_and_keeps_accepted_path(monkeypatch):
    monkeypatch.setenv("TAPIO_PILOT_MODE", "true")
    html = TestClient(api.app).get("/app/ask").text
    assert 'id="provider-local"' in html
    assert 'id="provider-openai"' in html
    assert 'id="cancel-ask"' in html
    assert "/pilot/local/ask" in html
    # The accepted engine path is unchanged.
    assert "/pilot/ask" in html
