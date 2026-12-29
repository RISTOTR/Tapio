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
from unittest.mock import Mock

import pytest

from tapio.agent.knowledge_dev import HistoricalEvidenceSession
from tapio.agent.providers.capability import (
    ProviderCapability,
    ProviderDisclosure,
)
from tapio.tools.errors import ErrorCode, ToolFailure
from tapio.tools.internal import internal_registry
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


def _configure(env, **options):
    config = json.loads(env.config.read_text())
    env.config.write_text(json.dumps({**config, **options}))


@pytest.fixture()
def finance(env):
    _configure(env, tapio_domains=["personal-finance"])
    return env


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


def test_email_evidence_without_structured_facts(finance, registry):
    with knowledge_session(str(finance.config), _REPO) as (client, settings):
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


def test_multiple_supporting_documents_share_one_purchase(finance, registry):
    with knowledge_session(str(finance.config), _REPO) as (client, settings):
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


def test_merchant_and_payment_intermediary_distinction(finance, registry):
    with knowledge_session(str(finance.config), _REPO) as (client, settings):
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
        # Follow-up refreshes the evidence without duplicating it.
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


def test_untrusted_instructions_remain_inert(finance, registry):
    with knowledge_session(str(finance.config), _REPO) as (client, settings):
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


PERIOD = {"date_from": "2024-01-01", "date_to": "2024-12-31"}


class _Recorder:
    def __init__(self, disclosure):
        self.disclosure = disclosure
        self.calls = []

    async def generate_with_tools(self, messages, tools):
        self.calls.append((messages, tools))
        return "synthetic interpretation"


def _session(registry, client, settings, model):
    _fake_energy(registry)
    register_knowledge(registry, client, settings, provider=LOCAL)
    return HistoricalEvidenceSession(registry, client, settings, provider=LOCAL, model=model)


def test_operation_ceiling_applies_to_calls_and_registry(env, registry):
    with knowledge_session(env.config, _REPO) as (client, settings):
        with pytest.raises(ToolFailure) as denied:
            client.call_tool("knowledge_get_fact", {"fact_id": "fact-syn-fee-001"})
        assert denied.value.code == ErrorCode.KNOWLEDGE_ACCESS_DENIED
        register_knowledge(registry, client, settings, provider=LOCAL)
        _configure(env, tapio_operations=["read"])
        stale = asyncio.run(registry.call("knowledge_search", {"query": "tariff"}))
        assert stale["error"]["code"] == ErrorCode.KNOWLEDGE_ACCESS_DENIED

    with knowledge_session(env.config, _REPO) as (client, settings):
        assert set(register_knowledge(registry, client, settings, provider=LOCAL)) == {
            "knowledge_get_fact",
            "knowledge_get_evidence",
        }
        assert "knowledge_search" not in registry.tools
        with pytest.raises(ToolFailure):
            client.call_tool("knowledge_search", {"query": "tariff"})
        record = asyncio.run(
            registry.call("knowledge_get_fact", {"fact_id": "fact-syn-tariff-001"})
        )["data"]["record"]
        assert (record["claim"], record["value"], record["unit"]) == (
            "tariff_eur_per_kwh",
            0.12,
            "EUR/kWh",
        )
        assert record["status"] == "human-verified"
        source = record["references"][0]
        assert source["locator"] and source["revision"]
        document = asyncio.run(
            registry.call("knowledge_get_evidence", {"source_id": source["target_id"]})
        )["data"]
        assert document["record"]["revision"] == source["revision"]
        assert document["evidence_text"][0]["untrusted"]
        other = asyncio.run(
            registry.call("knowledge_get_evidence", {"source_id": "src-syn-email-001"})
        )
        assert other["error"]["code"] == ErrorCode.KNOWLEDGE_ACCESS_DENIED
        session = HistoricalEvidenceSession(registry, client, settings, provider=LOCAL)
        assert (
            "KNOWLEDGE_ACCESS_DENIED" in asyncio.run(session.ask("tariff", period=PERIOD))["gaps"]
        )


def test_domains_constrain_explicit_implicit_and_non_filterable_tools(env, registry):
    with knowledge_session(env.config, _REPO) as (client, settings):
        register_knowledge(registry, client, settings, provider=LOCAL)
        denied = asyncio.run(
            registry.call("knowledge_search", {"query": "kuitti", "domains": ["personal-finance"]})
        )
        assert denied["error"]["code"] == ErrorCode.KNOWLEDGE_ACCESS_DENIED
        for name, args in (
            ("knowledge_search", {"query": "kuitti"}),
            ("knowledge_lookup_entity", {"name": "Jalovesi"}),
            ("knowledge_get_missing_documents", {}),
            ("knowledge_get_investigations", {"transaction_ref": "tx-syn-001"}),
        ):
            result = asyncio.run(registry.call(name, args))
            assert "personal-finance" not in json.dumps(result)
            assert not result.get("data", {}).get("results")
            assert not result.get("data", {}).get("merchant_targets")


