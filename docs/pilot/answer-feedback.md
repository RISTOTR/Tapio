# Ask feedback implementation review

All 73 saved Answer feedback items were inspected with their original questions and responses. The per-item classification and rationale are private in `data/interim/import_workspace/feedback-review.json`; original feedback files are unchanged.

| Classification | Items |
| --- | ---: |
| No longer applicable, including positive feedback and superseded failures | 38 |
| Actionable answer-quality issue | 15 |
| Suggestion requiring broader architecture | 3 |
| Provenance/presentation issue | 7 |
| Evidence-routing issue | 6 |
| Actionable UX issue | 1 |
| Bug | 3 |

Implemented changes:

- Finance aggregates and period comparisons overlay current authoritative human revisions instead of relying exclusively on legacy labels. Category and context remain independent, including corrections.
- Explicit bilingual vocabulary covers pharmacy, restaurants, road fees, tax and building supplies. Finnish payment syntax is separated from source evidence terms; the observed typo in “transactions” is accepted. Date constraints remain bounded.
- A single-period question about both electricity suppliers runs two separate existing deterministic bank queries. Values are never combined using model arithmetic.
- Solar and electricity-bill questions use local energy readings or invoices, then existing document/knowledge and read-only Gmail tools when evidence is insufficient. Supplier and period scope are explicit. Exported electricity is distinguished from total panel generation. Invoice dates are distinguished from bank payment dates. Candidate email evidence never becomes a verified invoice amount automatically.
- The previous saved question provides bounded follow-up scope for tax payments. Supporting rows show dates, amounts and provenance. Ambiguous context asks for clarification. The UI exposes a fresh-question action and clearer feedback wording.

Existing merchant identity resolution, direct answers, expandable evidence, coverage limitations, source visibility, conditional Gmail routing and tax caution remain in place.

Deferred intentionally: a comprehensive multi-domain Summary, automatic durable learning from feedback, inferred complete statement coverage, automatic tax conclusions, and calculating energy totals from unvalidated email/attachment candidates. Feedback alone cannot authorize a USER_RULE or semantic knowledge change. Bank expenses remain bank cash flow; unpaid emailed invoices are not silently added to paid expenses.

Regression checks exercise the implemented examples and the existing Ask, review, import and historical-source safeguards. Gmail fallback is tested through the existing tool boundary with synthetic evidence; verification does not send messages, import emails or mutate Gmail.

## November 26 follow-up review

Re-inspected all 30 feedback events from November 23–26, including seven new
November 26 events. The private per-item review and live verification artifacts
are under `data/interim/latest_feedback/`; original feedback is unchanged.

Corrected behavior:

- Short payment dates resolve against a unique merchant/payment in the saved
  selection. A successful narrowing becomes the focus of the next follow-up;
  ambiguous dates request clarification. Chained exclusions accept “anything
  personal” and retain prior exclusions.
- Contract-topic constraints no longer require a transaction concept. Literal
  provider `"null"` clarification values become null. November bill comparisons
  apply November to both stated years and show separate merchant payment totals.
- “Not classified as TRAVEL” excludes that classification and searches source
  evidence for travel terms. Tax-review expense requests exclude confirmed TAX
  and TRANSFER categories.
- Email listings count emails only, use the existing maximum of 20 per scoped
  search, and read the requested result set rather than silently selecting three.
  Remaining results beyond that limit are explicitly disclosed. “Check Gmail”
  retains the prior document sender and period.
- Quoted email subjects narrow attachment selection before downloads. Price-notice
  answers distinguish explicit no-price-impact statements from reduction notices
  and retain attributed passages from non-invoice PDFs. No account-specific tariff
  or saving is inferred. Source emails have visible, validated links and sender
  metadata in the result table; contract-source follow-ups retain the saved email.
- Requests to prove absence from Gmail or another bank source no longer execute
  positive filters that mean the opposite. Their unsupported comparison is explicit.

