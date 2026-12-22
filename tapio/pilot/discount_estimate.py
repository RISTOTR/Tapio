"""Deterministic winter-invoice scenario; no model arithmetic or accepted-data writes."""

import calendar
import re
from datetime import datetime
from decimal import ROUND_HALF_UP, Decimal
from zoneinfo import ZoneInfo

from sqlalchemy import select

from apps.api.app.domain.models import Document, EnergyBillDetails, Invoice, InvoiceLine
from tapio.pilot.config import readonly_engine, readonly_session
from tapio.pilot.document_text import email_text, store_text
from tapio.pilot.query_plan import QueryPlan, period
from tapio.pilot.workspace_answers import response

NETWORK_LINES = {"Perusmaksu", "Talviarkipäiväsiirto", "Muun ajan siirto", "Tuotannon siirto"}


def requested(question):
    return bool(re.search(r"\b(?:calculat\w*|estimat\w*|arvio\w*|laske\w*)\b", question, re.I))


def notice(emails):
    matches = []
    for record in emails:
        if not re.search(r"\bElenia\b", record.get("subject", ""), re.I):
            continue
        value = email_text(record)
        if value.get("truncated"):
            continue
        text = " ".join(" ".join(p["text"] for p in value["pages"]).split())
        timing = re.search(
            r"vuoden (20\d{2}) tammi-huhtikuun verottomia "
            r"verkkopalveluhintojamme (\d+) prosentilla",
            text,
            re.I,
        )
        excluded = re.search(r"alennus ei koske sähköveroa", text, re.I)
        if not timing or not excluded or not 0 < Decimal(timing[2]) < 100:
            continue
        saved = {**record, "text_handle": store_text(record, [p["text"] for p in value["pages"]])}
        matches.append(
            dict(
                year=int(timing[1]),
                discount=Decimal(timing[2]),
                quotes=[timing[0], excluded[0]],
                record=saved,
            )
        )
    return matches[0] if len(matches) == 1 else None


def baseline_plan(question, terms, today=None):
    today = today or datetime.now(ZoneInfo("Europe/Madrid")).date()
    year = min(terms["year"] - 1, today.year if today.month > 4 else today.year - 1)
    return QueryPlan(
        intent="DOCUMENT_LOOKUP",
        merchants=["Elenia"],
        periods=[period(year - 1, 1, 4), period(year, 1, 4)],
        metric="INVOICES",
        action="TOTAL",
    )


def local_bills(plan):
    engine = readonly_engine()
    records = []
    try:
        with readonly_session(engine) as db:
            for invoice, doc in db.execute(
                select(Invoice, Document)
                .join(Document, Invoice.document_id == Document.id)
                .where(Invoice.vendor == "Elenia Verkko Oyj")
            ):
                energy = list(
                    db.scalars(
                        select(EnergyBillDetails).where(EnergyBillDetails.invoice_id == invoice.id)
                    )
                )
                if not any(
                    p.date_from <= e.period_start <= e.period_end <= p.date_to
                    for p in plan.periods
                    for e in energy
                ):
                    continue
                lines = list(
                    db.scalars(select(InvoiceLine).where(InvoiceLine.invoice_id == invoice.id))
                )
                fields = [
                    "description",
                    "net_amount_eur",
                    "vat_amount_eur",
                    "gross_amount_eur",
                    "vat_rate",
                ]
                records.append(
                    dict(
                        source="Local Elenia invoice",
                        invoice_number=invoice.invoice_number,
                        filename=doc.source_filename,
                        sha256=doc.sha256,
                        vendor=invoice.vendor,
                        date=str(invoice.invoice_date),
                        total_eur=str(invoice.total_eur),
                        subtotal_eur=str(invoice.subtotal_eur),
                        vat_eur=str(invoice.vat_eur),
                        energy=[
                            dict(period_start=str(e.period_start), period_end=str(e.period_end))
                            for e in energy
                        ],
                        line_items=[{f: str(getattr(line, f)) for f in fields} for line in lines],
                    )
                )
    finally:
        engine.dispose()
    return records