def test_coordinator_uses_native_schemas_and_filters_period(env, tmp_path):
    queries = Mock()
    queries.energy.return_value = {
        **PERIOD,
        "metric": "consumption_kwh",
        "total": "1234.5",
        "hours": 8784,
        "coverage": "COMPLETE",
    }
    queries.invoices.return_value = queries.documents.return_value = {"items": []}
    registry = internal_registry(queries, audit_path=tmp_path / "audit.jsonl")
    with knowledge_session(env.config, _REPO) as (client, settings):
        register_knowledge(registry, client, settings, provider=LOCAL)
        session = HistoricalEvidenceSession(registry, client, settings, provider=LOCAL)
        first = asyncio.run(session.ask("tariff", period=PERIOD))
        results = {item["result"]["tool"]: item["result"]["data"] for item in first["evidence"]}
        assert results["query_energy"]["total"] == "1234.5"
        assert results["knowledge_search"]["results"][0]["value"] == 0.12
        assert set(results) == {
            "query_energy",
            "find_invoices",
            "list_documents",
            "knowledge_search",
        }
        assert not queries.cost.called and not queries.scenario.called
        later = asyncio.run(
            session.ask("tariff", period={"date_from": "2025-01-01", "date_to": "2025-12-31"})
        )
        assert "fact-syn-tariff-001" not in json.dumps(later)
        assert not later["evidence"][-1]["result"]["data"]["results"]
        assert len(later["evidence"]) == 4


def test_revoked_after_ask_prevents_cached_interpretation_and_followup(env, registry):
    model = _Recorder(LOCAL)
    with knowledge_session(env.config, _REPO) as (client, settings):
        session = _session(registry, client, settings, model)
        assert "fact-syn-tariff-001" in json.dumps(
            asyncio.run(session.ask("tariff", period=PERIOD))
        )
        (env.store / "permissions" / "tapio.jsonl").write_text("")
        with pytest.raises(PermissionError):
            asyncio.run(session.interpret("tariff", model))
        assert not model.calls and not session.ledger.results and session.package is None
        follow_up = asyncio.run(session.ask("tariff", period=PERIOD))
        assert "KNOWLEDGE_ACCESS_DENIED" in follow_up["gaps"]
        assert [x["result"]["tool"] for x in follow_up["evidence"]] == ["query_energy"]


def test_partial_revocation_and_mutated_package_do_not_leak_into_provider(env, registry):
    model = _Recorder(LOCAL)
    with knowledge_session(env.config, _REPO) as (client, settings):
        session = _session(registry, client, settings, model)
        package = asyncio.run(session.ask("tariff", period=PERIOD))
        assert "src-syn-contract-001" in json.dumps(package)
        package["evidence"].append({"untrusted": "old-context-marker"})
        grants = env.store / "permissions" / "tapio.jsonl"
        restricted = json.loads(grants.read_text().splitlines()[0])
        restricted["record_types"] = ["fact"]
        _write_jsonl(grants, [restricted])
        asyncio.run(session.interpret("tariff", model))
        messages, tools = model.calls[0]
        assert not tools and [message["role"] for message in messages] == ["system", "user"]
        text = json.dumps(messages)
        assert "src-syn-contract-001" not in text and "old-context-marker" not in text
        assert "fact-syn-tariff-001" in text and "1234.5" in text
        assert "fact-syn-tariff-001" not in registry.audit_path.read_text()


def test_model_binding_and_provider_switch_discard_private_context(env, registry):
    local, cloud = _Recorder(LOCAL), _Recorder(CLOUD)
    with knowledge_session(env.config, _REPO) as (client, settings):
        session = _session(registry, client, settings, local)
        asyncio.run(session.ask("tariff", period=PERIOD))
        with pytest.raises(PermissionError):
            asyncio.run(session.interpret("tariff", cloud))
        assert not cloud.calls and session.package is None
        asyncio.run(session.ask("tariff", period=PERIOD))
        local.disclosure = CLOUD
        with pytest.raises(PermissionError):
            asyncio.run(session.interpret("tariff", local))
        assert not local.calls and session.package is None
        session.provider = CLOUD
        assert not asyncio.run(session.ask("followup", period=PERIOD))["evidence"]
        assert register_knowledge(registry, client, settings, provider=CLOUD) == []
        assert not set(registry.tools).intersection(DEFINITIONS)
        assert "query_energy" in registry.tools