Verification: 14 new regressions plus existing Ask, conversation, evidence,
workspace and invoice tests; live planner checks passed for contract lookup,
November comparison, negative classification and email listing. Live read-only
Elenia searches returned 15 emails for 2025 and 15 for 2026, with no truncation.
A live selection check read three PDFs from exactly the two named notice emails.
Desktop/mobile Chrome checks verified source links, keyboard focus and page overflow.
The old acceptance fixture was updated with the import provenance field required
by the existing retrieval code.

Limits: not every historical answer was replayed live. Cross-domain questions
about electricity spending during unusually high solar-output months remain
unimplemented. Imported-source provenance does not establish bank country or
statement completeness. Bank-payment comparisons are not invoice-period
reconstructions, and notice text alone does not verify the owner's applicable tariff.

## General document reader — November 27, 2026

Selected email attachments now retain all extracted PDF pages in a private,
content-addressed text cache. General terms and price lists no longer need to
match an invoice parser. The reader uses PDF content reading order to reduce
column interleaving; the existing invoice parser retains layout extraction.
The reader also recovers the full normalized bodies of
the selected emails from the existing exact-message cache when available.

A separate document-reader interface produces structured interpretations with
source, page and exact quotation references. The response validator rejects
missing quotations and numeric literals absent from their citations. One
correction attempt is allowed per failed citation validation. If that still fails,
individually valid findings survive with an explicit partial-reading warning;
rejected findings are omitted. Partial readings are not cached. These checks prove
quotation provenance, not semantic entailment or the user's applicable tariff.
Invoice parsers and numerical comparisons remain separate; model interpretations
cannot accept knowledge, update tariffs or calculate personal savings.

Successful readings are cached by reader identity, question, source/text hashes
and reader version. Follow-ups referring to the selected documents reuse their
saved text without searching the mailbox again. Changed questions are analyzed
anew. Missing text, blank pages needing OCR, failed batches and processing limits
are disclosed. Limits remain three messages, six PDFs, 10 MB/40 pages per PDF,
and six 50,000-character batches (at most twelve reader calls including correction).
There is no OCR or visual chart interpretation in this change.

The current adapter uses Tapio's configured hosted model. A local Qwen adapter
can implement the same `DocumentReader` interface and validation boundary; local
inference is not installed or activated by this change, and there is no automatic
cloud fallback. Stored text and readings are durable candidate evidence, not
accepted account facts. Increasing RAM supports inference capacity; durable
memory depends on the disk-backed stores and retrieval behavior.

Verification: 137 focused tests passed; four environment-dependent tests were
skipped. Ruff and diff whitespace checks passed. The live hosted-model check
supplied both selected Elenia email bodies and all 12 PDF pages. It returned six
findings with valid citations and no failed/omitted batches, covering the terms
start date, customer action, temporary reduction and electricity-tax exclusion.
An identical-question replay reused the saved reading. Earlier live runs exposed
column-order quotation errors and an unsupported VAT interpretation; extraction
order and prompts were corrected, and a regression verifies that invalid claims
are omitted while independently valid claims survive with a partial warning.
This is a focused verification, not a guarantee of exhaustive clause coverage or
semantic correctness on arbitrary Finnish documents.

## Gmail recovery — November 27, 2026

The saved Google refresh token was rejected with `invalid_grant`. Interactive
renewal succeeded and the exact `gmail.readonly` grant was verified. A subsequent
live MCP lookup exposed a separate Google `403 accessNotConfigured` response:
the Gmail API must be enabled in the OAuth client's Cloud project. Repeating
consent cannot fix that service configuration.

Refresh/network outages and token-inspection rate limits or server failures now
remain API failures rather than being mislabeled as reconnect requirements.
Google service-disabled errors retain a distinct `GMAIL_API_DISABLED` code through
MCP and produce an enable-the-API explanation in email and attachment answers.
No Google error payloads or credentials are exposed to the model. Regression
coverage includes revoked grants, transient refresh failures, token-inspection
HTTP errors, and both Google service-disabled response formats.

