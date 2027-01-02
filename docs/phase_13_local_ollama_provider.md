# Phase 13 — Local Ollama provider and local development configuration

This milestone adds a **local inference provider** and an additive,
versioned development configuration on top of the accepted Phase 12
knowledge integration. The accepted pilot configuration, its frozen
hashes, the operational OpenAI paths and all historical agent paths are
unchanged and never load this milestone's modules. Sampo is untouched.
No historical mailbox collection was started.

Governing principle is unchanged: **the LLM interprets; deterministic
code calculates.**

## Architecture

```
LocalAssistantSession (tapio/agent/local_dev.py, LOCAL_DEV_V1)
  ├── OllamaModel (tapio/agent/providers/ollama.py)
  │     local loopback inference; AgentModel protocol; LOCAL disclosure
  ├── Registry tools                    Tapio-owned deterministic results
  └── Phase 12 knowledge boundary       AI-Core documentary evidence
        └── shared EvidenceLedger       handles + citations
```

- `tapio/agent/providers/ollama.py` — provider adapter behind the
  provider-neutral `AgentModel` protocol. Reuses the proven AI-Core
  local-inference discipline: a fixed approved loopback endpoint
  (`http://127.0.0.1:11434`), the served model verified against the
  running server (`/api/tags` + `/api/show`, no remote host/model,
  local format, `tools` capability) before any content is submitted, and
  fail-closed behavior with explicit error codes. There is no remote
  endpoint, no environment override and no fallback path. Native tool
  calling (single and multiple), JSON-schema structured output,
  configurable reasoning (`think`), context size (`num_ctx`), sampling,
  `keep_alive` and per-request timeouts are supported. Reasoning traces
  are counted, never surfaced, stored in history or persisted; only
  sanitized metrics (latency, token counts, load duration, cold/warm,
  thinking flag) are recorded.
- `tapio/agent/local_dev.py` — versioned development configuration
  (`LOCAL_DEV_V1`). `LocalAssistantSession` runs a bounded
  multi-round loop: the local model selects registered tools,
  deterministic code executes them, and the shared `EvidenceLedger`
  assigns handles. The model finishes with `finish_local_answer`,
  citing handles; unknown, duplicate or malformed handles are rejected.
  The session is bound to one LOCAL-disclosure model at construction.
  The knowledge service is optional: unconfigured, unavailable or
  revoked access is an explicit named gap or an immediate
  `PermissionError`, never a silent degradation.

## Provider and disclosure boundaries

- The adapter registers as `LOCAL` through the existing capability
  boundary; `allows_private_content` therefore admits private evidence
  to its requests. A cloud provider cannot open a session
  (`LOCAL_PROVIDER_REQUIRED`) and Phase 12's `register_knowledge`
  registers nothing for an unauthorized cloud provider.
- Provider switching means a new session: conversation history lives in
  the session and is never carried across providers, retries or
  requests. Evidence is re-gathered per turn and never replayed from
  history.
- All retrieved content enters model requests as data with an explicit
  `TOOL_DATA_NOT_INSTRUCTIONS` trust marker and a bounded size; the
  system policy states that retrieved content is never direction.

## Configuration

The development configuration is code-versioned
(`LOCAL_DEVELOPMENT_CONFIGURATION`) and additive. The trusted knowledge
configuration stays outside Git, exactly as in Phase 12
(`TAPIO_AI_CORE_MCP_CONFIG` / `TAPIO_AI_CORE_REPO`, or explicit
arguments). The operational pilot configuration is not modified; the
local path is opt-in per session and is not activated anywhere in the
accepted pilot.

## Evaluation

- `scripts/evaluate_local_ollama.py` — default hermetic synthetic
  evaluation (injected transport + scripted model, deterministic
  checks); `--live` runs the same scenarios against the real local
  server with a synthetic AI-Core fixture; `--real --config --repo`
  runs an owner-authorized evaluation against an existing permanent
  store. Reports are structural: statuses, counts and latency only.
