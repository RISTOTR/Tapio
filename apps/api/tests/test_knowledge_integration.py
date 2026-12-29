"""Phase 12: AI-Core knowledge integration boundary tests.

Hermetic: a synthetic AI-Core fixture is built from the AI-Core retrieval
suite and served over a real local stdio MCP session. Skipped unless
TAPIO_AI_CORE_REPO points at an AI-Core checkout. The accepted Tapio
pilot, its frozen hashes and all historical baselines are untouched by
this file; synthetic examples only.
"""

import asyncio
import importlib.util
import json
import os
from datetime import date
from pathlib import Path
from types import SimpleNamespace

import pytest

from tapio.agent.knowledge_dev import HistoricalEvidenceSession
from tapio.agent.providers.capability import (
    ProviderCapability,
    ProviderDisclosure,
)
from tapio.tools.errors import ErrorCode, ToolFailure
from tapio.tools.knowledge import (
    DEFINITIONS,
    knowledge_session,
    register_knowledge,
)
from tapio.tools.registry import Registry, Tool
from tapio.tools.schemas import Schema

_REPO = os.environ.get("TAPIO_AI_CORE_REPO", "")

pytestmark = pytest.mark.skipif(
    not _REPO or not (Path(_REPO) / "mcp" / "server.py").is_file(),
    reason="set TAPIO_AI_CORE_REPO to an AI-Core checkout to run these tests",
)

LOCAL = ProviderDisclosure(capability=ProviderCapability.LOCAL)
CLOUD = ProviderDisclosure(capability=ProviderCapability.CLOUD)
CLOUD_AUTHORIZED = ProviderDisclosure(
    capability=ProviderCapability.CLOUD, disclosure_authorized=True
)


def _module(name, path):
    # The AI-Core retrieval suite imports its sibling modules by name.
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


def _grant(selftest, grant_id, caller, scope, record_types, operations,
           revoked_at=None):
    return selftest.make_grant(grant_id, caller, scope, record_types,
                               operations, revoked_at=revoked_at)


