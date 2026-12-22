"""Reported December comparisons: preserve financial, review and meter evidence."""

import asyncio
from datetime import date
from decimal import Decimal
from types import SimpleNamespace
from uuid import uuid4

import pytest

from apps.api.app.domain.models import Transaction
from tapio.pilot import planned_answers as answers
from tapio.pilot import planned_retrieval as retrieval
from tapio.pilot.query_plan import QueryPlan, period
from tapio.pilot.workspace_answers import response


def plan(metric="NET"):
    return QueryPlan(
        intent="PERIOD_COMPARISON",
        action="COMPARE",
        metric=metric,
        categories=["ELECTRICITY", "GRID_DISTRIBUTION"],
        periods=[period(2025, 11, 11), period(2026, 11, 11)],
    )


def bank_rows(monkeypatch):
    pairs = []
    for year, amount, reviewed, merchant in [
        (2025, "-98.03", True, "Supplier"),
        (2026, "-104.20", False, "Supplier"),
        (2026, "-500", False, "Unrelated"),
    ]:
        tx = Transaction(
            id=uuid4(),
            booking_date=date(year, 11, 24),
            amount=Decimal(amount),
            currency="EUR",
            normalized_counterparty=merchant,
            source_file="synthetic.csv",
        )
        review = (
            SimpleNamespace(
                id=uuid4(),
                review_status="REVIEWED",
                confirmed_category="ELECTRICITY",
                confirmed_business_context="PROPERTY",
            )
            if reviewed
            else None
        )
        pairs.append((tx, review))
    monkeypatch.setattr(retrieval, "current_classified_transactions", lambda *a: pairs)
    return retrieval.transactions(SimpleNamespace(execute=lambda *a: []), plan())


def test_unreviewed_payment_visible_without_reclassification(monkeypatch):
    records, gaps = bank_rows(monkeypatch)
    assert len(records) == len(gaps) == 1
    assert gaps[0]["category"] == "UNKNOWN"
    assert gaps[0]["classification_gap"]
    result = answers.transaction_answer(plan(), records, gaps)
    assert "-98.03 EUR" in result.answer and "-104.20 EUR" in result.answer
    assert "unreviewed" in result.answer and "zero spending" in result.answer
    assert result.failure_category == "PARTIAL_PERIOD_COVERAGE"
    assert len(result.supporting_records) == 2


@pytest.mark.parametrize("metric", ["NET", "SOLAR_EXPORT"])
def test_mixed_comparison_and_automatic_missing_month_email(monkeypatch, tmp_path, metric):
    records, gaps = bank_rows(monkeypatch)
    monkeypatch.setattr(answers, "load_transactions", lambda p: (records, gaps))

    def energy(p):
        assert not p.categories and not p.merchants and p.metric == "SOLAR_EXPORT"
        return [
            dict(
                source="Local energy readings",
                date_from="2025-11-01",
                date_to="2025-11-30",
                total="12.500",
            )
        ], ["2026-11-01 to 2026-11-30"]

    monkeypatch.setattr(answers, "load_energy", energy)
    checked = []

    async def mail(pilot, p, rows, unresolved, directory):
        checked.append(p)
        assert p.periods == [period(2026, 11, 11)] and p.merchants == ["Supplier"]
        assert not rows and not unresolved
        return [dict(source="Gmail read-only", reference="invoice")], [], []

    async def attachments(*args):
        return response("Invoice", records=[dict(source="Email PDF attachment", total="104.20")])

    monkeypatch.setattr(answers, "supporting_mail", mail)
    monkeypatch.setattr(answers, "analyze_attachments", attachments)
    result = asyncio.run(
        answers.execute(
            None,
            plan(metric),
            "Compare november 2025 vs november 2026 electricity, "
            "electricity grid and solar outcome",
            None,
            tmp_path,
        )
    )
    assert len(checked) == 1
    assert "-104.20 EUR" in result.answer and "12.500 kWh" in result.answer
    assert "2026-11-01 to 2026-11-30: no measured coverage" in result.answer
    assert result.failure_category == "PARTIAL_PERIOD_COVERAGE"
    assert any(r["source"] == "Email PDF attachment" for r in result.supporting_records)
    assert any("solar revenue" in s for s in result.limitations)


def test_comparison_mail_checks_both_full_months(monkeypatch, tmp_path):
    records, gaps = bank_rows(monkeypatch)
    p = plan()
    p.merchants = ["Supplier", "Grid"]
    searches = []

    async def lookup(search, directory):
        searches.append(search.query)
        return [], False

    monkeypatch.setattr(answers, "gmail_lookup", lookup)
    asyncio.run(answers.supporting_mail(None, p, records, gaps, tmp_path))
    assert len(searches) == 4
    assert sum("after:2026/11/01 before:2026/12/01" in q for q in searches) == 2