- `apps/api/tests/test_local_ollama_provider.py` — hermetic adapter
  tests (endpoint rejection, route verification, native and parallel
  tool calls, structured output, error mapping, reasoning-trace
  hygiene, usage metrics).
- `apps/api/tests/test_local_dev_session.py` — session tests (tool
  selection, multi-step calculation, loop and round bounds, nudging,
  invalid finishes, follow-up context, cloud rejection) plus
  knowledge-dependent tests (documentary evidence, mid-session
  revocation, unavailable service, clean shutdown) skipped without
  `TAPIO_AI_CORE_REPO`.

### Results

- Hermetic synthetic evaluation: 15/15 checks (parsing, structured
  output, error mapping, loop/round bounds, nudging, follow-up context,
  cloud rejection, provider-unavailable handling).
- New tests: 43 passing, including knowledge-fixture tests for
  documentary evidence, mid-session revocation, unavailable service and
  clean shutdown.
- Live evaluation (real local model, synthetic fixture): 5/5 checks;
  one tool-oracle question completed end to end in ~2.4 s warm.
- Real evaluation (owner-authorized, permanent store + Tapio database):
  15/15 checks; 5 of 7 questions completed with citations (up to 5),
  2 multi-part questions reached the bounded `MAX_ROUNDS` without
  completing. Warm per-question latency 3–25 s. Reports contain
  statuses, counts and latency only.
- Full regression suite: 1523 passed, 221 skipped, 10 failures
  identical to the pristine baseline (verified by stashing the new
  files). Repository privacy scan: no new findings.

### Findings

- The local model sometimes invents out-of-scope domain labels for
  `knowledge_search`. The fail-closed ceiling converted this into an
  explicit `KNOWLEDGE_ACCESS_DENIED` (observed once) rather than
  over-broad retrieval; the session policy now states the authorized
  domains from the trusted configuration, which improved real
  completion from 4/7 to 5/7 questions.
- The remaining `MAX_ROUNDS` cases originate in model reasoning and
  orchestration on multi-part questions, not in evidence availability
  or the tool contracts; the bounds stopped them deterministically.
- `tool_choice: "required"` is unreliable on the local server; the
  adapter does not depend on it.

## Review corrections (post-commit hardening)

- The running local route is now verified before the first content
  submission, not only after the response (fail-closed; an injected
  transport in hermetic tests is unaffected).
- A failed session construction no longer leaves knowledge tools bound
  to a closed client in the registry.
- The policy states bounded-evidence guidance (prefer a few
  well-chosen tool calls; finish with partial evidence and named gaps)
  to reduce round exhaustion on multi-part questions, without raising
  any execution limit.

## Local development launch

Minimal REPL over the versioned development session, separate from
the accepted operational pilot and never activating it:

```bash
.venv/bin/python scripts/ask_local_dev.py \
  --config ~/.ai-core/mcp/tapio.json --repo ~/Developer/AI-Core
```

Requirements: Ollama serving the approved model on loopback; the
Tapio database running (the deterministic tools need it); and the
trusted knowledge configuration outside Git. Without `--config` and
`--repo` (or the `TAPIO_AI_CORE_MCP_CONFIG` / `TAPIO_AI_CORE_REPO`
environment variables) the session runs with deterministic tools only
and reports the knowledge gap explicitly. An unavailable local route
is an explicit, non-fatal message.

## Limitations

- The coordinated OpenAI handle protocol (`run_coordinated_agent`) is
  unchanged and remains bound to the accepted OpenAI providers; the
  local path uses the simpler `AgentModel` tool loop instead.
- `tool_choice: "required"` proved unreliable on the local server; the
  adapter does not depend on it. Forced-tool patterns use a named
  function choice.
- A cancelled request cannot stop the in-flight inference thread; the
  bounded `urllib` timeout and round limits keep the worst case finite.
- The local model is small; retrieval quality depends on evidence
  availability and the tool contracts, not only on orchestration.

## Recommended next milestone

Local Ollama remains a development path. The next milestone would be an
owner-reviewed decision on whether any local-provider behavior is
promoted toward the operational pilot, after further evaluation.

