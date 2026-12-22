"""Winter invoice estimate and reported December routing/selection regressions."""

import asyncio
from datetime import date
from decimal import Decimal
from types import SimpleNamespace

from tapio.pilot import discount_estimate as discount
from tapio.pilot import planned_answers as answers
from tapio.pilot.query_plan import QueryPlan, explicit_periods, validate_plan


def bill(year, month, factor=1):
    p = discount.period(year, month, month)
    net, tax, vat = Decimal(100) * factor, Decimal(20) * factor, Decimal("25.5")

    def line(name, value):
        v = discount.cents(value * vat / 100)
        return dict(
            description=name,
            net_amount_eur=str(value),
            vat_amount_eur=str(v),
            gross_amount_eur=str(value + v),
            vat_rate=str(vat),
        )

    items = [line("Perusmaksu", net), line("Sähkövero (veroluokka 1)", tax)]
    return dict(
        source="Email PDF attachment",
        vendor="Elenia Verkko Oyj",
        invoice_number=f"{year}{month:02}",
        date=f"{year}-{month + 1:02}-02",
        energy=[dict(period_start=str(p.date_from), period_end=str(p.date_to))],
        subtotal_eur=str(net + tax),
        vat_eur=str((net + tax) * vat / 100),
        total_eur=str((net + tax) * (1 + vat / 100)),
        line_items=items,
    )


def terms():
    return dict(
        year=2027, discount=Decimal(95), record=dict(source="Gmail read-only"), quotes=["Source"]
    )


def baseline():
    return discount.baseline_plan("estimate bills", terms(), date(2026, 12, 2))


def test_two_year_monthly_mean_keeps_tax_and_recalculates_vat():
    records = [
        bill(year, month, factor)
        for year, factor in [(2025, 1), (2026, 2)]
        for month in range(1, 5)
    ]
    result = discount.estimate(terms(), baseline(), records)
    details = result.optional_details["discount_estimate"]
    assert details["baseline_years"] == [2025, 2026]
    assert not details["missing_months"]
    assert details["estimate_eur"] == "188.28"
    first = details["months"][0]
    assert first["estimate_eur"] == "47.07"
    assert first["electricity_tax_net_eur"] == "30.00"
    assert first["discounted_network_net_eur"] == "7.50"
    assert [r["estimate_eur"] for r in first["years"]] == ["31.38", "62.75"]
    assert len(result.supporting_records) == 9


def test_missing_year_does_not_create_single_year_mean_or_zero():
    result = discount.estimate(terms(), baseline(), [bill(2026, 1)])
    assert result.optional_details["discount_estimate"]["estimate_eur"] is None
    assert "2025-01" in result.optional_details["discount_estimate"]["missing_months"]
    assert result.failure_category == "PARTIAL_PERIOD_COVERAGE"


def test_may_invoice_is_april_consumption_and_duplicate_not_double_counted():
    b = bill(2026, 4)
    assert discount.calculate_bill(b, baseline(), Decimal(95))["month"] == 4
    assert len(discount.calculations([b, b], baseline(), terms())) == 1
    other = {**b, "invoice_number": "other-account"}
    assert not discount.calculations([b, other], baseline(), terms())


def test_unreconciled_or_unrecognized_charges_rejected():
    b = bill(2026, 1)
    assert discount.calculate_bill({**b, "total_eur": "1"}, baseline(), Decimal(95)) is None
    b["line_items"][0]["description"] = "Unknown adjustment"
    assert discount.calculate_bill(b, baseline(), Decimal(95)) is None


def test_estimate_reads_local_bills_without_model_or_unnecessary_mail(monkeypatch, tmp_path):
    record = dict(source="Gmail read-only", reference="notice", subject="Elenia discount")
    monkeypatch.setattr(discount, "notice", lambda emails: terms())
    monkeypatch.setattr(
        discount, "local_bills", lambda p: [bill(y, m) for y in (2025, 2026) for m in range(1, 5)]
    )

    async def forbidden(*args, **kwargs):
        raise AssertionError("Complete local bills need no model/mail/PDF call")

    monkeypatch.setattr(answers, "supporting_mail", forbidden)
    monkeypatch.setattr(answers, "analyze_attachments", forbidden)
    monkeypatch.setattr(answers, "interpret_documents", forbidden)
    p = QueryPlan(intent="ATTACHMENT_ANALYSIS", action="ANALYZE_ATTACHMENTS")
    result = asyncio.run(
        answers.execute(
            SimpleNamespace(), p, "Calculate from this email", dict(records=[record]), tmp_path
        )
    )
    assert result.optional_details["discount_estimate"]["estimate_eur"] == "125.52"


