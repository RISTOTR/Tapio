"""Local Ollama provider adapter. Loopback-only, verified, no cloud fallback.

Reuses the proven local-inference discipline from AI-Core: a fixed approved
loopback endpoint, the served model verified against the running server
before any content is submitted, and fail-closed behavior when the route is
unavailable or unverified. There is no remote endpoint, no environment
override and no fallback path in this module.

Provider discipline:

- Reasoning traces are never returned as answers, never stored in
  conversation history and never persisted; only sanitized metrics
  (latency, token counts, load duration, thinking flag) are recorded.
- Errors carry explicit codes and never response bodies, prompts or
  private content.
- The adapter is stateless per request; conversation history is owned by
  the caller (the versioned development session).
"""

import asyncio
import json
import time
import urllib.error
import urllib.request
from copy import deepcopy

from tapio.agent.model import ModelTurn, ToolCall
from tapio.agent.providers.capability import ProviderCapability, ProviderDisclosure
from tapio.agent.providers.final_contract import unique_json_object

APPROVED_ENDPOINT = "http://127.0.0.1:11434"
DEFAULT_MODEL = "qwen4:35b-a3b"

# One shared frozen disclosure instance: callers bind identity, not a copy.
LOCAL_PROVIDER_DISCLOSURE = ProviderDisclosure(capability=ProviderCapability.LOCAL)

MAX_TOOL_RESULT_CHARS = 12000
VERIFY_TIMEOUT = 10
LOCAL_FORMATS = frozenset({"gguf", "safetensors"})


class OllamaError(ValueError):
    """Explicit provider failure. Carries a safe code, never a body."""


def validate_endpoint(endpoint):
    """Only the approved loopback route is ever accepted."""
    if endpoint != APPROVED_ENDPOINT:
        raise OllamaError("OLLAMA_ENDPOINT_REJECTED")
    return endpoint


def bounded_tool_content(content):
    """Bound one tool result before it enters a model request."""
    text = content if isinstance(content, str) else json.dumps(content)
    if len(text) > MAX_TOOL_RESULT_CHARS:
        text = text[:MAX_TOOL_RESULT_CHARS] + "\n[TRUNCATED]"
    return text