def test_unbound_or_mismatched_model_cannot_receive_history(env, registry):
    with knowledge_session(env.config, _REPO) as (client, settings):
        register_knowledge(registry, client, settings, provider=LOCAL)
        session = HistoricalEvidenceSession(registry, client, settings)
        asyncio.run(session.ask("tariff", period=PERIOD))
        model = _Recorder(LOCAL)
        with pytest.raises(PermissionError):
            asyncio.run(session.interpret("tariff", model))
        assert not model.calls
        bound = HistoricalEvidenceSession(registry, client, settings, provider=LOCAL, model=model)
        asyncio.run(bound.ask("tariff", period=PERIOD))
        with pytest.raises(ValueError):
            asyncio.run(bound.interpret("another question", model))
        assert not model.calls


def test_service_lost_between_turns_preserves_only_deterministic_evidence(env, registry):
    model = _Recorder(LOCAL)
    with knowledge_session(env.config, _REPO) as (client, settings):
        session = _session(registry, client, settings, model)
        first = asyncio.run(session.ask("tariff", period=PERIOD))
        assert "fact-syn-tariff-001" in json.dumps(first)
    second = asyncio.run(session.ask("tariff", period=PERIOD))
    assert "KNOWLEDGE_SERVICE_UNAVAILABLE" in second["gaps"]
    assert "fact-syn-tariff-001" not in json.dumps(second)
    assert [item["result"]["tool"] for item in second["evidence"]] == ["query_energy"]


def test_parallel_calls_share_reference_client_safely(env, registry):
    async def concurrent():
        return await asyncio.gather(
            *(
                registry.call("knowledge_search", {"query": term})
                for term in ["tariff", "monthly_fee_eur"] * 4
            )
        )

    with knowledge_session(env.config, _REPO) as (client, settings):
        register_knowledge(registry, client, settings, provider=LOCAL)
        for i, response in enumerate(asyncio.run(concurrent())):
            expected = "monthly_fee_eur" if i % 2 else "tariff_eur_per_kwh"
            assert response["ok"] and response["data"]["results"]
            assert all(row["claim"] == expected for row in response["data"]["results"])


def test_startup_gap_preserves_tapio_and_cleans_up(registry, tmp_path):
    _fake_energy(registry)
    with HistoricalEvidenceSession.open(
        registry, config_path=tmp_path / "absent.json", repo=_REPO, provider=LOCAL
    ) as session:
        result = asyncio.run(session.ask("tariff", period=PERIOD))
        assert "KNOWLEDGE_SERVICE_UNAVAILABLE" in result["gaps"]
        assert [x["result"]["tool"] for x in result["evidence"]] == ["query_energy"]
    assert session.package is None and not session.ledger.results
    assert set(registry.tools) == {"query_energy"}


def test_incompatible_contract_and_invalid_outputs_fail_closed(env, registry, monkeypatch):
    from tapio.tools import knowledge

    with knowledge_session(env.config, _REPO) as (client, settings):
        tools = client.list_tools()
        tools[0]["inputSchema"]["properties"]["limit"]["type"] = "string"
        with pytest.raises(ToolFailure) as failure:
            knowledge._verify_contract(tools)
        assert failure.value.code == ErrorCode.MODEL_TOOL_SCHEMA_ERROR
        register_knowledge(registry, client, settings, provider=LOCAL)
        valid, _ = client.call_tool("knowledge_search", {"query": "tariff"})
        record = valid["data"]["results"][0]
        monkeypatch.setattr(client._client, "call_tool", lambda *args: (valid, False))
        for field, value in (
            ("untrusted", False),
            ("status", "approved-by-model"),
            ("references", [{"restricted": True, "target_id": "hidden-marker"}]),
        ):
            original = record[field]
            record[field] = value
            result = asyncio.run(registry.call("knowledge_search", {"query": "tariff"}))
            assert result["error"]["code"] == ErrorCode.MODEL_TOOL_SCHEMA_ERROR
            assert "hidden-marker" not in json.dumps(result)
            record[field] = original


def test_switching_registered_caller_invalidates_existing_session(env, registry):
    with knowledge_session(env.config, _REPO) as (client, settings):
        model = _Recorder(LOCAL)
        session = _session(registry, client, settings, model)
        asyncio.run(session.ask("tariff", period=PERIOD))
        register_knowledge(registry, client, settings, provider=CLOUD_AUTHORIZED)
        with pytest.raises(PermissionError):
            asyncio.run(session.interpret("tariff", model))
        assert not model.calls and not session.ledger.results