def test_finnish_november_stays_november():
    periods = explicit_periods("Etsi kaikki Elenian sähköpostit Marraskuu 2026", date(2026, 12, 2))
    assert periods == [discount.period(2026, 11, 11)]


def test_car_request_excludes_fuel_and_does_not_limit_to_generic_insurance():
    q = (
        "Can you find how much I paid for the car in 2025 and 2026 separately. "
        "Insurance, taxes, katsastus. Not fuel"
    )
    p = validate_plan(
        q,
        QueryPlan(
            intent="PERIOD_COMPARISON", categories=["INSURANCE", "FUEL"], concepts=["insurance"]
        ),
    )
    assert p.concepts == ["vehicle"] and not p.categories
    assert any(e.category == "FUEL" for e in p.exclusions)


def test_overlapping_merchant_terms_do_not_repeat_the_same_payment():
    p = QueryPlan(
        intent="PERIOD_COMPARISON",
        action="COMPARE",
        metric="OUTFLOW",
        merchants=["Katsastus", "A-katsastus"],
        periods=[discount.period(2026)],
    )
    row = dict(
        counterparty="A-katsastus Oy",
        booking_date="2026-03-01",
        amount="-50",
        currency="EUR",
        category="MAINTENANCE",
        business_context="PERSONAL",
    )
    result = answers.transaction_answer(p, [row], [])
    groups = [s for s in result.relevant_breakdown if "payments)" in s]
    assert len(groups) == 1 and "A-katsastus Oy" in groups[0]


def test_elenia_printed_rounding_preserves_gross_and_rejects_larger_errors():
    from tapio.pilot.invoice_rounding import elenia_rounding

    pages = [
        "Elenia Verkko Oyj\nLaskun numero Laskun päivämäärä\n12345678 2.4.2026\n"
        "Eräpäivä 22.4.2026 Euro 131,33\nArvonlisäveroton summa 104,65\n"
        "Lasku sisältää 25,5 % arvonlisäveroa 26,68",
        "Käyttöpaikka 123456789012345678, example\nKULUTUSLASKU\n"
        "Verkkopalvelu Elenia Verkko Oyj, Vuodenaikasiirto 3x25 A\n1.3.2026 - 31.3.2026\n"
        "Perusmaksu 1,00 kk 47,10 ¤/kk 37,53 9,57 47,10 ¤\n"
        "Talviarkipäiväsiirto 597,19 kWh 5,56 snt/kWh 26,45 6,75 33,20 ¤\n"
        "Muun ajan siirto 610,95 kWh 2,76 snt/kWh 13,44 3,43 16,87 ¤\n"
        "Sähkövero (veroluokka 1) 1 208,14 kWh 2,83 snt/kWh 27,22 6,94 34,16 ¤\n"
        "YHTEENSÄ 104,65 26,68 131,33 ¤",
    ]
    record = elenia_rounding(pages)
    assert record["rounding_net_eur"] == "-0.01"
    assert record["rounding_vat_eur"] == "0.01"
    value = discount.calculate_bill(record, baseline(), Decimal(95))
    assert value["estimate_eur"] == "39.02" and value["baseline_eur"] == "131.33"
    assert elenia_rounding([pages[0], pages[1].replace("104,65 26,68", "104,67 26,66")]) is None
    assert elenia_rounding([pages[0].replace("131,33", "131,34"), pages[1]]) is None


def test_exclude_fuel_cannot_be_readded_as_a_positive_category():
    p = validate_plan(
        "Show insurance payments, exclude fuel",
        QueryPlan(intent="TRANSACTION_SEARCH", categories=["INSURANCE", "FUEL"]),
    )
    assert p.categories == ["INSURANCE"]
    assert any(e.category == "FUEL" for e in p.exclusions)