def cents(value):
    return value.quantize(Decimal(".01"), rounding=ROUND_HALF_UP)


def calculate_bill(record, plan, discount):
    """Require a reconciled whole-month bill; never discount the tax-inclusive subtotal."""
    periods = {(e["period_start"], e["period_end"]) for e in record.get("energy", [])}
    if len(periods) != 1 or record.get("vendor") != "Elenia Verkko Oyj":
        return None
    start, end = next(iter(periods))
    if not any(str(p.date_from) <= start <= end <= str(p.date_to) for p in plan.periods):
        return None
    year, month, day = map(int, start.split("-"))
    if day != 1 or end != f"{year}-{month:02}-{calendar.monthrange(year, month)[1]}":
        return None
    items = record.get("line_items", [])
    if not items:
        return None
    net = tax = vat = total = old_net = old_vat = old_gross = Decimal(0)
    saw_tax = False
    try:
        for line in items:
            n, v, g, rate = (
                Decimal(line[k])
                for k in ["net_amount_eur", "vat_amount_eur", "gross_amount_eur", "vat_rate"]
            )
            if not all(x.is_finite() for x in (n, v, g, rate)) or n < 0 or not 0 <= rate <= 100:
                return None
            if n + v != g or abs(cents(n * rate / 100) - v) > Decimal(".01"):
                return None
            old_net += n
            old_vat += v
            old_gross += g
            if re.fullmatch(r"Sähkövero \(veroluokka \d\)", line["description"]):
                tax += n
                new_net = n
                saw_tax = True
            elif line["description"] in NETWORK_LINES:
                net += n
                new_net = cents(n * (1 - discount / 100))
            else:
                return None
            new_vat = cents(new_net * rate / 100)
            vat += new_vat
            total += new_net + new_vat
        printed_net, printed_vat, printed_gross = (
            Decimal(record[k]) for k in ["subtotal_eur", "vat_eur", "total_eur"]
        )
        rounding = record.get("parser_version") == "elenia-readonly-rounding-1"
        tolerance = Decimal(".01") if rounding else Decimal(0)
        if (
            not saw_tax
            or printed_net + printed_vat != printed_gross
            or old_gross != printed_gross
            or abs(old_net - printed_net) > tolerance
            or abs(old_vat - printed_vat) > tolerance
        ):
            return None
    except (ValueError, KeyError, ArithmeticError):
        return None
    return dict(
        year=year,
        month=month,
        period_start=start,
        period_end=end,
        network_net_eur=str(net),
        discounted_network_net_eur=str(total - tax - vat),
        electricity_tax_net_eur=str(tax),
        vat_eur=str(vat),
        estimate_eur=str(total),
        baseline_eur=str(old_gross),
        saving_eur=str(old_gross - total),
        invoice_number=record.get("invoice_number"),
        record=record,
    )


def calculations(records, plan, terms):
    calculated, seen = [], set()
    for record in records:
        key = (record.get("vendor"), record.get("invoice_number"))
        if not key[1] or key in seen:
            continue
        value = calculate_bill(record, plan, terms["discount"])
        if value:
            seen.add(key)
            calculated.append(value)
    # Multiple bills for one month may overlap or concern different accounts. Do not silently add.
    return [
        v
        for v in calculated
        if sum((x["year"], x["month"]) == (v["year"], v["month"]) for x in calculated) == 1
    ]