## Latest-email follow-ups — November 27, 2026

Replayed the user's failed “Analyze the two latest emails” and November 25/19
follow-ups. These were incorrectly treated as new searches or ambiguous-year
requests. Latest-email analysis now deterministically selects dated messages from
the saved email selection, inherits its scope after failed turns, and bypasses the
paid planner and fresh mailbox search. Explicit ordinal dates must match the saved
messages; an unmatched date cannot silently select another email. Four real-history
replays selected exactly the intended two Elenia notices without network/model
calls. Seventy focused regression tests passed. This fixes the reported selection
failures; document interpretation itself can still call the configured reader.

## November 30 feedback review

Reviewed the ten feedback entries from November 27–30, including three new
November 30 reports. Recurring failures were confirmed in saved questions:
“open that email” discarded the contract source; named email analysis inherited
the old LIST action because generic pronouns were handled before analysis;
“Electricity contract ending” treated “ending” as a source keyword; direct
contract-date answers carried unrelated knowledge rows.

Corrected source-opening references, selected-email analysis intent precedence,
quoted subject fragments (including omission of a sender prefix), contract-ending
vocabulary, and direct-answer evidence filtering. Sixty focused tests and three
real-history routing replays passed without paid model calls or mailbox searches.

Still unresolved: quote-only document responses need better explanation quality,
and the requested January–April bill-based discount scenario has no validated
calculation implementation. Routing that request to the correct notice is not
completion of the savings calculation. The previous latest-email fix was too
narrow to address these other follow-up phrasings.

## December 1 import gate repair

The Import and analyze button was disabled because eight Ask/Gmail files changed
after the last persistent-review implementation verification. Live status reported
writes disabled with no pending imports. This was an implementation-verification
omission, not a rejected November CSV.

Ran 112 focused checks, including real import, duplicate/recovery and persistent
review operations in disposable PostgreSQL schemas; two browser tests were
explicitly deselected. Renewed the private verification record only for the known
changed files and new document-reader dependencies, preserving its previous
version and test-log hash. No source transactions, accepted baseline artifacts or
queue state were changed. Live `/app/import/status` now reports writes enabled.
Private evidence is under `data/interim/import_gate_repair/`. Future changes to
covered implementation files must include verification-record renewal after tests
and a live Import status check; restarting alone does not renew this record.

## December 1 provider failure diagnosis

The seven latest normal comparison questions failed before any plan was returned.
A minimal diagnostic request confirmed HTTP 429, `insufficient_quota`, with code
`credit_balance_exhausted`. The generic interpretation exception handler wrongly
asked the user to clarify already clear questions. Provider credit/rate/network
and authentication failures now report a provider problem; exhausted-credit
responses use a sanitized stable code, with no error payload or credentials
retained. Forty-three focused provider/planner/conversation tests passed. The
implementation verification was renewed for the tested change to preserve import
availability. Model-backed Ask remains unavailable until provider allowance is
restored; changing question wording cannot fix the exhausted balance.

Recovery completion: the initial restart exposed that the shared provider module
belongs to the frozen accepted core. Restored that module exactly and placed the
sanitized HTTP diagnostics in `tapio/pilot/provider_transport.py`, invoked by the
existing pilot adapter with its model/settings checks retained. Accepted-core
configuration verification and 44 focused tests passed. The review/import
verification record includes the new adapter and its final test-log hash.

### December 1: mixed comparisons and automatic missing-period evidence

Saved questions exposed three independent failures: a solar metric combined with bank
categories was rejected; imported unreviewed payments vanished from category answers;
and missing hourly readings raised an uncaught coverage exception. Ask now executes
payment and solar-export comparisons independently, reports incomplete meter periods,
and shows same-merchant unreviewed payments separately without confirming their labels.
Comparison answers present amounts and missing periods rather than only row counts.

