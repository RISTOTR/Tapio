"""Graphical local Ask: the versioned LOCAL_DEV_V1 session behind the pilot API.

Additive and versioned. The accepted OpenAI pilot path, its frozen hashes
and all historical baselines never load this module. The service reuses
the proven local boundaries unchanged: a verified loopback Ollama route,
Tapio's deterministic registry tools, and the optional AI-Core knowledge
boundary gathered through the shared EvidenceLedger.

Privacy: the service is exposed only to loopback pilot clients. It never
persists conversations, tool arguments or reasoning traces; status output
never carries question or answer content. Provider switching is enforced
at both boundaries: switching discards the local conversation, and the
accepted engine path never reads this session.
"""

import asyncio
import re
import tempfile
import time
from contextlib import ExitStack
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from pydantic import Field

from tapio.agent.local_dev import LocalAssistantSession
from tapio.agent.providers.ollama import DEFAULT_MODEL, OllamaError, OllamaModel
from tapio.tools.schemas import Schema

SAFE_CODE = re.compile(r"[A-Z][A-Z0-9_]{2,63}")


class LocalAskRequest(Schema):
    question: str = Field(min_length=1, max_length=7600)


class LocalEvidence(Schema):
    evidence_handle: str
    tool: str
    call_index: int


class LocalSessionInfo(Schema):
    id: str
    timestamp: str
    rounds: int
    latency_seconds: float


class LocalAskResponse(Schema):
    provider: str = "local"
    status: str
    answer: str = ""
    outcome: str | None = None
    evidence: list[LocalEvidence] = Field(default_factory=list)
    gaps: list[str] = Field(default_factory=list)
    rounds: int = 0
    session: LocalSessionInfo


class LocalAskService:
    """One long-lived local development session behind the pilot API."""

    def __init__(self, *, model=None, registry=None, config_path=None, repo=None):
        self._model = model
        self._registry = registry
        self._config_path = config_path
        self._repo = repo
        self._stack = None
        self._session = None
        self._task = None

    def _ensure(self):
        if self._session is not None:
            return self._session
        from tapio.tools.internal import internal_registry

        registry = (
            self._registry
            if self._registry is not None
            else internal_registry(
                audit_path=Path(tempfile.gettempdir()) / "tapio_pilot_local_audit.jsonl"
            )
        )
        # Reasoning is enabled for the development session: the local model
        # converges more reliably on correct tool use with thinking on. This
        # is a development-only setting and does not change the accepted
        # operational pilot configuration.
        model = self._model if self._model is not None else OllamaModel(think=True)
        stack = ExitStack()
        try:
            session = stack.enter_context(
                LocalAssistantSession.open(
                    registry, model, config_path=self._config_path, repo=self._repo
                )
            )
        except Exception:
            stack.close()
            raise
        self._stack = stack
        self._session = session
        return session

    async def status(self):
        """Provider, route and knowledge state; never question content."""
        model = self._model if self._model is not None else OllamaModel()
        route = {"available": False, "detail": "LOCAL_ROUTE_NOT_VERIFIED"}
        verify = getattr(model, "verify_route", None)
        if verify is None:
            route = {"available": True, "detail": "INJECTED_PROVIDER"}
        else:
            try:
                info = await asyncio.to_thread(verify)
                route = {"available": True, "model": info.get("model"), "detail": "VERIFIED"}
            except OllamaError as exc:
                code = str(exc)
                route = {
                    "available": False,
                    "detail": code if SAFE_CODE.fullmatch(code) else "LOCAL_ROUTE_NOT_VERIFIED",
                }
            except Exception:
                route = {"available": False, "detail": "LOCAL_ROUTE_NOT_VERIFIED"}
        knowledge = {"configured": False}
        try:
            from tapio.tools.knowledge import knowledge_settings

            knowledge["configured"] = (
                knowledge_settings(self._config_path, self._repo) is not None
            )
        except Exception:
            knowledge["error"] = "KNOWLEDGE_CONFIGURATION_INVALID"
        return {
            "provider": "local",
            "model": DEFAULT_MODEL,
            "route": route,
            "knowledge": knowledge,
            "session": {
                "active": self._session is not None,
                "conversation_turns": len(self._session.conversation) // 2
                if self._session is not None
                else 0,
            },
        }

    async def ask(self, question):
        """One bounded conversational turn; cancellable. Content-free errors."""
        session = self._ensure()
        started = time.monotonic()
        inner = asyncio.create_task(session.ask(question))
        self._task = inner
        try:
            result = await inner
        except asyncio.CancelledError:
            if not inner.done():
                inner.cancel()
            # The cancelled turn keeps its subject so follow-up questions
            # retain their antecedent.
            session.note_interrupted(question)
            result = {"status": "CANCELLED"}
        finally:
            self._task = None
        return {
            "status": result.get("status", "UNAVAILABLE"),
            "answer": result.get("answer", ""),
            "outcome": result.get("outcome"),
            "evidence": [
                {
                    "evidence_handle": citation["evidence_handle"],
                    "tool": citation["tool"],
                    "call_index": citation["call_index"],
                }
                for citation in result.get("citations", [])
            ],
            "gaps": result.get("gaps", []),
            "rounds": result.get("model_rounds", 0),
            "session": {
                "id": str(uuid4()),
                "timestamp": datetime.now(UTC).isoformat(),
                "rounds": result.get("model_rounds", 0),
                "latency_seconds": round(time.monotonic() - started, 3),
            },
        }

    def new_conversation(self):
        """Drop the local conversation; used when switching providers."""
        if self._session is None:
            return {"cleared": False, "active": False}
        self._session.clear()
        return {"cleared": True, "active": True}

    def cancel(self):
        if self._task is None or self._task.done():
            return {"cancelled": False}
        self._task.cancel()
        return {"cancelled": True}


_SERVICE = None


def get_local_ask():
    global _SERVICE
    if _SERVICE is None:
        _SERVICE = LocalAskService()
    return _SERVICE