def estimate(terms, plan, records, *, limits=()):
    values = calculations(records, plan, terms)
    years = sorted({p.date_from.year for p in plan.periods})
    missing = [
        f"{year}-{month:02}"
        for year in years
        for month in range(1, 5)
        if not any(v["year"] == year and v["month"] == month for v in values)
    ]
    months, lines = [], []
    for month in range(1, 5):
        rows = [v for v in values if v["month"] == month]
        if {v["year"] for v in rows} != set(years):
            lines.append(
                f"{terms['year']}-{month:02}: two-year mean unavailable; "
                "a baseline year is missing or ambiguous."
            )
            continue
        average = {
            key: cents(sum(Decimal(v[key]) for v in rows) / len(years))
            for key in [
                "network_net_eur",
                "discounted_network_net_eur",
                "electricity_tax_net_eur",
                "vat_eur",
                "estimate_eur",
                "baseline_eur",
            ]
        }
        average["rounding_eur"] = average["estimate_eur"] - sum(
            average[k] for k in ("discounted_network_net_eur", "electricity_tax_net_eur", "vat_eur")
        )
        comparison = "; ".join(
            f"{v['year']} bill {Decimal(v['baseline_eur']):.2f} EUR → "
            f"discount scenario {Decimal(v['estimate_eur']):.2f} EUR"
            for v in rows
        )
        lines.append(
            f"{terms['year']}-{month:02}: estimated mean {average['estimate_eur']:.2f} EUR "
            f"({comparison}). Mean network excluding tax "
            f"{average['network_net_eur']:.2f} → {average['discounted_network_net_eur']:.2f} EUR; "
            f"electricity tax {average['electricity_tax_net_eur']:.2f} EUR; "
            f"VAT {average['vat_eur']:.2f} EUR; "
            f"mean rounding adjustment {average['rounding_eur']:.2f} EUR."
        )
        months.append(
            dict(
                month=month,
                **{k: str(v) for k, v in average.items()},
                years=[{k: v for k, v in r.items() if k != "record"} for r in rows],
            )
        )
    total = sum((Decimal(v["estimate_eur"]) for v in months), Decimal(0))
    baseline = sum((Decimal(v["baseline_eur"]) for v in months), Decimal(0))
    answer = (
        (
            f"Using the mean of matching January–April consumption bills from "
            f"{' and '.join(map(str, years))}, the estimated {terms['year']} Elenia total is "
            f"{total:.2f} EUR for "
            f"{'the complete paired months only' if missing else 'all four months'}, "
            f"compared with a baseline mean of {baseline:.2f} EUR "
            f"(estimated saving {baseline - total:.2f} EUR). "
            f"The {terms['discount']}% discount applies to network charges excluding tax."
        )
        if months
        else (
            "I could not validate a matching month in both baseline years; "
            "the two-year euro estimate is unavailable. The missing bills are listed below."
        )
    )
    limitations = [
        *limits,
        "Arithmetic mean of two historical bill scenarios, not a weather-normalized forecast. "
        "It reflects both consumption and historical price differences. Each year's consumption, "
        "pre-discount network prices and electricity-tax/VAT rates are held constant.",
        "Electricity tax is retained. VAT is recalculated on the reduced taxable network charge "
        "using each bill's VAT rate; the VAT rate and VAT amount are different things.",
        "Months refer to consumption periods, not invoice issue dates or bank payment dates. "
        "Only reconciled line items are used. Month means are rounded to cents before summing.",
    ]
    if any(v["record"].get("parser_version") == "elenia-readonly-rounding-1" for v in values):
        limitations.append(
            "Some printed invoice net/VAT summaries differ from their line-item "
            "sums by one cent; gross totals reconcile exactly. Calculations use the "
            "printed line items and disclose mean-rounding adjustments."
        )
    if missing:
        limitations.append(
            "Missing or ambiguous baseline consumption bills: "
            + ", ".join(missing)
            + ". These months are not zero and are not averaged from one year."
        )
    result = response(
        answer,
        records=[terms["record"], *[v["record"] for v in values]],
        breakdown=lines,
        limits=limitations,
        sources=[
            dict(
                label="Elenia notice and invoice line items",
                status="used",
                detail="Calculated from the notice and printed invoice line items.",
            )
        ],
    )
    result.evidence_summary.extend(terms["quotes"])
    result.optional_details["discount_estimate"] = dict(
        kind="TWO_YEAR_WINTER_INVOICE_SCENARIO",
        baseline_years=years,
        target_year=terms["year"],
        estimate_eur=str(total) if months else None,
        baseline_eur=str(baseline) if months else None,
        missing_months=missing,
        months=months,
    )
    if missing:
        result = result.model_copy(update={"failure_category": "PARTIAL_PERIOD_COVERAGE"})
    return result
