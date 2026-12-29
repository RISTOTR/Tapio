#!/usr/bin/env python3
"""Phase 12 knowledge-integration evaluation driver.

Default: hermetic synthetic evaluation. A temporary AI-Core fixture (built
from the AI-Core retrieval suite) is served over a real local stdio MCP
session and the full scenario checklist runs against it. The report is
structural JSON: statuses, counts and latency only; retrieved content is
never printed.

--real runs an owner-authorized local evaluation against an existing
permanent store using a trusted configuration outside Git. It reports
counts, statuses and latency only.

Usage:
  TAPIO_AI_CORE_REPO=~/Developer/AI-Core \
    .venv/bin/python scripts/evaluate_knowledge_integration.py
  ... evaluate_knowledge_integration.py --real --config ~/.ai-core/mcp/tapio.json
"""

import argparse
import asyncio
import importlib.util
import json
import os
import sys
import tempfile
import time
from datetime import date
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

from tapio.agent.knowledge_dev import HistoricalEvidenceSession  # noqa: E402
from tapio.agent.providers.capability import (  # noqa: E402
    ProviderCapability,
    ProviderDisclosure,
)
from tapio.tools.errors import ErrorCode  # noqa: E402
from tapio.tools.knowledge import (  # noqa: E402
    knowledge_session,
    register_knowledge,
)
from tapio.tools.registry import Registry, Tool  # noqa: E402
from tapio.tools.schemas import Schema  # noqa: E402

LOCAL = ProviderDisclosure(capability=ProviderCapability.LOCAL)
CLOUD = ProviderDisclosure(capability=ProviderCapability.CLOUD)

CHECKS = []
LATENCIES = []


def check(name, condition):
    CHECKS.append((name, bool(condition)))


def timed(label, coroutine):
    started = time.monotonic()
    value = asyncio.run(coroutine)
    LATENCIES.append((label, time.monotonic() - started))
    return value


