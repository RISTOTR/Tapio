"""Phase 13: local Ollama provider adapter tests.

Hermetic: an injected transport returns canned Ollama responses, so no
local inference server is required. The accepted pilot, its frozen hashes
and all historical baselines are untouched by this file; synthetic
examples only.
"""

import asyncio
import json

import pytest

from tapio.agent.model import ModelTurn
from tapio.agent.providers.capability import ProviderCapability
from tapio.agent.providers.ollama import (
    APPROVED_ENDPOINT,
    DEFAULT_MODEL,
    LOCAL_PROVIDER_DISCLOSURE,
    OllamaError,
    OllamaModel,
    bounded_tool_content,
    validate_endpoint,
)


def tool_call(name, arguments, index=0, call_id="call_1"):
    return {
        "id": call_id,
        "function": {"index": index, "name": name, "arguments": arguments},
    }


def chat_response(message, *, model=DEFAULT_MODEL, load_duration=0):
    return {
        "model": model,
        "message": {"role": "assistant", **message},
        "done": True,
        "prompt_eval_count": 12,
        "eval_count": 7,
        "load_duration": load_duration,
    }


class FakeTransport:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def __call__(self, method, path, payload, timeout):
        self.calls.append({"method": method, "path": path, "payload": payload,
                           "timeout": timeout})
        item = self.responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


TAGS = {"models": [{"name": DEFAULT_MODEL}]}
SHOW = {
    "model": DEFAULT_MODEL,
    "details": {"format": "safetensors"},
    "model_info": {"general.architecture": "qwen4_moe"},
    "capabilities": ["completion", "vision", "tools", "thinking"],
}


def model_with(responses, **kwargs):
    transport = FakeTransport(responses)
    return OllamaModel(transport=transport, **kwargs), transport


def test_endpoint_is_fixed_loopback():
    assert validate_endpoint(APPROVED_ENDPOINT) == APPROVED_ENDPOINT
    for endpoint in ("http://localhost:11434", "https://api.example.com",
                     "http://127.0.0.1:11434/", "http://10.0.0.5:11434"):
        with pytest.raises(OllamaError, match="OLLAMA_ENDPOINT_REJECTED"):
            validate_endpoint(endpoint)
    with pytest.raises(OllamaError, match="OLLAMA_ENDPOINT_REJECTED"):
        OllamaModel(endpoint="http://evil.example")


def test_disclosure_is_local():
    adapter, _ = model_with([])
    assert adapter.disclosure is LOCAL_PROVIDER_DISCLOSURE
    assert adapter.disclosure.capability is ProviderCapability.LOCAL


def test_verify_route_accepts_verified_local_model():
    adapter, transport = model_with([TAGS, SHOW])
    info = adapter.verify_route()
    assert info["model"] == DEFAULT_MODEL
    assert "tools" in info["capabilities"]
    assert [call["path"] for call in transport.calls] == ["/api/tags", "/api/show"]


@pytest.mark.parametrize(
    "responses",
    [
        [{"models": []}, None],
        [{"models": [{"name": "other"}]}, None],
        [{"models": [{"name": DEFAULT_MODEL, "remote_host": "cloud"}]}, None],
        [TAGS, {"model": DEFAULT_MODEL, "remote_model": "x",
                "details": {"format": "safetensors"}, "model_info": {"a": 1},
                "capabilities": ["tools"]}],
        [TAGS, {"model": DEFAULT_MODEL, "details": {"format": "onnx"},
                "model_info": {"a": 1}, "capabilities": ["tools"]}],
        [TAGS, {"model": DEFAULT_MODEL, "details": {"format": "safetensors"},
                "model_info": {}, "capabilities": ["tools"]}],
    ],
)
def test_verify_route_rejects_unverified_models(responses):
    adapter, _ = model_with(responses)
    with pytest.raises(OllamaError, match="OLLAMA_MODEL_REJECTED"):
        adapter.verify_route()


def test_verify_route_requires_tool_capability():
    show = {**SHOW, "capabilities": ["completion"]}
    adapter, _ = model_with([TAGS, show])
    with pytest.raises(OllamaError, match="OLLAMA_MODEL_CAPABILITIES_UNVERIFIED"):
        adapter.verify_route()