class OllamaModel:
    """Local inference behind the provider-neutral AgentModel protocol."""

    disclosure = LOCAL_PROVIDER_DISCLOSURE

    def __init__(
        self,
        model=DEFAULT_MODEL,
        *,
        endpoint=APPROVED_ENDPOINT,
        transport=None,
        num_ctx=32768,
        temperature=0.0,
        num_predict=2048,
        think=False,
        keep_alive="10m",
        timeout=180.0,
    ):
        self.endpoint = validate_endpoint(endpoint)
        if not isinstance(model, str) or not model.strip():
            raise OllamaError("OLLAMA_MODEL_REJECTED")
        self.model = model.strip()
        if not isinstance(num_ctx, int) or not 1024 <= num_ctx <= 262144:
            raise OllamaError("OLLAMA_CONTEXT_REJECTED")
        if not isinstance(timeout, (int, float)) or not 1 <= timeout <= 600:
            raise OllamaError("OLLAMA_TIMEOUT_REJECTED")
        self.transport = transport
        self._route_verified = False
        self.num_ctx = num_ctx
        self.temperature = temperature
        self.num_predict = num_predict
        self.think = bool(think)
        self.keep_alive = keep_alive
        self.timeout = float(timeout)
        self.usage = []

    # -- transport ---------------------------------------------------------

    def _http(self, method, path, payload, timeout):
        data = None if payload is None else json.dumps(payload).encode()
        request = urllib.request.Request(
            self.endpoint + path,
            data=data,
            headers={"Content-Type": "application/json"},
            method=method,
        )
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                return json.loads(response.read())
        except urllib.error.HTTPError as exc:
            # Never retain response bodies, headers or request objects.
            raise OllamaError(f"OLLAMA_PROVIDER_HTTP_{exc.code}") from None
        except TimeoutError:
            raise OllamaError("OLLAMA_REQUEST_TIMEOUT") from None
        except (urllib.error.URLError, OSError):
            raise OllamaError("OLLAMA_PROVIDER_UNAVAILABLE") from None

    def _handler(self):
        return self.transport or self._http

    def verify_route(self):
        """Confirm the running loopback server serves the local model.

        Returns sanitized capability information; raises OllamaError when
        the route is unverified. Fails closed; there is no cloud fallback.
        An injected transport (hermetic tests) bypasses verification.
        """
        listing = self._handler()("GET", "/api/tags", None, VERIFY_TIMEOUT)
        models = listing.get("models") if isinstance(listing, dict) else None
        entry = next(
            (
                item
                for item in models or []
                if isinstance(item, dict) and item.get("name") == self.model
            ),
            None,
        )
        if entry is None or entry.get("remote_host") or entry.get("remote_model"):
            raise OllamaError("OLLAMA_MODEL_REJECTED")
        info = self._handler()("POST", "/api/show", {"model": self.model}, VERIFY_TIMEOUT)
        details = info.get("details") if isinstance(info, dict) else None
        if (
            not isinstance(details, dict)
            or info.get("remote_host")
            or info.get("remote_model")
            or details.get("format") not in LOCAL_FORMATS
            or not info.get("model_info")
        ):
            raise OllamaError("OLLAMA_MODEL_REJECTED")
        capabilities = info.get("capabilities")
        if not isinstance(capabilities, list) or "tools" not in capabilities:
            raise OllamaError("OLLAMA_MODEL_CAPABILITIES_UNVERIFIED")
        return {
            "model": self.model,
            "capabilities": sorted(str(item) for item in capabilities),
            "format": details.get("format"),
            "endpoint": self.endpoint,
        }

    # -- conversion --------------------------------------------------------

    @staticmethod
    def convert_messages(messages):
        """Tapio conversation shape -> Ollama chat messages. No content is
        reinterpreted; structured content becomes a JSON data string."""
        converted = []
        call_index = 0
        for message in messages:
            role = message.get("role") if isinstance(message, dict) else None
            if role not in ("system", "user", "assistant", "tool"):
                raise OllamaError("INVALID_CONVERSATION_MESSAGE")
            content = message.get("content")
            if not isinstance(content, str):
                content = json.dumps(content)
            if role == "assistant" and "tool_call" in message:
                call = message["tool_call"]
                name = call.get("name") if isinstance(call, dict) else None
                arguments = call.get("arguments") if isinstance(call, dict) else None
                if not isinstance(name, str) or not name or not isinstance(arguments, dict):
                    raise OllamaError("INVALID_CONVERSATION_MESSAGE")
                converted.append(
                    {
                        "role": "assistant",
                        "content": "",
                        "tool_calls": [
                            {
                                "id": f"tapio_call_{call_index}",
                                "function": {
                                    "index": 0,
                                    "name": name,
                                    "arguments": deepcopy(arguments),
                                },
                            }
                        ],
                    }
                )
                call_index += 1
                continue
            item = {"role": role, "content": content}
            if role == "tool":
                name = message.get("name")
                if not isinstance(name, str) or not name:
                    raise OllamaError("INVALID_CONVERSATION_MESSAGE")
                item["name"] = name
            converted.append(item)
        return converted

    @staticmethod
    def convert_tools(tools):
        functions = []
        for tool in tools or []:
            name = tool.get("name")
            description = tool.get("description")
            parameters = tool.get("input_schema")
            if (
                not isinstance(name, str)
                or not name
                or not isinstance(description, str)
                or not isinstance(parameters, dict)
            ):
                raise OllamaError("INVALID_TOOL_SPECIFICATION")
            functions.append(
                {
                    "type": "function",
                    "function": {
                        "name": name,
                        "description": description,
                        "parameters": parameters,
                    },
                }
            )
        return functions

    @staticmethod
    def parse_tool_calls(message):
        calls = message.get("tool_calls")
        if calls is None:
            return []
        if not isinstance(calls, list):
            raise OllamaError("INVALID_PROVIDER_RESPONSE")
        parsed = []
        for call in calls:
            function = call.get("function") if isinstance(call, dict) else None
            name = function.get("name") if isinstance(function, dict) else None
            arguments = function.get("arguments") if isinstance(function, dict) else None
            if not isinstance(name, str) or not name:
                raise OllamaError("INVALID_PROVIDER_RESPONSE")
            if isinstance(arguments, str):
                try:
                    arguments = json.loads(arguments, object_pairs_hook=unique_json_object)
                except ValueError:
                    raise OllamaError("INVALID_PROVIDER_RESPONSE") from None
            if not isinstance(arguments, dict):
                raise OllamaError("INVALID_PROVIDER_RESPONSE")
            parsed.append(ToolCall(name=name, arguments=arguments))
        return parsed

    # -- requests ----------------------------------------------------------

    def _chat(self, messages, functions, *, tool_choice=None, format=None, num_predict=None):
        payload = {
            "model": self.model,
            "messages": messages,
            "stream": False,
            "think": self.think,
            "keep_alive": self.keep_alive,
            "options": {
                "temperature": self.temperature,
                "num_ctx": self.num_ctx,
                "num_predict": self.num_predict if num_predict is None else num_predict,
            },
        }
        if functions:
            payload["tools"] = functions
        if tool_choice is not None:
            payload["tool_choice"] = tool_choice
        if format is not None:
            payload["format"] = format
        if self.transport is None and not self._route_verified:
            # Fail closed: no content is ever submitted before the running
            # local server is verified to serve the approved model.
            self.verify_route()
            self._route_verified = True
        started = time.monotonic()
        try:
            response = self._handler()("POST", "/api/chat", payload, self.timeout)
        except OllamaError:
            raise
        except (OSError, TimeoutError):
            raise OllamaError("OLLAMA_PROVIDER_UNAVAILABLE") from None
        if not isinstance(response, dict) or response.get("model") != self.model:
            raise OllamaError("INVALID_PROVIDER_RESPONSE")
        if response.get("done") is not True or response.get("error"):
            raise OllamaError("INVALID_PROVIDER_RESPONSE")
        message = response.get("message")
        if not isinstance(message, dict):
            raise OllamaError("INVALID_PROVIDER_RESPONSE")
        # The thinking field is counted, never surfaced, stored or persisted.
        self.usage.append(
            {
                "latency_seconds": round(time.monotonic() - started, 3),
                "prompt_tokens": response.get("prompt_eval_count"),
                "completion_tokens": response.get("eval_count"),
                "load_duration_ms": round((response.get("load_duration") or 0) / 1_000_000, 1),
                "cold_load": (response.get("load_duration") or 0) > 1_000_000_000,
                "thinking": bool(message.get("thinking")),
                "model": self.model,
            }
        )
        return message

    async def generate_with_tools(self, messages, tools):
        functions = self.convert_tools(tools)
        payload_messages = self.convert_messages(messages)
        message = await asyncio.to_thread(self._chat, payload_messages, functions)
        calls = self.parse_tool_calls(message)
        if not calls:
            return ModelTurn(message_key="results")
        # The AgentModel protocol carries one action per turn; the first
        # native call is deterministic. Additional calls stay available via
        # generate_actions for callers that may use them.
        return ModelTurn(call=calls[0])

    async def generate_actions(self, messages, tools):
        """All native tool calls from one turn, in provider order."""
        functions = self.convert_tools(tools)
        payload_messages = self.convert_messages(messages)
        message = await asyncio.to_thread(self._chat, payload_messages, functions)
        return self.parse_tool_calls(message)

    async def generate_structured(self, messages, schema, *, num_predict=None):
        """One structured response constrained by a JSON schema."""
        if not isinstance(schema, dict):
            raise OllamaError("INVALID_STRUCTURED_REQUEST")
        payload_messages = self.convert_messages(messages)
        message = await asyncio.to_thread(
            self._chat, payload_messages, [], format=schema, num_predict=num_predict
        )
        content = message.get("content")
        if not isinstance(content, str):
            raise OllamaError("INVALID_PROVIDER_RESPONSE")
        try:
            value = json.loads(content, object_pairs_hook=unique_json_object)
        except ValueError:
            raise OllamaError("INVALID_STRUCTURED_OUTPUT") from None
        if not isinstance(value, dict):
            raise OllamaError("INVALID_STRUCTURED_OUTPUT")
        return value
