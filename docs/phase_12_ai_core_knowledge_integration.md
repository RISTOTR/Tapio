# Phase 12 — AI-Core knowledge integration (first milestone)

Status: implemented, verified, not activated in the accepted pilot.
This document is the handoff record: it describes what was built, how it
is configured and how to continue without prior conversation history.

## Scope

This milestone integrates AI-Core's shared MCP knowledge service into
Tapio as an **additive, versioned development path**. It does not modify
the accepted pilot configuration, its frozen hashes, the deterministic
energy/financial calculations, the Gmail boundary or any historical agent
path. Sampo is untouched. No historical mailbox collection was started.

Governing principle is unchanged: **the LLM interprets; deterministic
code calculates.** AI-Core supplements Tapio; Tapio does not depend on
AI-Core's availability.

## Architecture

```
Tapio agent (development path)
  └── tapio/agent/knowledge_dev.py        versioned coordinator + entry
        ├── Registry tools                 Tapio-owned deterministic results
        └── tapio/tools/knowledge.py      boundary over the shared MCP service
              └── AI-Core mcp/server.py   stdio subprocess, trusted config
                    └── Phase 4A retrieval layer (source of truth)
```

- `tapio/tools/knowledge.py` — boundary module. Loads AI-Core's reference
  Python client by file path (no package-name shadowing, no new
  dependency), performs the initialize handshake, verifies the exact
  six-tool contract and required-argument schemas, and registers the
  authorized subset as `READ_ONLY` tools with privacy
  `UNTRUSTED_PRIVATE_KNOWLEDGE`. There is no second retrieval engine and
  no direct read of AI-Core databases or knowledge files.
- `tapio/tools/knowledge_schemas.py` — typed Pydantic input/output
  contracts mirroring the server's tool schemas (`extra="forbid"`).
- `tapio/agent/providers/capability.py` — provider data class
  (`LOCAL`/`CLOUD`) and the disclosure gate. Independent of model
  integration: it decides only whether private content classes may enter
  a provider request.
- `tapio/agent/knowledge_dev.py` — versioned development configuration
  (`KNOWLEDGE_DEV_V1`), `HistoricalEvidenceSession` (shared
  `EvidenceLedger`, deterministic + documentary evidence, named gaps,
  follow-up deduplication) and a gated `interpret` step.
- `tapio/tools/errors.py` — two additive codes:
  `KNOWLEDGE_SERVICE_UNAVAILABLE`, `KNOWLEDGE_ACCESS_DENIED`.

Tools exposed (server side, all read-only): `knowledge_search`,
`knowledge_get_fact`, `knowledge_get_evidence`, `knowledge_lookup_entity`,
`knowledge_get_investigations`, `knowledge_get_missing_documents`.

Information ownership: Tapio owns authoritative electricity
consumption/production data and deterministic cost calculations;
AI-Core owns historical contracts, invoices, correspondence, merchant
knowledge and previous investigations. Neither side duplicates the
other's store.

## Configuration and permissions

Trusted configuration lives **outside Git**:

- `TAPIO_AI_CORE_MCP_CONFIG` — path to the AI-Core MCP JSON config
  (`caller`, `store_root`, `memory_root`, `index_path`, plus optional
  `tapio_operations` and `tapio_domains`).
- `TAPIO_AI_CORE_REPO` — path to the AI-Core checkout.

Without both, no knowledge tools exist and Tapio behaves exactly as
before. A partial or malformed configuration fails closed as
`KNOWLEDGE_SERVICE_UNAVAILABLE`.

Permission model:

- Caller identity comes only from the trusted server configuration,
  never from tool arguments.
- The pilot grant is owner-created, revocable and scoped to the
  electricity domain with the `search` operation and the record types
  needed for the pilot.
- **Search-only authorization never implicitly authorizes individual
  record retrieval**: `knowledge_get_fact` and `knowledge_get_evidence`
  are registered only when `tapio_operations` explicitly includes
  `read`.
- Additional authorized domains are added by granting the existing
  caller more scope in the store; no integration-architecture change is
  needed.
- Revocation is rechecked server-side per request; a revoked grant makes
  subsequent retrievals fail with `KNOWLEDGE_ACCESS_DENIED` immediately.
  Tapio does not cache retrieved context across sessions.