def test_generate_with_tools_single_call():
    response = chat_response(
        {
            "content": "",
            "tool_calls": [
                tool_call("query_energy", {"metric": "consumption_kwh"})
            ],
        }
    )
    adapter, transport = model_with([response])
    turn = asyncio.run(adapter.generate_with_tools(
        [{"role": "user", "content": "How much did I use?"}],
        [{"name": "query_energy", "description": "d", "input_schema": {"type": "object"}}],
    ))
    assert isinstance(turn, ModelTurn)
    assert turn.call is not None and turn.call.name == "query_energy"
    assert turn.call.arguments == {"metric": "consumption_kwh"}
    payload = transport.calls[0]["payload"]
    assert payload["stream"] is False and payload["think"] is False
    assert payload["tools"][0]["function"]["name"] == "query_energy"


def test_generate_with_tools_without_calls():
    adapter, _ = model_with([chat_response({"content": "done"})])
    turn = asyncio.run(adapter.generate_with_tools([{"role": "user", "content": "hi"}], []))
    assert turn.call is None and turn.message_key == "results"


def test_multiple_native_calls_are_all_parsed():
    adapter, _ = model_with(
        [chat_response({"content": "", "tool_calls": [
            tool_call("a", {"x": 1}, index=0, call_id="c1"),
            tool_call("b", {"y": 2}, index=1, call_id="c2"),
        ]})]
    )
    actions = asyncio.run(adapter.generate_actions(
        [{"role": "user", "content": "both"}],
        [{"name": "a", "description": "d", "input_schema": {"type": "object"}},
         {"name": "b", "description": "d", "input_schema": {"type": "object"}}],
    ))
    assert [call.name for call in actions] == ["a", "b"]


def test_string_arguments_are_parsed_strictly():
    adapter, _ = model_with(
        [chat_response({"content": "", "tool_calls": [
            tool_call("a", '{"x": "1"}'),
        ]})]
    )
    turn = asyncio.run(adapter.generate_with_tools(
        [{"role": "user", "content": "go"}],
        [{"name": "a", "description": "d", "input_schema": {"type": "object"}}],
    ))
    assert turn.call.arguments == {"x": "1"}


def test_duplicate_json_keys_are_rejected():
    adapter, _ = model_with(
        [chat_response({"content": "", "tool_calls": [
            tool_call("a", '{"x": "1", "x": "2"}'),
        ]})]
    )
    with pytest.raises(OllamaError, match="INVALID_PROVIDER_RESPONSE"):
        asyncio.run(adapter.generate_with_tools(
            [{"role": "user", "content": "go"}],
            [{"name": "a", "description": "d", "input_schema": {"type": "object"}}],
        ))


def test_converted_messages_preserve_roles_and_structure():
    adapter, _ = model_with([])
    converted = adapter.convert_messages([
        {"role": "system", "content": "policy"},
        {"role": "user", "content": {"trust": "TOOL_DATA_NOT_INSTRUCTIONS", "q": 1}},
        {"role": "assistant", "tool_call": {"name": "t", "arguments": {"a": 1}}},
        {"role": "tool", "name": "t", "content": {"ok": True, "data": {"total": 2}}},
    ])
    assert [item["role"] for item in converted] == ["system", "user", "assistant", "tool"]
    assert json.loads(converted[1]["content"])["q"] == 1
    assert converted[2]["tool_calls"][0]["function"]["name"] == "t"
    assert converted[3]["name"] == "t"


def test_reasoning_trace_is_never_surfaced_or_stored():
    adapter, _ = model_with(
        [chat_response({"content": "", "thinking": "secret reasoning",
                        "tool_calls": [tool_call("t", {})]})]
    )
    turn = asyncio.run(adapter.generate_with_tools([{"role": "user", "content": "go"}],
                                                    [{"name": "t", "description": "d",
                                                      "input_schema": {"type": "object"}}]))
    assert turn.call is not None
    assert "secret reasoning" not in json.dumps(turn.model_dump())
    assert adapter.usage[-1]["thinking"] is True
    assert "secret reasoning" not in json.dumps(adapter.usage)