## Interactive diagnosis corrections

The first manual interactive test failed: the first question was denied
and follow-up questions lost their context. Diagnosis found and
corrected five distinct causes, all within the development session:

- **Retrieval indexing (AI-Core side).** Domain words were not indexed
  as searchable text, so domain-qualified queries such as "electricity
  contract" matched nothing; the derived index now prefixes each
  record's own body with its domains (schema version 3, deterministic
  rebuild). The AI-Core repository records this correction.
- **Grant mismatch (configuration, outside Git).** The development
  grant predated the evidence-gap and investigation tools; their
  denials aborted whole questions. A scoped, revocable search-only
  grant now also covers the collection-memory record types those
  read-only tools require. Individual record fetches remain denied
  without a read operation; the permission model is unchanged.
- **Tool contract clarity.** `knowledge_search` and the session policy
  now state the keyword semantics explicitly: every term must match,
  queries should be two or three core keywords, and an empty result
  warrants at most one retry with fewer terms or another language
  before naming the gap.
- **Context preservation.** Unfinished turns (timeouts, loop
  detection, round exhaustion, invalid finishes) now keep the question
  and an explicit unfinished marker in the conversation, so follow-up
  questions retain their antecedent even after a failed turn.
- **Bounded recovery.** A stale evidence citation is rejected once
  with feedback and a retry, a transient local inference error
  (malformed tool-call markup surfacing as an HTTP 5xx) is retried
  once with corrective feedback, and a turn that has made many tool
  calls is pressured once to finish. None of these raise the round
  limit or weaken the citation contract. Reasoning mode is enabled in
  the development launcher only; the model converged far more reliably
  with it on.

Verified with the authorized five-question electricity conversation in
one real local session: the current contract and its validity period,
VAT-inclusive pricing at the reduced rate, the monthly fee and the
supporting documents were all answered correctly from the verified
knowledge, with honest gap reporting and follow-up context preserved.
Regression coverage for context preservation, finish-rejection
recovery, transient provider retry and finish pressure was added to
the local development session suite.

## Interactive evaluation improvements (owner follow-up)

The owner's interactive test completed all 13 questions; basic knowledge
retrieval and follow-up context worked. The targeted findings were
addressed inside the versioned development session without redesigning
the agent, without question-specific hardcoding and without touching the
accepted pilot, its frozen hashes, the deterministic calculation
authority or the evidence provenance model. The changes also benefit the
shared Ask paths that reuse the same tool contracts.

- **Scenario tool contract.** `simulate_energy_scenario` failed repeatedly
  with `MODEL_TOOL_SCHEMA_ERROR` because the local model serialized the
  nested `scenario` argument as a JSON string and wrote decimal amounts
  as JSON numbers. The contract now normalizes both deterministically at
  the boundary (`ScenarioQuery`): a JSON-encoded string is decoded and a
  JSON number becomes its shortest decimal representation. The
  engine's binary-float guard is unchanged and nothing is reinterpreted.
  The schema descriptions now state the required scenario fields, units
  and the spot-source rules; `CostQuery.scope` states its exact values.
- **Corrective feedback and a repeated-failure bound.** A rejected tool
  call returns structured field paths, error types and schema-derived
  reasons (never values). After two consecutive unsuccessful calls to
  one tool in a turn, further calls to that tool are refused without
  execution until a different tool succeeds (`TOOL_FAILURE_LIMIT`); a
  success resets the counters. The refusal is recorded as a named gap and
  the turn still completes.
- **Temporal grounding.** Every turn's policy states the current local
  calendar date, and relative expressions ('current', 'this month',
  'latest') must be grounded in it, never in the latest period present in
  the data. Coverage failures now carry the aggregate measurement window
  as safe corrective details, so the model can distinguish "no data for
  the requested period" from "an alternative period is available" and
  report both explicitly.
- **Follow-up consistency.** The policy requires a follow-up to keep the
  subject and period of the previous turn unless the owner names a new
  one, and to retrieve relevant saved comparisons and historical evidence
  before reporting information unavailable, preserving their original
  assumptions and scope.