def _module(name, path):
    # The AI-Core retrieval suite imports its sibling modules by name.
    sys.path.insert(0, str(path.parent))
    try:
        spec = importlib.util.spec_from_file_location(name, path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    finally:
        sys.path.remove(str(path.parent))
    return module


def _grant(selftest, grant_id, scope, record_types, operations,
           revoked_at=None):
    return selftest.make_grant(grant_id, "tapio", scope, record_types,
                               operations, revoked_at=revoked_at)


def synthetic_env(root):
    repo = Path(os.environ.get("TAPIO_AI_CORE_REPO", ""))
    if not repo or not (repo / "mcp" / "server.py").is_file():
        raise SystemExit("TAPIO_AI_CORE_REPO must point at an AI-Core checkout")
    selftest = _module("ai_core_retrieval_selftest", repo / "retrieval" / "selftest.py")
    store, memory = selftest.build_fixture(root)
    grants = store / "permissions" / "tapio.jsonl"
    grants.write_text(
        "".join(
            json.dumps(record) + "\n"
            for record in (
                _grant(
                    selftest,
                    "grant-tapio-dev-001",
                    ["electricity"],
                    ["fact", "evidence-source", "domain-relationship", "verification"],
                    ["search"],
                ),
                _grant(
                    selftest,
                    "grant-tapio-finance-001",
                    ["personal-finance"],
                    ["evidence-source", "collection-memory", "domain-relationship"],
                    ["search"],
                ),
            )
        )
    )
    config = root / "tapio-knowledge.json"
    config.write_text(
        json.dumps(
            {
                "caller": "tapio",
                "store_root": str(store),
                "memory_root": str(memory),
                "index_path": str(root / "derived" / "index.db"),
                "tapio_operations": ["search"],
                "tapio_domains": ["electricity", "personal-finance"],
            }
        )
    )
    return config, grants, selftest


class _EnergyInput(Schema):
    date_from: date | None = None
    date_to: date | None = None
    metric: str = "consumption_kwh"


class _EnergyOutput(Schema):
    total_kwh: float
    coverage: str = "COMPLETE"


def _fake_energy(registry):
    """Synthetic deterministic energy evidence for the combination check."""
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


def run_synthetic():
    with tempfile.TemporaryDirectory(prefix="tapio-p12-eval-") as temporary:
        root = Path(temporary)
        config, grants, selftest = synthetic_env(root)
        registry = Registry(audit_path=root / "audit.jsonl")
        _fake_energy(registry)
        with knowledge_session(str(config)) as (client, settings):
            registered = register_knowledge(registry, client, settings, provider=LOCAL)
            check("search-only registration hides record tools",
                  "knowledge_search" in registered
                  and "knowledge_get_fact" not in registered)

            result = timed(
                "contract",
                registry.call("knowledge_search",
                              {"query": "sähkösopimus", "domains": ["electricity"]}),
            )
            tariff = [item for item in result.get("data", {}).get("results", [])
                      if item["record_id"] == "fact-syn-tariff-001"]
            check("verified contract and tariff retrieved",
                  result.get("ok") and tariff
                  and tariff[0]["status"] == "human-verified"
                  and tariff[0]["period_start"] == "2024-01-01")

            historical = timed(
                "historical tariff",
                registry.call("knowledge_search", {
                    "query": "sähkösopimus", "domains": ["electricity"],
                    "date_from": "2024-01-01", "date_to": "2024-12-31"}),
            )
            check("historical tariff selected by validity period",
                  historical.get("ok") and any(
                      item["record_id"] == "fact-syn-tariff-001"
                      for item in historical["data"]["results"]))

            disputed = timed(
                "conflicting evidence",
                registry.call("knowledge_search", {
                    "query": "monthly_consumption_kwh", "domains": ["electricity"]}),
            )
            statuses = {item["record_id"]: item["status"]
                        for item in disputed.get("data", {}).get("results", [])}
            check("conflicting evidence reported, not auto-resolved",
                  statuses.get("fact-syn-disputed-001") == "disputed"
                  and statuses.get("fact-syn-disputed-002") == "disputed")

            email = timed(
                "unstructured email",
                registry.call("knowledge_search", {
                    "query": "kuitti", "domains": ["personal-finance"]}),
            )
            check("relevant document without structured facts",
                  email.get("ok") and any(
                      item["record_id"] == "src-syn-email-001"
                      and item["record_type"] == "evidence-source"
                      for item in email["data"]["results"]))

            missing = timed(
                "missing evidence",
                registry.call("knowledge_search", {
                    "query": "zzznonexistentzzz", "domains": ["electricity"]}),
            )
            check("missing evidence is not verified absence",
                  missing.get("ok") and missing["data"]["results"] == []
                  and bool(missing["data"]["notes"]))

            supporting = timed(
                "multiple supporting documents",
                registry.call("knowledge_search", {
                    "query": "Mekotrade", "domains": ["personal-finance"]}),
            )
            identifiers = {item["record_id"]
                           for item in supporting.get("data", {}).get("results", [])
                           if item["record_id"].startswith("src-syn-purchase-")}
            check("multiple supporting documents for one purchase",
                  supporting.get("ok")
                  and identifiers == {"src-syn-purchase-a-001",
                                      "src-syn-purchase-b-001"})

            merchant = timed(
                "merchant aliases",
                registry.call("knowledge_lookup_entity", {"name": "Jalovesi"}),
            )
            check("merchant and alias lookup",
                  merchant.get("ok") and any(
                      item["role"] == "merchant"
                      for item in merchant["data"]["merchant_targets"]))
            intermediary = timed(
                "intermediary distinction",
                registry.call("knowledge_lookup_entity", {"name": "Testipaytrail"}),
            )
            check("payment intermediary never establishes merchant identity",
                  intermediary.get("ok") and any(
                      item["role"] == "payment-intermediary"
                      for item in intermediary["data"]["merchant_targets"]))

            invalid = asyncio.run(registry.call("knowledge_search", {}))
            check("invalid request rejected without breaking session",
                  not invalid.get("ok")
                  and invalid["error"]["code"] == ErrorCode.MODEL_TOOL_SCHEMA_ERROR
                  and client.ping() == {})

            unauthorized = asyncio.run(
                registry.call("knowledge_get_fact", {"fact_id": "fact-syn-tariff-001"}))
            check("search-only permission denies record retrieval",
                  not unauthorized.get("ok")
                  and unauthorized["error"]["code"] == ErrorCode.UNSUPPORTED_REQUEST)

            session = HistoricalEvidenceSession(registry, client, settings,
                                                 provider=LOCAL)
            period = {"date_from": "2024-01-01", "date_to": "2024-12-31"}
            package = asyncio.run(session.ask("What was my electricity tariff?",
                                              period=period))
            check("deterministic and documentary evidence combined",
                  package["status"] == "EVIDENCE_GATHERED"
                  and {"query_energy", "knowledge_search"}
                  <= {item["result"]["tool"] for item in package["evidence"]})
            follow_up = asyncio.run(session.ask("What was my electricity tariff?",
                                                period=period))
            check("follow-up refreshes evidence without duplication",
                  len(follow_up["evidence"]) == len(package["evidence"]))

            package = asyncio.run(session.ask("tariff", period=period))
            check("coordinator passes the validity period to knowledge search",
                  any(row["record_id"] == "fact-syn-tariff-001"
                      for entry in package["evidence"]
                      for row in entry["result"]["data"].get("results", [])))

            revoked = [
                _grant(selftest, "grant-tapio-dev-001", ["electricity"],
                       ["fact", "evidence-source", "domain-relationship",
                        "verification"], ["search"],
                       revoked_at=date.today().isoformat()),
                _grant(selftest, "grant-tapio-finance-001",
                       ["personal-finance"],
                       ["evidence-source", "collection-memory",
                        "domain-relationship"], ["search"]),
            ]
            grants.write_text("".join(json.dumps(r) + "\n" for r in revoked))
            after = asyncio.run(
                registry.call("knowledge_search",
                              {"query": "sähkösopimus",
                               "domains": ["electricity"]}))
            check("revocation blocks subsequent retrieval in-session",
                  not after.get("ok")
                  and after["error"]["code"] == ErrorCode.KNOWLEDGE_ACCESS_DENIED)

            denied = asyncio.run(session.ask("tariff", period=period))
            check("revocation removes previous evidence while keeping deterministic results",
                  "KNOWLEDGE_ACCESS_DENIED" in denied["gaps"]
                  and [entry["result"]["tool"] for entry in denied["evidence"]]
                  == ["query_energy"])

        cloud_registry = Registry(audit_path=root / "audit2.jsonl")
        with knowledge_session(str(config)) as (client, settings):
            check("cloud provider without disclosure registers nothing",
                  register_knowledge(cloud_registry, client, settings,
                                     provider=CLOUD) == [])

    failed = [name for name, okay in CHECKS if not okay]
    report = {
        "mode": "synthetic",
        "checks": {name: okay for name, okay in CHECKS},
        "passed": len(CHECKS) - len(failed),
        "failed": len(failed),
        "latency": {
            name: round(seconds * 1000, 1) for name, seconds in LATENCIES
        },
    }
    print(json.dumps(report, indent=2))
    return 1 if failed else 0


def run_real(config_path):
    with knowledge_session(config_path) as (client, settings):
        registry = Registry(audit_path=Path(tempfile.gettempdir())
                            / "tapio-p12-real-audit.jsonl")
        registered = register_knowledge(registry, client, settings, provider=LOCAL)
        check("tool contract verified and tools registered", bool(registered))
        queries = ("sähkösopimus", "electricity contract price", "lasku",
                   "version", "hinta")
        quality = {}
        for query in queries:
            result = timed(
                query,
                registry.call("knowledge_search", {"query": query}),
            )
            data = result.get("data", {})
            check(f"search '{query}' returns a well-formed envelope",
                  result.get("ok") and data.get("status") in ("ok", "denied"))
            items = data.get("results", [])
            statuses = {}
            kinds = {}
            periods = 0
            for item in items:
                statuses[str(item.get("status"))] = \
                    statuses.get(str(item.get("status")), 0) + 1
                kinds[str(item.get("record_type"))] = \
                    kinds.get(str(item.get("record_type")), 0) + 1
                periods += bool(item.get("period_start"))
            quality[query] = {
                "results": len(items),
                "record_types": kinds,
                "verification_statuses": statuses,
                "with_validity_period": periods,
            }
        entity = timed(
            "entity lookup",
            registry.call("knowledge_lookup_entity", {"name": "electricity"}),
        )
        check("entity lookup returns a well-formed envelope",
              entity.get("ok")
              and entity["data"].get("status") in ("ok", "denied"))
        invalid = asyncio.run(registry.call("knowledge_search", {}))
        check("invalid request rejected", not invalid.get("ok"))
    ordered = sorted(seconds for _, seconds in LATENCIES)
    report = {
        "mode": "real",
        "checks": {name: okay for name, okay in CHECKS},
        "passed": sum(1 for _, okay in CHECKS if okay),
        "failed": sum(1 for _, okay in CHECKS if not okay),
        "quality": quality,
        "entity_lookup": {
            "entities": len(entity.get("data", {}).get("entities", [])),
            "merchant_targets": len(
                entity.get("data", {}).get("merchant_targets", [])),
        },
        "latency_ms": {
            "count": len(ordered),
            "median": round(ordered[len(ordered) // 2] * 1000, 1) if ordered else None,
            "max": round(ordered[-1] * 1000, 1) if ordered else None,
        },
        "note": "Structural metrics only; retrieved content is never printed.",
    }
    print(json.dumps(report, indent=2))
    return 1 if report["failed"] else 0


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--real", action="store_true",
                        help="evaluate against an existing permanent store")
    parser.add_argument("--config", default=None,
                        help="trusted configuration for --real evaluation")
    arguments = parser.parse_args()
    if arguments.real:
        if not arguments.config:
            parser.error("--real requires --config")
        return run_real(arguments.config)
    return run_synthetic()


if __name__ == "__main__":
    sys.exit(main())