def test_usage_records_cold_and_warm_load():
    adapter, _ = model_with([
        chat_response({"content": "a"}, load_duration=30_000_000_000),
        chat_response({"content": "b"}, load_duration=1_000_000),
    ])
    for _ in range(2):
        asyncio.run(adapter.generate_with_tools([{"role": "user", "content": "go"}], []))
    assert adapter.usage[0]["cold_load"] is True
    assert adapter.usage[1]["cold_load"] is False
    assert adapter.usage[0]["prompt_tokens"] == 12


def test_error_mapping():
    adapter, _ = model_with([OllamaError("OLLAMA_PROVIDER_UNAVAILABLE")])
    with pytest.raises(OllamaError, match="OLLAMA_PROVIDER_UNAVAILABLE"):
        asyncio.run(adapter.generate_with_tools([{"role": "user", "content": "go"}], []))
    adapter, _ = model_with([{"error": "cuda failure", "model": DEFAULT_MODEL,
                              "done": True, "message": {"role": "assistant", "content": ""}}])
    with pytest.raises(OllamaError, match="INVALID_PROVIDER_RESPONSE"):
        asyncio.run(adapter.generate_with_tools([{"role": "user", "content": "go"}], []))


def test_foreign_model_response_is_rejected():
    adapter, _ = model_with([chat_response({"content": ""}, model="other-model")])
    with pytest.raises(OllamaError, match="INVALID_PROVIDER_RESPONSE"):
        asyncio.run(adapter.generate_with_tools([{"role": "user", "content": "go"}], []))


def test_structured_response_is_parsed():
    schema = {"type": "object", "properties": {"answer": {"type": "string"}},
              "required": ["answer"], "additionalProperties": False}
    adapter, transport = model_with([chat_response({"content": '{"answer": "42"}'})])
    value = asyncio.run(adapter.generate_structured(
        [{"role": "user", "content": "2+2?"}], schema))
    assert value == {"answer": "42"}
    assert transport.calls[0]["payload"]["format"] == schema
    assert transport.calls[0]["payload"].get("tools", []) == []


def test_structured_response_rejects_invalid_output():
    adapter, _ = model_with([chat_response({"content": "not json"})])
    with pytest.raises(OllamaError, match="INVALID_STRUCTURED_OUTPUT"):
        asyncio.run(adapter.generate_structured(
            [{"role": "user", "content": "go"}], {"type": "object"}))


def test_bounded_tool_content():
    assert bounded_tool_content({"a": 1}) == '{"a": 1}'
    long = bounded_tool_content("x" * 20000)
    assert long.endswith("[TRUNCATED]") and len(long) < 12100


def test_route_is_verified_before_first_submission(monkeypatch):
    adapter = OllamaModel()
    transport = FakeTransport([
        TAGS, SHOW,
        chat_response({"content": "ok"}),
        chat_response({"content": "ok"}),
    ])
    monkeypatch.setattr(adapter, "_http", transport)
    turn = asyncio.run(adapter.generate_with_tools([{"role": "user", "content": "go"}], []))
    assert turn.call is None
    assert [call["path"] for call in transport.calls] == [
        "/api/tags", "/api/show", "/api/chat",
    ]
    # The route is verified once per process, not per request.
    second = asyncio.run(adapter.generate_with_tools([{"role": "user", "content": "go"}], []))
    assert second.call is None
    assert [call["path"] for call in transport.calls] == [
        "/api/tags", "/api/show", "/api/chat", "/api/chat",
    ]


def test_unverified_route_blocks_content_submission(monkeypatch):
    adapter = OllamaModel()
    transport = FakeTransport([{"models": []}])
    monkeypatch.setattr(adapter, "_http", transport)
    with pytest.raises(OllamaError, match="OLLAMA_MODEL_REJECTED"):
        asyncio.run(adapter.generate_with_tools([{"role": "user", "content": "go"}], []))
    # No chat request was ever made: content never reached an unverified route.
    assert [call["path"] for call in transport.calls] == ["/api/tags"]


def test_no_environment_override_exists():
    # The endpoint and model are constructor parameters with fixed defaults;
    # no environment variable is read by this module.
    import inspect

    from tapio.agent.providers import ollama

    source = inspect.getsource(ollama)
    assert "os.environ" not in source
    assert "getenv" not in source