- Disclosure boundary: private content classes (`UNTRUSTED_PRIVATE_EMAIL`,
  `UNTRUSTED_PRIVATE_KNOWLEDGE`) may enter a provider request only for a
  `LOCAL` provider or with explicit owner-authorized disclosure. The gate
  is enforced at registration and again at interpretation; a cloud
  provider without authorization registers nothing and interpretation
  raises before any model call.

Service-unavailable handling is explicit and non-fatal: the development
session reports a named gap (`KNOWLEDGE_NOT_CONFIGURED`,
`KNOWLEDGE_SERVICE_UNAVAILABLE`, `KNOWLEDGE_ACCESS_DENIED`) and still
returns Tapio's own deterministic evidence.

## Evaluation

Synthetic evaluation (reproducible, no private data):

```
TAPIO_AI_CORE_REPO=<ai-core-checkout> \
  .venv/bin/python scripts/evaluate_knowledge_integration.py
```

covers: verified contract and tariff retrieval; tariff selection by
validity period; conflicting/disputed evidence reported without
auto-resolution; relevant documents without structured extraction;
missing evidence vs verified absence; multiple supporting documents for
one purchase; merchant aliases and the merchant / payment-intermediary
distinction; cross-domain retrieval without duplication; invalid
requests; search-only denial of record retrieval; deterministic plus
documentary combination; follow-up reuse; mid-session revocation; cloud
disclosure gating; and untrusted document instructions remaining inert.

Regression: `apps/api/tests/test_knowledge_integration.py` mirrors the
same scenarios as hermetic pytest cases (skipped unless
`TAPIO_AI_CORE_REPO` is set). All existing Tapio tests are unaffected;
the frozen acceptance baseline is untouched (no protected file changed).

Real-world evaluation (owner-authorized, local only):

```
.venv/bin/python scripts/evaluate_knowledge_integration.py --real \
  --config <trusted-config-path>
```

runs against the existing permanent store and prints structural metrics
only (counts, statuses, latency); retrieved content is never printed.

## Evaluation results (2026-12-29)

Synthetic (reproducible):

- `apps/api/tests/test_knowledge_integration.py`: 18/18 passed.
- `scripts/evaluate_knowledge_integration.py`: 15/15 checks passed;
  per-call latency 1.0–6.2 ms (first call includes index build).

Real store (owner-authorized, local only, structural metrics):

- Envelope/contract checks: 5/5 passed.
- Finnish-language contract queries returned ranked evidence sources
  with validity periods; fact queries returned human-verified facts
  (e.g. tariff and currency queries); merchant entity lookup resolved
  a domain-relationship entity. No retrieved content is printed or
  committed.
- End-to-end latency: median 5.2 ms, max 28.3 ms over six calls.

Regression: full Tapio suite shows the identical 10 pre-existing
environment-dependent failures before and after this milestone
(pilot diagnostics and a repository-privacy scan finding in an
existing, unmodified test file). No new failures; the frozen
acceptance baseline and its protected files are unchanged.

## Limitations

- The development path gathers evidence; it does not yet run a full
  model-driven coordinated loop. `interpret` is a gated single-shot
  interpretation step, not a replacement for the coordinated agent.
- The integration is not activated in the accepted pilot; the pilot
  configuration and its hash lock are unchanged.
- No Ollama provider adapter exists yet; the capability module is the
  prepared boundary for one.
- The server contract is verified strictly at initialization; a future
  AI-Core tool-schema change will surface as
  `UNSUPPORTED_REQUEST`/`MODEL_TOOL_SCHEMA_ERROR` rather than degrade
  silently.

## Proposed next milestone: local Ollama integration

1. Implement a `LOCAL`-capability provider adapter (Ollama) behind the
   existing provider abstraction, with `qwen4:35b-a3b` as the candidate.
2. Reuse `ProviderDisclosure` so the disclosure gate applies to the new
   provider without new policy code.
3. Extend the development path from single-shot interpretation to the
   versioned coordinated loop, keeping the accepted paths untouched.
4. Add streaming/latency budgets and provider-switching checks to the
   evaluation harness.

## Handoff

- New files: `tapio/tools/knowledge.py`, `tapio/tools/knowledge_schemas.py`,
  `tapio/agent/providers/capability.py`, `tapio/agent/knowledge_dev.py`,
  `apps/api/tests/test_knowledge_integration.py`,
  `scripts/evaluate_knowledge_integration.py`.
- Modified file: `tapio/tools/errors.py` (two additive codes only).
- Nothing in this milestone is loaded by the accepted pilot; removal of
  the new files restores the previous behavior exactly.