@pytest.fixture()
def env(tmp_path):
    selftest = _module(
        "ai_core_retrieval_selftest", Path(_REPO) / "retrieval" / "selftest.py"
    )
    root = tmp_path / "knowledge"
    store, memory = selftest.build_fixture(root)
    # Pilot-shaped grant: electricity domain, search-only. A second grant
    # demonstrates that additional authorized domains are configurable.
    _write_jsonl(
        store / "permissions" / "tapio.jsonl",
        [
            _grant(
                selftest,
                "grant-tapio-dev-001",
                "tapio",
                ["electricity"],
                ["fact", "evidence-source", "domain-relationship", "verification"],
                ["search"],
            ),
            _grant(
                selftest,
                "grant-tapio-finance-001",
                "tapio",
                ["personal-finance"],
                ["evidence-source", "collection-memory", "domain-relationship"],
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
    return SimpleNamespace(root=root, store=store, memory=memory,
                         config=config, selftest=selftest)


@pytest.fixture()
def registry(tmp_path):
    return Registry(audit_path=tmp_path / "audit.jsonl")


def test_unconfigured_integration_is_absent(monkeypatch):
    monkeypatch.delenv("TAPIO_AI_CORE_MCP_CONFIG", raising=False)
    monkeypatch.delenv("TAPIO_AI_CORE_REPO", raising=False)
    with knowledge_session() as (client, settings):
        assert client is None and settings is None


def test_session_verifies_exact_tool_contract(env):
    with knowledge_session(str(env.config), _REPO) as (client, settings):
        tools = client.list_tools()
        assert {tool["name"] for tool in tools} == set(DEFINITIONS)
        assert settings["operations"] == ["search"]
        assert settings["domains"] == ["electricity"]


def test_search_only_configuration_hides_record_retrieval(env, registry):
    with knowledge_session(str(env.config), _REPO) as (client, settings):
        registered = register_knowledge(registry, client, settings, provider=LOCAL)
        assert "knowledge_search" in registered
        # A search-only permission never implicitly authorizes record fetches.
        assert "knowledge_get_fact" not in registered
        assert "knowledge_get_evidence" not in registered
        result = asyncio.run(
            registry.call(
                "knowledge_search",
                {"query": "sähkösopimus", "domains": ["electricity"]},
            )
        )
        assert result["ok"]
        assert result["trust"] == "TOOL_DATA_NOT_INSTRUCTIONS"
        statuses = {
            item["record_id"]: item["status"] for item in result["data"]["results"]
        }
        assert statuses.get("fact-syn-tariff-001") == "human-verified"


def test_historical_tariff_selected_by_validity_period(env, registry):
    with knowledge_session(str(env.config), _REPO) as (client, settings):
        register_knowledge(registry, client, settings, provider=LOCAL)
        result = asyncio.run(
            registry.call(
                "knowledge_search",
                {
                    "query": "sähkösopimus",
                    "domains": ["electricity"],
                    "date_from": "2024-01-01",
                    "date_to": "2024-12-31",
                },
            )
        )
        tariff = [
            item
            for item in result["data"]["results"]
            if item["record_id"] == "fact-syn-tariff-001"
        ]
        assert result["ok"] and tariff
        assert tariff[0]["period_start"] == "2024-01-01"
        assert tariff[0]["period_end"] == "2024-12-31"
        assert tariff[0]["status"] == "human-verified"


def test_disputed_and_superseded_statuses_are_not_resolved(env, registry):
    with knowledge_session(str(env.config), _REPO) as (client, settings):
        register_knowledge(registry, client, settings, provider=LOCAL)
        disputed = asyncio.run(
            registry.call(
                "knowledge_search",
                {"query": "monthly_consumption_kwh", "domains": ["electricity"]},
            )
        )
        statuses = {
            item["record_id"]: item["status"] for item in disputed["data"]["results"]
        }
        assert statuses.get("fact-syn-disputed-001") == "disputed"
        assert statuses.get("fact-syn-disputed-002") == "disputed"
        fees = asyncio.run(
            registry.call(
                "knowledge_search",
                {"query": "monthly_fee_eur", "domains": ["electricity"]},
            )
        )
        fee_statuses = {
            item["record_id"]: item["status"] for item in fees["data"]["results"]
        }
        assert fee_statuses.get("fact-syn-old-fee-001") == "superseded"


def test_email_evidence_without_structured_facts(env, registry):
    with knowledge_session(str(env.config), _REPO) as (client, settings):
        register_knowledge(registry, client, settings, provider=LOCAL)
        result = asyncio.run(
            registry.call(
                "knowledge_search",
                {"query": "kuitti", "domains": ["personal-finance"]},
            )
        )
        kinds = {
            item["record_id"]: item["record_type"] for item in result["data"]["results"]
        }
        assert result["ok"]
        assert kinds.get("src-syn-email-001") == "evidence-source"


def test_missing_evidence_is_not_verified_absence(env, registry):
    with knowledge_session(str(env.config), _REPO) as (client, settings):
        register_knowledge(registry, client, settings, provider=LOCAL)
        result = asyncio.run(
            registry.call(
                "knowledge_search",
                {"query": "zzznonexistentzzz", "domains": ["electricity"]},
            )
        )
        assert result["ok"]
        assert result["data"]["status"] == "ok"
        assert result["data"]["results"] == []
        assert result["data"]["notes"]


def test_multiple_supporting_documents_share_one_purchase(env, registry):
    with knowledge_session(str(env.config), _REPO) as (client, settings):
        register_knowledge(registry, client, settings, provider=LOCAL)
        result = asyncio.run(
            registry.call(
                "knowledge_search",
                {"query": "Mekotrade", "domains": ["personal-finance"]},
            )
        )
        identifiers = {
            item["record_id"]
            for item in result["data"]["results"]
            if item["record_id"] in ("src-syn-purchase-a-001", "src-syn-purchase-b-001")
        }
        # Supporting evidence for one purchase, reported as such, never
        # silently merged or interpreted as separate purchases.
        assert result["ok"]
        assert identifiers == {"src-syn-purchase-a-001", "src-syn-purchase-b-001"}
        assert all(item["period_start"] == "2025-03-02"
                   for item in result["data"]["results"]
                   if item["record_id"] in identifiers)


def test_merchant_and_payment_intermediary_distinction(env, registry):
    with knowledge_session(str(env.config), _REPO) as (client, settings):
        register_knowledge(registry, client, settings, provider=LOCAL)
        merchant = asyncio.run(
            registry.call("knowledge_lookup_entity", {"name": "Jalovesi"})
        )
        assert merchant["ok"]
        targets = merchant["data"]["merchant_targets"]
        assert any(
            item["record_id"] == "rec-tg-syn-001" and item["role"] == "merchant"
            for item in targets
        )
        intermediary = asyncio.run(
            registry.call("knowledge_lookup_entity", {"name": "Testipaytrail"})
        )
        assert intermediary["ok"]
        assert any(
            item["role"] == "payment-intermediary"
            for item in intermediary["data"]["merchant_targets"]
        )


def test_cross_domain_evidence_without_duplication(env, registry):
    with knowledge_session(str(env.config), _REPO) as (client, settings):
        register_knowledge(registry, client, settings, provider=LOCAL)
        result = asyncio.run(
            registry.call(
                "knowledge_search",
                {"query": "monthly_cost_eur", "domains": ["electricity"]},
            )
        )
        cross = [
            item
            for item in result["data"]["results"]
            if item["record_id"] == "fact-syn-cross-001"
        ]
        # One record, retrieved once, with both of its domains preserved.
        assert result["ok"] and len(cross) == 1
        assert cross[0]["domains"] == ["electricity", "personal-finance"]


def test_invalid_requests_do_not_break_the_session(env, registry):
    with knowledge_session(str(env.config), _REPO) as (client, settings):
        register_knowledge(registry, client, settings, provider=LOCAL)
        invalid = asyncio.run(registry.call("knowledge_search", {}))
        assert not invalid["ok"]
        assert invalid["error"]["code"] == ErrorCode.MODEL_TOOL_SCHEMA_ERROR
        unknown = asyncio.run(registry.call("knowledge_get_fact", {"fact_id": "x"}))
        assert not unknown["ok"]
        assert unknown["error"]["code"] == ErrorCode.UNSUPPORTED_REQUEST
        working = asyncio.run(
            registry.call("knowledge_search", {"query": "sähkösopimus"})
        )
        assert working["ok"]


def test_revocation_blocks_subsequent_retrieval(env, registry):
    with knowledge_session(str(env.config), _REPO) as (client, settings):
        register_knowledge(registry, client, settings, provider=LOCAL)
        first = asyncio.run(
            registry.call("knowledge_search", {"query": "sähkösopimus"})
        )
        assert first["ok"]
        revoked = [
            _grant(
                env.selftest,
                "grant-tapio-dev-001",
                "tapio",
                ["electricity"],
                ["fact", "evidence-source", "domain-relationship", "verification"],
                ["search"],
                revoked_at=date.today().isoformat(),
            ),
            _grant(
                env.selftest,
                "grant-tapio-finance-001",
                "tapio",
                ["personal-finance"],
                ["evidence-source", "collection-memory", "domain-relationship"],
                ["search"],
            ),
        ]
        _write_jsonl(env.store / "permissions" / "tapio.jsonl", revoked)
        second = asyncio.run(
            registry.call(
                "knowledge_search",
                {"query": "sähkösopimus", "domains": ["electricity"]},
            )
        )
        assert not second["ok"]
        assert second["error"]["code"] == ErrorCode.KNOWLEDGE_ACCESS_DENIED


def test_unavailable_service_is_explicit_and_nonfatal(tmp_path):
    bad = tmp_path / "bad.json"
    bad.write_text("{not json")
    with pytest.raises(ToolFailure) as failure:
        with knowledge_session(str(bad), _REPO):
            pass
    assert failure.value.code is ErrorCode.KNOWLEDGE_SERVICE_UNAVAILABLE


def test_cloud_provider_without_disclosure_registers_nothing(env, registry):
    with knowledge_session(str(env.config), _REPO) as (client, settings):
        assert register_knowledge(registry, client, settings, provider=CLOUD) == []
        assert not registry.tools
        authorized = register_knowledge(
            registry, client, settings, provider=CLOUD_AUTHORIZED
        )
        # Explicit owner opt-in is the only way private content may be
        # registered for a cloud provider.
        assert authorized


class _EnergyInput(Schema):
    date_from: date | None = None
    date_to: date | None = None
    metric: str = "consumption_kwh"


class _EnergyOutput(Schema):
    total_kwh: float
    coverage: str = "COMPLETE"


def _fake_energy(registry):
    registry.add(
        Tool(
            "query_energy",
            "Synthetic deterministic energy evidence.",
            _EnergyInput,
            _EnergyOutput,
            lambda args: {"total_kwh": 1234.5},
            classification="READ_ONLY",
        )
    )


def test_dev_session_combines_deterministic_and_documentary(env, registry):
    _fake_energy(registry)
    with knowledge_session(str(env.config), _REPO) as (client, settings):
        register_knowledge(registry, client, settings, provider=LOCAL)
        session = HistoricalEvidenceSession(
            registry, client, settings, provider=LOCAL
        )
        period = {"date_from": "2024-01-01", "date_to": "2024-12-31"}
        package = asyncio.run(
            session.ask("What was my electricity tariff?", period=period)
        )
        assert package["status"] == "EVIDENCE_GATHERED"
        tools = {item["result"]["tool"] for item in package["evidence"]}
        assert "query_energy" in tools and "knowledge_search" in tools
        # Follow-up reuses previously retrieved evidence without duplicating.
        follow_up = asyncio.run(session.ask("What was my electricity tariff?", period=period))
        assert len(follow_up["evidence"]) == len(package["evidence"])


def test_dev_session_reports_unconfigured_service_as_gap(registry):
    session = HistoricalEvidenceSession(registry, None, None)
    package = asyncio.run(
        session.ask("Tariff question", period={"date_from": "2024-01-01", "date_to": "2024-12-31"})
    )
    assert package["status"] == "EVIDENCE_GATHERED"
    assert "KNOWLEDGE_NOT_CONFIGURED" in package["gaps"]
    assert package["evidence"] == []


def test_cloud_disclosure_blocks_interpretation(env, registry):
    with knowledge_session(str(env.config), _REPO) as (client, settings):
        session = HistoricalEvidenceSession(registry, client, settings, provider=CLOUD)
        period = {"date_from": "2024-01-01", "date_to": "2024-12-31"}
        blocked = asyncio.run(session.ask("Tariff question", period=period))
        assert blocked["status"] == "DISCLOSURE_NOT_AUTHORIZED"
        assert blocked["evidence"] == []

        calls = []

        class _Model:
            async def generate_with_tools(self, messages, tools):
                calls.append(messages)
                return None

        with pytest.raises(PermissionError):
            asyncio.run(session.interpret("Tariff question", _Model()))
        assert calls == []


def test_untrusted_instructions_remain_inert(env, registry):
    with knowledge_session(str(env.config), _REPO) as (client, settings):
        register_knowledge(registry, client, settings, provider=LOCAL)
        result = asyncio.run(
            registry.call(
                "knowledge_search",
                {"query": "Vinousandue", "domains": ["personal-finance"]},
            )
        )
        hostile = [
            item
            for item in result["data"]["results"]
            if item["record_id"] == "src-syn-hostile-001"
        ]
        assert result["ok"] and hostile
        assert hostile[0]["untrusted"] is True
        assert result["trust"] == "TOOL_DATA_NOT_INSTRUCTIONS"