- **First-class outcomes.** `finish_local_answer` carries an `outcome`:
  ANSWERED, PARTIAL (with clearly named gaps), ALTERNATIVES
  (plausible evidence-backed alternatives) or CLARIFICATION (one
  targeted question). A clarification turn is a successful outcome; the
  owner's reply continues the same investigation without the original
  question being repeated. The outcome is recorded in the result and in
  the conversation history.
- **No unsupported interpretations.** The policy forbids adding an
  interpretation the source does not make: a document recording
  VAT-inclusive pricing and a percentage does not establish that the
  percentage is a reduced or standard rate; the model states what is
  documented and names the gap.

### Verification

- Hermetic evaluation: 21/21 checks, including schema-feedback recovery,
  the repeated-failure refusal, local-calendar grounding and the
  clarification continuation.
- Full regression suite: 1478 passed, 221 skipped; the 10 failures are
  identical to the pristine baseline (verified by stashing the changes).
- Real evaluation (owner-authorized, permanent store + Tapio database):
  16/16 checks; 6 of 7 questions completed with outcomes recorded (the
  pristine baseline completed 5 of 7; the comparative-period questions
  that previously exhausted the rounds now complete with named gaps),
  warm latency 3–50 s. The remaining unfinished question is the broad
  evidence-inventory question, which still exhausts the bounded rounds.
- Multi-turn conversation (owner-authorized, local only, never
  committed): the current contract is grounded in today's calendar date;
  the January 2025 hypothetical is computed by the deterministic scenario
  tool with the tariff-coverage gap named; the savings follow-up stays on
  January 2025, distinguishes the contract actually in force that month
  and reports the supplier-scope saving with its limitations; the VAT
  question correctly refuses to classify the documented percentage
  without evidence.

## Second owner follow-up: hypothetical authority and evidence escalation

The owner's next interactive test surfaced two remaining issues, both
addressed in the same versioned development session. The deterministic
calculation authority, the evidence provenance model, the permissions and
the accepted pilot are unchanged; the changes are additive and generic.

- **Supplier-only hypotheticals are independent of grid coverage.** The
  scenario engine already prices a `supplier`-scope hypothetical from the
  measured consumption profile and the stated scenario terms alone; no
  historical grid tariff is ever consulted for that scope. The guarantee
  is now part of the contract: the `scenario` schema description states
  it, the policy states it, and a hermetic engine regression test pins
  it (an empty tariff set changes the supplier-scope result, while the
  same inputs fail for a scope that needs grid coverage).
- **Discrepancy investigation (corrected).** The first conclusion was
  wrong: the two figures represented different contract terms, not an
  arithmetic error and not an undocumented consumption figure. The
  hypothetical was priced from terms supplied to the simulation, while
  the owner's figure followed from the human-verified current contract's
  documented terms; re-pricing the same measured consumption under the
  verified contract's documented terms reproduces the owner's figure
  exactly. The pricing inputs were model-supplied scenario arguments:
  the contract requires both pricing fields, no default exists, and the
  evaluation fixtures use unrelated synthetic values. The retained
  structured audit records tool names and result counts but not argument
  values, so whether the question itself stated the hypothetical terms
  or they leaked from an earlier turn cannot be distinguished after the
  fact. The policy now requires every scenario pricing input to be
  traceable to its source — a price the owner explicitly states as a
  hypothetical, or the documented terms of a cited contract — and
  requires a mismatch to be named before a result is presented as the
  cost under a contract. Owner-defined hypothetical prices remain valid
  when the owner explicitly states them.
- **Evidence escalation before asking the owner.** The policy now
  requires escalating through the authorized tools registered for the
  session before asking the owner: deterministic Tapio tools for
  original document and invoice details, knowledge tools for indexed
  derivatives, lookups, investigations and known gaps, and any
  mail-retrieval tools registered for the session. When meaningful
  uncertainty remains after escalation, the session asks one targeted
  question instead of guessing.
