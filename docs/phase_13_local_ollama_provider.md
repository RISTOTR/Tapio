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