def test_empty_category_uses_historical_sender_for_mail(monkeypatch, tmp_path):
    def transactions(p):
        return ([], []) if p.periods else ([dict(counterparty="Supplier")], [])

    monkeypatch.setattr(answers, "load_transactions", transactions)

    async def mail(pilot, p, *args):
        assert p.merchants == ["Supplier"]
        return [], ["Gmail authorization unavailable. This is not a no-match result."], []

    monkeypatch.setattr(answers, "supporting_mail", mail)
    result = asyncio.run(
        answers.execute(None, plan(), "Compare electricity payments", None, tmp_path)
    )
    assert any("authorization unavailable" in s for s in result.limitations)
    assert result.failure_category != "GMAIL_EVIDENCE_NOT_FOUND"


def test_unrelated_meter_filter_remains_rejected(tmp_path):
    p = plan("SOLAR_EXPORT")
    p.categories = ["GROCERIES"]
    result = asyncio.run(answers.execute(None, p, "Compare grocery solar export", None, tmp_path))
    assert result.failure_category == "INTERPRETATION_FAILED"


def test_partial_comparison_retains_followup_selection(monkeypatch, tmp_path):
    from apps.api.tests.test_ask_conversation_focus import History
    from tapio.pilot.conversation import load_previous

    records, gaps = bank_rows(monkeypatch)
    monkeypatch.setattr(answers, "load_transactions", lambda p: (records, gaps))

    async def mail(*args):
        return [], ["No email evidence available"], []

    async def planner(*args, **kwargs):
        return plan()

    monkeypatch.setattr(answers, "supporting_mail", mail)
    pilot = SimpleNamespace(
        history=History(tmp_path), model_factory=lambda p: SimpleNamespace(usage=[])
    )
    result = asyncio.run(
        answers.answer_planned(pilot, "Compare electricity payments", planner=planner)
    )
    saved = load_previous(pilot.history, result.session.id)
    assert result.failure_category == "PARTIAL_PERIOD_COVERAGE"
    assert len(saved["focus"]["records"]) == 2


def test_missing_meter_intervals_preserve_other_months(monkeypatch):
    from data_pipeline.energy_cost.types import CostError

    class Queries:
        def __init__(self, **kwargs):
            pass

        def energy(self, p):
            if p.date_from.year == 2026:
                raise CostError("MISSING_OR_EXTRA_ENERGY_INTERVAL")
            return SimpleNamespace(
                date_from=p.date_from,
                date_to=p.date_to,
                model_dump=lambda **kw: dict(
                    date_from=str(p.date_from), date_to=str(p.date_to), total="5.50"
                ),
            )

    monkeypatch.setattr(retrieval, "Queries", Queries)
    rows, missing = retrieval.energy(plan("SOLAR_EXPORT"), None)
    assert len(rows) == len(missing) == 1
    assert "2026-11" in missing[0]
    result = answers.energy_answer(plan("SOLAR_EXPORT"), rows, missing)
    assert "5.500 kWh" in result.answer
    assert result.failure_category == "PARTIAL_PERIOD_COVERAGE"


def test_automatic_pdf_budget_prioritizes_invoices(monkeypatch, tmp_path):
    monkeypatch.setattr(answers, "load_transactions", lambda p: ([], []))
    p = plan()
    p.merchants = ["Supplier"]
    messages = [
        dict(source="Gmail read-only", reference=str(i), subject=subject)
        for i, subject in enumerate(["New terms", "Price announcement", "Lasku 123", "Invoice 456"])
    ]

    async def mail(*args):
        return messages, [], []

    async def attachments(pilot, question, selected):
        assert [m["reference"] for m in selected] == ["2", "3"]
        return response(
            "Invoices",
            records=[
                dict(
                    source="Email PDF attachment",
                    vendor="Supplier",
                    total_eur="42.50",
                    date="2026-11-02",
                )
            ],
        )

    monkeypatch.setattr(answers, "supporting_mail", mail)
    monkeypatch.setattr(answers, "analyze_attachments", attachments)
    result = asyncio.run(answers.execute(None, p, "Compare electricity payments", None, tmp_path))
    assert "42.50 EUR" in result.answer
    assert sum(r.get("source") == "Gmail read-only" for r in result.supporting_records) == 4