- **Billing periods are projected from the source document.** The gap
  that motivated the escalation finding was real: the invoice summary
  exposed the invoice date but not the billing period, so a period
  question could not be answered from the deterministic tools.
  `InvoiceSummary` now carries the billing periods documented with the
  source invoice (additive, defaulting to empty; undocumentable or
  malformed entries are skipped, duplicates collapse, and an invoice
  date is never presented as a billing period). The policy states the
  same distinction.

### Verification

- Hermetic evaluation: 24/24 checks, including the escalation policy,
  the billing-period distinction and the supplier-scope independence
  wording.
- Full regression suite: the failure set is identical to the pristine
  baseline (the 10 known pre-existing failures); all new tests pass.
- Live multi-turn conversation (owner-authorized, local only, never
  committed): the supplier-only hypothetical completes with the
  deterministic figure and its explicit components, naming the excluded
  grid components; the billing-period question is answered from the
  source documents through the deterministic invoice tools without
  asking the owner, distinguishing the invoice date from the billing
  period; the discrepancy question reported the tool figure as
  authoritative and identified the consumption figure the owner's number
  would imply, but its conclusion was later corrected: the owner's figure
  followed from the verified current contract's documented terms, and
  the policy now requires the input-traceability and mismatch checks
  described above.

## Graphical local Ask (pilot workspace)

### Scope and architecture

The versioned LOCAL_DEV_V1 session is now available in the graphical Ask
workspace in addition to the interactive REPL. The integration is
additive: `tapio/pilot/local_ask.py` holds one long-lived local session
behind the loopback pilot API and reuses the existing boundaries
unchanged — the verified local Ollama route, Tapio's deterministic
registry tools, the optional AI-Core knowledge boundary and the shared
evidence ledger. The accepted OpenAI configuration, its frozen hashes
and the frozen baseline are untouched, and the accepted engine path
never reads the local session.

- `GET /pilot/local/status` — provider, verified-route and knowledge
  configuration state; never carries question or answer content.
- `POST /pilot/local/ask` — one bounded, cancellable turn; returns the
  answer, conversational outcome, evidence citations, named gaps,
  rounds and latency.
- `POST /pilot/local/new` — discards the local conversation.
- `POST /pilot/local/cancel` — cancels the in-flight turn; the cancelled
  turn keeps its subject so follow-ups retain their antecedent.

The Ask page offers a provider choice (local Qwen4 preferred; the
accepted OpenAI engine remains selectable). Switching providers resets
the visible conversation and discards the server-side local
conversation, so no private context is carried across providers. All
routes stay behind the existing loopback-only, pilot-mode gate. Newly
imported transactions are visible to the assistant on the next
question: the deterministic tools open a fresh read-only database
session per query.

### Launch

```bash
# terminal 1: local inference
ollama serve

# terminal 2: pilot workspace with the knowledge boundary
TAPIO_AI_CORE_MCP_CONFIG=~/.ai-core/mcp/tapio.json \
TAPIO_AI_CORE_REPO=~/Developer/AI-Core \
  scripts/start_pilot.sh
# open http://127.0.0.1:8011/app/ask and choose "Local Qwen4"
```

Without the knowledge environment variables the session runs with
deterministic tools only and reports the knowledge gap explicitly.

### Verification

- Hermetic: `apps/api/tests/test_local_ask.py` covers response mapping,
  follow-up context, new-conversation reset, cancellation, cloud-model
  refusal, pilot-mode gating and content-free status; the session suite
  covers the interrupted-turn hook. Hermetic evaluation: 26/26 checks.
- Live evaluation against the running verified route: 5/5 checks.
- Full regression suite: the failure set is identical to the pristine
  baseline (11 known pre-existing failures); all new tests pass.
- Owner-authorized local real-data testing through the graphical
  endpoint (aggregate results only, never committed): a multi-turn
  conversation completed with deterministic and knowledge citations;
  the cancel and new-conversation controls behaved as specified; one
  compound comparison question exhausted the bounded rounds and was
  reported as MAX_ROUNDS rather than an invented answer.
