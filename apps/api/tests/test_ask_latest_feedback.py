"""November feedback: exercise meaning, saved scope, and source selection."""

import asyncio
from contextlib import asynccontextmanager
from types import SimpleNamespace

import pytest

from apps.api.tests.test_ask_conversation_focus import History
from tapio.pilot import evidence_routing
from tapio.pilot import planned_answers as answers
from tapio.pilot.conversation import followup_plan, load_previous
from tapio.pilot.planned_retrieval import included
from tapio.pilot.query_plan import Constraint, QueryPlan, explicit_periods, validate_plan
from tapio.pilot.workspace_answers import response


def row(key, category="OTHER", context="FORESTRY", day="2025-01-03"):
    return dict(
        transaction_id=key,
        booking_date=day,
        category=category,
        business_context=context,
        counterparty="Example Society",
        amount="-10",
        currency="EUR",
        supporting_evidence=[],
        payment_reference="",
    )


def test_bill_month_shared_across_comparison_years():
    from datetime import date

    periods = explicit_periods(
        "compare my november bill 2025 vs 2026 of Supplier and Grid separately", date(2026, 11, 26)
    )
    assert [(str(p.date_from), str(p.date_to)) for p in periods] == [
        ("2025-11-01", "2025-11-30"),
        ("2026-11-01", "2026-11-30"),
    ]


def test_contract_topic_constraint_does_not_block_accepted_facts():
    p = validate_plan(
        "When does my electricity contract end?",
        QueryPlan(
            intent="DOCUMENT_LOOKUP",
            constraints=[
                Constraint(field="concepts", text="When does my electricity contract end?")
            ],
        ),
    )
    assert not p.clarification and not p.concepts
    assert p.evidence_requirements == ["CONTRACT"]


def test_negative_travel_classification_checks_evidence_not_positive_label():
    p = validate_plan(
        "Find transactions that look like forestry travel but are not classified as TRAVEL.",
        QueryPlan(
            intent="TRANSACTION_SEARCH",
            categories=["TRAVEL"],
            constraints=[
                Constraint(field="categories", text="not classified as TRAVEL"),
                Constraint(field="concepts", text="forestry travel"),
            ],
        ),
    )
    assert not p.categories and p.concepts == ["travel"]
    assert included(row("other"), p)
    assert not included(row("travel", "TRAVEL"), p)


def test_tax_candidates_exclude_tax_and_transfer_payments():
    p = validate_plan(
        "What forestry expenses from 2026 look relevant for tax?",
        QueryPlan(intent="TRANSACTION_SEARCH"),
    )
    assert not included(row("tax", "TAX", day="2026-01-03"), p)
    assert not included(row("transfer", "TRANSFER", day="2026-01-03"), p)
    assert included(row("expense", day="2026-01-03"), p)


def test_chained_exclusions_keep_latest_selection(monkeypatch, tmp_path):
    history = History(tmp_path)
    pilot = SimpleNamespace(history=history, model_factory=lambda p: SimpleNamespace(usage=[]))
    rows = [row("food", "GROCERIES"), row("personal", context="PERSONAL"), row("keep")]
    monkeypatch.setattr(
        answers, "load_transactions", lambda p: ([r for r in rows if included(r, p)], [])
    )

    async def planner(*args, **kwargs):
        return QueryPlan(intent="TRANSACTION_SEARCH")

    first = asyncio.run(answers.answer_planned(pilot, "Show transactions", planner=planner))
    second = asyncio.run(answers.answer_planned(pilot, "Exclude groceries.", first.session.id))
    third = asyncio.run(
        answers.answer_planned(pilot, "Exclude anything personal.", second.session.id)
    )
    assert not third.failure_category
    assert [r["transaction_id"] for r in third.supporting_records] == ["keep"]
    assert len(load_previous(history, third.session.id)["focus"]["plan"]["exclusions"]) == 2


def test_short_date_resolves_only_unique_saved_merchant_payment():
    p = validate_plan("Forestry expenses 2025", QueryPlan(intent="TRANSACTION_SEARCH"))
    previous = {
        "focus": {
            "plan": p.model_dump(mode="json"),
            "records": [row("jan"), row("later", day="2025-04-02")],
        }
    }
    question = "Find information of the payment in 01-03 Example Society. What was it?"
    result = followup_plan(question, previous)
    assert result.intent == "PAYMENT_PURPOSE" and not result.clarification
    assert str(result.periods[0].date_from) == "2025-01-03"
    previous["focus"]["records"].append(row("ambiguous", day="2025-03-01"))
    assert followup_plan(question, previous).clarification


def test_check_gmail_inherits_sender_and_year():
    p = validate_plan(
        "Find all Example emails in 2025",
        QueryPlan(intent="DOCUMENT_LOOKUP", merchants=["Example"], evidence_requirements=["EMAIL"]),
    )
    result = followup_plan(
        "there should be more. Can you check the gmail",
        {"focus": {"plan": p.model_dump(mode="json"), "records": []}},
    )
    assert result.merchants == ["Example"] and result.periods == p.periods
    assert result.intent == "DOCUMENT_LOOKUP" and not result.clarification
    assert QueryPlan(intent="DOCUMENT_LOOKUP", clarification="null").clarification is None