Missing/unreviewed periods automatically trigger bounded read-only email searches, using
observed merchants (historical category matches when needed). Comparison searches cover
both full periods, with up to eight sender/period checks. Invoice subjects are prioritized
for the bounded PDF reader. Unvalidated PDF amounts remain explicitly unavailable;
email invoices never become proof of payment. Document differences no longer replace
payment comparison answers, and partial period results retain follow-up selections.

Validation: 80 focused Ask tests; 25 import/review integration tests in disposable schemas
(two browser tests deselected). Saved failed comparison replayed with real read-only bank,
Gmail and meter sources, without paid model calls. Both supplier PDFs retrieved; one parsed
invoice amount, one text-only PDF. November 2026 meter coverage remains unavailable.
Private evidence and logs: `data/interim/ask_mixed_repair/`. No review labels were changed.

### December 2: discount-email selection and impact follow-up

Latest saved attempts revealed that a displayed exact email date explicitly returned an
empty selection, while a partial document reading was not eligible conversation focus.
Impact questions using “it” also bypassed the cached document reader. Exact named dates
now filter saved message dates, partial document readings remain usable context, and
pronoun-based explanation/impact questions reuse cached source text after failed turns.
Unrelated “it” questions do not invoke document reading.

Document reader V4 asks for translated explanations with original-language quotations in
citations, and keeps internal citation-repair feedback out of the user's missing-information
list. The repair request includes the prior candidate and distinguishes explanation from
quotation fields. Source quotation and numeric checks remain unchanged.

Validation: 83 focused tests. Replayed the real saved failure against the cached discount
email and both tariff PDFs with a bounded reader (two calls). The response now explains
bill timing, charge distinctions and the notice's examples in English. One finding still
failed citation validation and was omitted; this remains an explicitly partial reading.
This does not implement a personal bill forecast or establish an account's current tariff.
Private results: `data/interim/discount_followup_repair/`.

### December 2: two-year winter invoice estimate and remaining feedback

The document reader could explain the notice but had no calculator/data-retrieval path.
Selected Elenia discount questions now retrieve imported invoices, then missing invoice
PDFs through the existing read-only Gmail connection. The deterministic calculation uses
January–April consumption periods in 2025 and 2026 for the 2027 notice, as requested.
February–May email searches locate bills covering those consumption months. The model
neither supplies numbers nor performs arithmetic. All four paired months are required
for a complete total; missing/ambiguous months are explicitly unavailable.

Each historical invoice scenario discounts the printed network lines excluding tax by
the notice's source-verified percentage, retains electricity tax, and recalculates VAT
at the printed rate. Matching monthly scenarios are averaged and rounded to cents.
This averages historical bill scenarios (including price differences), not weather-normalized
consumption or forecast 2027 prices. Source bills and their line items remain visible.

March invoices in both years exposed compensating one-cent net/VAT summary rounding.
A separate read-only adapter accepts only bounded net/VAT differences, exact gross
reconciliation, known line types and validated quantity/rate arithmetic. The accepted
import parser is unchanged. Mean-component rounding adjustments are disclosed.

Other fixes: Finnish month names preserve the requested month; negative fuel filters
are not re-added as positive categories; vehicle queries use explicit source terms and
retain existing category/context groupings, with generic insurance/tax/maintenance
unresolved until vehicle purpose is evidenced. Overlapping merchant query terms group
payments once by recorded counterparty. General price-list PDFs no longer create an
empty invoice-comparison panel. No classification taxonomy or accepted labels changed.

Validation: 94 focused tests; real read-only retrieval plus all eight cached invoices.
Full monthly means: 72.66, 67.68, 41.14, 33.49 EUR; total 214.97 EUR. Private supporting
records, calculations and test logs: `data/interim/december_feedback/`. No paid model calls.