def test_email_listing_does_not_count_local_documents(monkeypatch, tmp_path):
    p = validate_plan(
        "Find all emails from Example in 2025",
        QueryPlan(intent="DOCUMENT_LOOKUP", merchants=["Example"]),
    )

    async def lookup(search, directory):
        assert search.max_results == 20
        return [dict(reference=str(i), source="Gmail read-only") for i in range(15)], False

    monkeypatch.setattr(answers, "gmail_lookup", lookup)
    monkeypatch.setattr(
        answers,
        "local_evidence",
        lambda *a: pytest.fail("Email listing must not count local documents"),
    )
    result = asyncio.run(
        answers.execute(None, p, "Find all emails from Example in 2025", None, tmp_path)
    )
    assert result.answer == "Found 15 matching emails."
    assert len(result.supporting_records) == 15 and not result.limitations


def test_gmail_adapter_reads_full_requested_result_set(monkeypatch, tmp_path):
    from integrations.gmail.models import Search

    calls = []

    def metadata(i):
        return dict(
            message_id=str(i),
            thread_id=str(i),
            sender="example@example.test",
            subject="Notice",
            message_date="2025-01-01",
            retrieved_at="2026-11-26T10:00:00Z",
            history_id="1",
        )

    class Client:
        async def call_tool(self, name, args):
            calls.append(name)
            data = (
                dict(items=[metadata(i) for i in range(15)], more_available=False, status="OK")
                if name == "gmail_search_messages"
                else dict(
                    **metadata(args["args"]["message_id"]),
                    body="Notice",
                    body_truncated=False,
                    attachments=[],
                    links=[],
                    content_hash="a" * 64,
                )
            )
            return SimpleNamespace(isError=False, structuredContent={"ok": True, "data": data})

    @asynccontextmanager
    async def connected():
        yield Client()

    monkeypatch.setattr(evidence_routing, "gmail_session", connected)
    result, limited = asyncio.run(
        evidence_routing.gmail_lookup(
            Search(query="from:Example after:2025/01/01 before:2026/01/01", max_results=20),
            tmp_path,
        )
    )
    assert len(result) == 15 and not limited
    assert calls.count("gmail_get_message") == 15
    assert result[0]["message_link"].endswith("/0")


def test_quoted_subjects_select_only_requested_attachments(monkeypatch, tmp_path):
    saved = dict(
        records=[
            dict(source="Gmail read-only", reference=str(i), subject=title)
            for i, title in enumerate(
                ["New connection terms", "Temporary price reduction", "Unrelated invoice"]
            )
        ]
    )
    question = (
        "Analyze if these New connection terms and Temporary price reduction "
        "change my price. Open the attached files"
    )

    async def analyze(pilot, question, selected):
        assert [r["reference"] for r in selected] == ["0", "1"]
        return response("Selected notices checked")

    monkeypatch.setattr(answers, "analyze_attachments", analyze)
    result = asyncio.run(
        answers.execute(None, QueryPlan(intent="ATTACHMENT_ANALYSIS"), question, saved, tmp_path)
    )
    assert {r["reference"] for r in result.supporting_records} == {"0", "1"}


def test_source_followup_keeps_contract_email(monkeypatch, tmp_path):
    p = QueryPlan(intent="DOCUMENT_LOOKUP", evidence_requirements=["CONTRACT"])
    saved = dict(
        focus=dict(
            plan=p.model_dump(mode="json"),
            records=[
                dict(
                    source="Stored email evidence",
                    reference="abc123",
                    subject="Contract confirmation",
                    date="2025-11-01",
                )
            ],
        )
    )
    question = "Can you show me the date of the email? or the contract"
    plan = followup_plan(question, saved)
    result = asyncio.run(answers.execute(None, plan, question, saved, tmp_path))
    assert "Contract confirmation" in result.answer and "2025-11-01" in result.answer
    assert result.supporting_records[0]["message_link"].endswith("/abc123")


def test_separate_supplier_comparison_does_not_merge_totals():
    p = validate_plan(
        "compare my november bill 2025 vs 2026 of Supplier and Grid separately",
        QueryPlan(intent="PERIOD_COMPARISON", merchants=["Supplier", "Grid"], metric="OUTFLOW"),
    )
    rows = [
        dict(row("s", day="2025-11-01"), counterparty="Supplier", amount="-10"),
        dict(row("g", day="2025-11-02"), counterparty="Grid", amount="-20"),
    ]
    result = answers.transaction_answer(p, rows, [])
    assert any("Supplier: 10.00 EUR" in line for line in result.relevant_breakdown)
    assert any("Grid: 20.00 EUR" in line for line in result.relevant_breakdown)
    assert any("bank booking dates" in line for line in result.limitations)


def test_short_payment_followup_updates_focus_for_next_receipt_question(monkeypatch, tmp_path):
    history = History(tmp_path)
    pilot = SimpleNamespace(history=history, model_factory=lambda p: SimpleNamespace(usage=[]))
    rows = [row("chosen"), row("other", day="2025-04-02")]
    monkeypatch.setattr(
        answers, "load_transactions", lambda p: ([r for r in rows if included(r, p)], [])
    )

    async def planner(*args, **kwargs):
        return validate_plan("Forestry expenses 2025", QueryPlan(intent="TRANSACTION_SEARCH"))

    async def mail(*args):
        return [], ["No verified receipt."], []

    monkeypatch.setattr(answers, "supporting_mail", mail)
    first = asyncio.run(answers.answer_planned(pilot, "Forestry expenses 2025", planner=planner))
    second = asyncio.run(
        answers.answer_planned(
            pilot, "What was the payment 01-03 Example Society?", first.session.id
        )
    )
    assert not second.failure_category
    focus = load_previous(history, second.session.id)["focus"]
    assert [r["transaction_id"] for r in focus["records"]] == ["chosen"]
    third = asyncio.run(
        answers.answer_planned(pilot, "Which of those have receipts?", second.session.id)
    )
    assert [r["transaction_id"] for r in third.supporting_records] == ["chosen"]
