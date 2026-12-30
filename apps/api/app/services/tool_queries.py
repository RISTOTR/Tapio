"""Read-only projections and existing deterministic-service composition for typed tools."""

import hashlib
import json
import re
from contextlib import contextmanager
from datetime import date
from decimal import Decimal
from pathlib import Path

from sqlalchemy import func, or_, select, text

from apps.api.app.core.database import SessionLocal
from apps.api.app.domain.models import (
    Document,
    EnergyReading,
    ForestrySale,
    Invoice,
    Transaction,
    TransactionInvoiceAllocation,
    TransactionLabelReview,
    TransactionReversalCandidate,
)
from apps.api.app.services.financial_summary import summarize_rows
from data_pipeline.energy_cost.engine import calculate
from data_pipeline.energy_cost.scenarios import SupplierScenario, compare
from data_pipeline.energy_cost.sources import load
from data_pipeline.energy_cost.spot import read_spot
from data_pipeline.energy_cost.types import (
    HELSINKI,
    CostError,
    Reading,
    boundaries,
    validate_readings,
)
from data_pipeline.reconcile.invoices import state
from tapio.tools import finance_schemas as F
from tapio.tools import schemas as S
from tapio.tools.errors import ErrorCode, ToolFailure


def project(model, values):
    return model.model_validate({k: values[k] for k in model.model_fields if k in values})


def safe_name(value):
    if value is None:
        return None
    return re.sub(r"\b[A-Z]{2}\d{2}(?:\s?\d){10,30}\b", "[bank identifier removed]", value)[:200]


class Queries:
    def __init__(
        self,
        session_factory=SessionLocal,
        spot_path=Path("data/processed/energy_cost/spot/fi_hourly.csv"),
    ):
        self.session_factory = session_factory
        self.spot_path = Path(spot_path)

    @staticmethod
    def _cost_error(exc):
        return (
            ErrorCode.TARIFF_COVERAGE_MISSING
            if "PRICE_COVERAGE" in str(exc)
            else ErrorCode.INCOMPLETE_COVERAGE
        )

    def _measurement_coverage(self, session, metering_point_id=None):
        """Aggregate coverage window: safe corrective context for a coverage
        failure, never record values."""
        query = select(
            func.min(EnergyReading.timestamp), func.max(EnergyReading.timestamp)
        ).where(EnergyReading.source_grain == "hourly")
        if metering_point_id is not None:
            query = query.where(EnergyReading.metering_point_id == metering_point_id)
        first, last = session.execute(query).one()
        return {
            "available_from": first.astimezone(HELSINKI).date().isoformat() if first else None,
            "available_to": last.astimezone(HELSINKI).date().isoformat() if last else None,
            "reason": (
                "Hourly measurements exist only between these dates; a "
                "requested period outside the window has no data."
            ),
        }

    def summarize_finances(self, args):
        t, r = Transaction, TransactionLabelReview
        query = self.dated(
            select(t, r).outerjoin(r, r.transaction_id == t.id), t.booking_date, args
        )
        with self.session() as session:
            rows = session.execute(query.order_by(t.booking_date, t.id).limit(1001)).all()
            if len(rows) > 1000:
                raise ToolFailure(ErrorCode.OUTPUT_LIMIT)
            from tapio.confirmation.projection import current_revisions, projected_review

            revisions = current_revisions(session)
            return summarize_rows(
                [(tx, projected_review(tx, review, revisions)) for tx, review in rows], args
            )

    def saved_energy_comparison(self, args):
        # Fixed local artifact only: never run or alter the electricity engine in Phase 06.
        path = Path("data/processed/energy_cost/actual_export_net/summary.json")
        verification = path.with_name("verification.json")
        if not path.is_file() or not verification.is_file():
            raise ToolFailure(ErrorCode.INCOMPLETE_COVERAGE)
        payload = path.read_bytes()
        digest = hashlib.sha256(payload).hexdigest()
        if digest != json.loads(verification.read_text())["outputs_sha256"]["summary.json"]:
            raise ToolFailure(ErrorCode.INCOMPLETE_COVERAGE)
        result = json.loads(payload)
        provenance = result["input_provenance"]
        return F.SavedEnergySummary(
            evidence="DETERMINISTIC_ENERGY_RESULT",
            label=result["label"],
            months=result["months"],
            monthly=[project(F.SavedEnergyMonth, r) for r in result["monthly"]],
            aggregate=project(
                F.SavedEnergyMonth, {"year_month": "accepted_period_total", **result["aggregate"]}
            ),
            source_sha256=digest,
            source_import_sha256=provenance["saved_import_sha256"],
            source_review_sha256=provenance["review_sha256"],
            coverage=(
                "Accepted April-August 2026 only. Not a complete 2026 result or realized "
                "alternative supplier saving."
            ),
            limitations=result["limitations"],
        )

    @contextmanager
    def session(self):
        with self.session_factory() as session:
            session.execute(text("SET TRANSACTION READ ONLY"))
            session.execute(text("SET LOCAL statement_timeout = '20000ms'"))
            yield session

    @staticmethod
    def dated(query, column, args):
        if args.date_from:
            query = query.where(column >= args.date_from)
        if args.date_to:
            query = query.where(column <= args.date_to)
        return query

    def transactions(self, args):
        t, r = Transaction, TransactionLabelReview
        q = select(t, r).outerjoin(r, (r.transaction_id == t.id) & (r.review_status == "REVIEWED"))
        q = self.dated(q, t.booking_date, args)
        for value, column in [
            (args.category, r.confirmed_category),
            (
                args.business_context.value.upper() if args.business_context else None,
                r.confirmed_business_context,
            ),
            (args.direction, t.direction),
        ]:
            if value is not None:
                q = q.where(column == value)
        needs_review = or_(
            r.id.is_(None),
            r.confirmed_category == "UNKNOWN",
            r.confirmed_business_context == "UNKNOWN",
        )
        if args.review_state == "NEEDS_REVIEW":
            q = q.where(needs_review)
        elif args.review_state == "CONFIRMED":
            q = q.where(~needs_review)
        if args.counterparty:
            q = q.where(t.normalized_counterparty.icontains(args.counterparty, autoescape=True))
        with self.session() as session:
            rows = session.execute(q.order_by(t.booking_date, t.id).limit(args.limit + 1)).all()
            items = [
                S.TransactionSummary(
                    id=t.id,
                    booking_date=t.booking_date,
                    amount=t.amount,
                    currency=t.currency,
                    direction=t.direction,
                    counterparty=safe_name(t.normalized_counterparty),
                    category=r.confirmed_category if r else None,
                    business_context=r.confirmed_business_context if r else None,
                    label_authority="HUMAN_REVIEWED" if r else "UNREVIEWED",
                )
                for t, r in rows[: args.limit]
            ]
            return S.Page[S.TransactionSummary](items=items, truncated=len(rows) > args.limit)

    def energy(self, args):
        with self.session() as session:
            ids = list(session.scalars(select(EnergyReading.metering_point_id).distinct()))
            if len(ids) != 1:
                raise ToolFailure(ErrorCode.INCOMPLETE_COVERAGE)
            start, end = boundaries(args.date_from, args.date_to)
            stored = session.scalars(
                select(EnergyReading).where(
                    EnergyReading.metering_point_id == ids[0],
                    EnergyReading.source_grain == "hourly",
                    EnergyReading.timestamp >= start,
                    EnergyReading.timestamp < end,
                )
            )
            rows = [
                Reading(
                    timestamp=r.timestamp,
                    consumption_kwh=r.consumption_kwh,
                    solar_export_kwh=r.solar_export_kwh,
                )
                for r in stored
            ]
            try:
                validate_readings(rows, args.date_from, args.date_to)
            except CostError:
                raise ToolFailure(
                    ErrorCode.INCOMPLETE_COVERAGE,
                    details=self._measurement_coverage(session, ids[0]),
                ) from None
            return S.EnergySummary(
                date_from=args.date_from,
                date_to=args.date_to,
                metric=args.metric,
                total=sum((getattr(r, args.metric) for r in rows), Decimal(0)),
                hours=len(rows),
                coverage="COMPLETE",
            )

    @staticmethod
    def cost_summary(result):
        values = {
            **result,
            "monthly": [project(S.MonthlyCost, m) for m in result["monthly"]],
            "provenance": [project(S.PriceProvenance, p) for p in result["provenance"]],
        }
        return project(S.CostSummary, values)

    def cost(self, args):
        with self.session() as session:
            try:
                rows, tariffs, _ = load(session, args.date_from, args.date_to)
                result = calculate(rows, tariffs, args.date_from, args.date_to, args.scope)
            except CostError as exc:
                raise ToolFailure(
                    self._cost_error(exc),
                    details=self._measurement_coverage(session),
                ) from None
            return self.cost_summary(result)

    def scenario(self, args):
        with self.session() as session:
            try:
                rows, tariffs, _ = load(session, args.date_from, args.date_to)
                spot = read_spot(self.spot_path) if args.use_cached_spot else None
                export = read_spot(self.spot_path) if args.use_cached_export_spot else None
                supplier = SupplierScenario(args.scenario, spot, export)
                if args.compare_fixed:
                    fixed = SupplierScenario(args.compare_fixed, export_spot=export)
                    result = compare(
                        rows,
                        tariffs,
                        args.date_from,
                        args.date_to,
                        fixed,
                        supplier,
                        args.scope,
                    )
                    summary = S.ScenarioSummary(
                        mode="SCENARIO_COMPARISON",
                        result=self.cost_summary(result["spot"]),
                        fixed=self.cost_summary(result["fixed"]),
                        fixed_minus_spot_eur=result["fixed_minus_spot_eur"],
                        difference_percent_of_fixed=result["difference_percent_of_fixed"],
                        break_even_fixed_price_cents_per_kwh=result[
                            "break_even_fixed_price_cents_per_kwh"
                        ],
                        winner=result["winner"],
                        assumptions=args.scenario,
                    )
                else:
                    result = calculate(
                        rows, tariffs, args.date_from, args.date_to, args.scope, supplier
                    )
                    summary = S.ScenarioSummary(
                        mode="SCENARIO",
                        result=self.cost_summary(result),
                        assumptions=args.scenario,
                    )
            except CostError as exc:
                raise ToolFailure(
                    self._cost_error(exc),
                    details=self._measurement_coverage(session),
                ) from None
            return summary

    @staticmethod
    def document(row):
        m = row.document_metadata
        return S.DocumentSummary(
            id=row.id,
            document_type=row.document_type,
            document_date=row.document_date,
            vendor=safe_name(m.get("vendor")),
            kind=m.get("kind"),
            parser_version=m.get("parser_version"),
            sha256=row.sha256,
        )

    def documents(self, args):
        q = self.dated(select(Document), Document.document_date, args)
        if args.document_type:
            q = q.where(Document.document_type == args.document_type)
        if args.vendor:
            q = q.where(
                Document.document_metadata["vendor"].astext.icontains(args.vendor, autoescape=True)
            )
        with self.session() as s:
            rows = list(
                s.scalars(q.order_by(Document.document_date, Document.id).limit(args.limit + 1))
            )
            return S.Page[S.DocumentSummary](
                items=[self.document(d) for d in rows[: args.limit]],
                truncated=len(rows) > args.limit,
            )

    def document_summary(self, args):
        with self.session() as s:
            row = s.get(Document, args.document_id)
            if row is None:
                raise ToolFailure(ErrorCode.NOT_FOUND)
            return self.document(row)

    @staticmethod
    def billing_periods(document):
        """Billing periods documented with the source invoice metadata;
        never inferred from the invoice date or any other period."""
        bill = (document.document_metadata or {}).get("bill") or {}
        entries = bill.get("energy") if isinstance(bill, dict) else None
        periods, seen = [], set()
        for entry in entries or []:
            if not isinstance(entry, dict):
                continue
            parsed = []
            for field in ("period_start", "period_end"):
                try:
                    parsed.append(date.fromisoformat(entry[field]) if entry.get(field) else None)
                except ValueError:
                    parsed.append(None)
            if parsed == [None, None]:
                continue
            if tuple(parsed) in seen:
                continue
            seen.add(tuple(parsed))
            periods.append(S.BillingPeriod(period_start=parsed[0], period_end=parsed[1]))
        return periods

    @staticmethod
    def reconciliation(s, invoice):
        if invoice.total_eur is None:
            raise ToolFailure(ErrorCode.INCOMPLETE_COVERAGE)
        rows = list(
            s.scalars(
                select(TransactionInvoiceAllocation).where(
                    TransactionInvoiceAllocation.invoice_id == invoice.id
                )
            )
        )
        result = state(
            invoice.total_eur, [dict(amount=a.allocated_amount_eur, status=a.status) for a in rows]
        )
        ids = {a.transaction_id for a in rows if a.status == "CANDIDATE"}
        candidates = (
            list(s.scalars(select(Transaction).where(Transaction.id.in_(ids)))) if ids else []
        )
        if any(t.currency != "EUR" for t in candidates):
            raise ToolFailure(ErrorCode.INCOMPLETE_COVERAGE)
        debit = sum((-t.amount for t in candidates if t.amount < 0), Decimal(0))
        credit = sum((t.amount for t in candidates if t.amount > 0), Decimal(0))
        pairs = (
            list(
                s.scalars(
                    select(TransactionReversalCandidate).where(
                        TransactionReversalCandidate.debit_id.in_(ids),
                        TransactionReversalCandidate.credit_id.in_(ids),
                    )
                )
            )
            if ids
            else []
        )
        return S.ReconciliationSummary(
            invoice_id=invoice.id,
            **result,
            human_review_required=result["state"] != "PAID",
            candidate_debit_count=sum(t.amount < 0 for t in candidates),
            candidate_credit_count=sum(t.amount > 0 for t in candidates),
            candidate_debit_total_eur=debit,
            candidate_credit_total_eur=credit,
            candidate_net_outflow_eur=debit - credit,
            candidate_net_matches_invoice=bool(candidates) and debit - credit == invoice.total_eur,
            candidate_transaction_ids=sorted(ids, key=str),
            reversal_candidates=[
                S.ReversalPair(debit_id=p.debit_id, credit_id=p.credit_id)
                for p in sorted(pairs, key=lambda p: (str(p.debit_id), str(p.credit_id)))
            ],
            evidence=["AMBIGUOUS"]
            if result["state"] == "AMBIGUOUS"
            else ["RECONCILED_PAYMENT"]
            if result["state"] == "PAID"
            else ["UNSUPPORTED"],
        )

    def invoice_summary(self, s, row):
        doc = s.get(Document, row.document_id)
        from tapio.confirmation.projection import current_classified_transactions

        allocations = s.scalars(
            select(TransactionInvoiceAllocation).where(
                TransactionInvoiceAllocation.invoice_id == row.id
            )
        ).all()
        current = {
            tx.id: review
            for tx, review in current_classified_transactions(
                s, [], transaction_ids=[a.transaction_id for a in allocations]
            )
        }
        linked = [
            (a.status, current[a.transaction_id].confirmed_business_context)
            for a in allocations
            if current.get(a.transaction_id) is not None
            and current[a.transaction_id].review_status == "REVIEWED"
        ]
        return S.InvoiceSummary(
            source_business_context=row.business_context.value.upper()
            if row.business_context
            else None,
            confirmed_payment_human_contexts=sorted(
                {c for status, c in linked if status == "CONFIRMED" and c}
            ),
            candidate_payment_human_contexts=sorted(
                {c for status, c in linked if status == "CANDIDATE" and c}
            ),
            id=row.id,
            source_document_id=row.document_id,
            parser_version=doc.document_metadata.get("parser_version"),
            vendor=safe_name(row.vendor),
            invoice_number=row.invoice_number,
            invoice_date=row.invoice_date,
            total_eur=row.total_eur,
            subtotal_eur=row.subtotal_eur,
            vat_eur=row.vat_eur,
            reconciliation=self.reconciliation(s, row),
            billing_periods=self.billing_periods(doc),
        )

    def invoice(self, args):
        with self.session() as s:
            row = s.get(Invoice, args.invoice_id)
            if row is None:
                raise ToolFailure(ErrorCode.NOT_FOUND)
            return self.invoice_summary(s, row)

    def invoice_reconciliation(self, args):
        return self.invoice(args).reconciliation

    def invoices(self, args):
        q = self.dated(select(Invoice), Invoice.invoice_date, args)
        if args.vendor:
            q = q.where(Invoice.vendor.icontains(args.vendor, autoescape=True))
        if args.invoice_number:
            q = q.where(Invoice.invoice_number == args.invoice_number)
        with self.session() as s:
            rows = list(s.scalars(q.order_by(Invoice.invoice_date, Invoice.id).limit(201)))
            items = [self.invoice_summary(s, r) for r in rows[:200]]
            if args.status:
                items = [r for r in items if r.reconciliation.state == args.status]
            return S.Page[S.InvoiceSummary](
                items=items[: args.limit], truncated=len(rows) > 200 or len(items) > args.limit
            )

    @staticmethod
    def sale(s, row):
        doc = s.get(Document, row.document_id)
        return S.ForestrySummary(
            id=row.id,
            source_document_id=row.document_id,
            parser_version=doc.document_metadata.get("parser_version"),
            buyer=safe_name(row.buyer),
            sale_date=row.sale_date,
            actual_volume_m3=row.actual_volume_m3,
            actual_value_eur=row.actual_value_eur,
            estimated_volume_m3=row.estimated_volume_m3,
            estimated_value_eur=row.estimated_value_eur,
        )

    def forestry_sale(self, args):
        with self.session() as s:
            row = s.get(ForestrySale, args.sale_id)
            if row is None:
                raise ToolFailure(ErrorCode.NOT_FOUND)
            return self.sale(s, row)

    def forestry_sales(self, args):
        q = self.dated(select(ForestrySale), ForestrySale.sale_date, args)
        if args.buyer:
            q = q.where(ForestrySale.buyer.icontains(args.buyer, autoescape=True))
        with self.session() as s:
            rows = list(
                s.scalars(q.order_by(ForestrySale.sale_date, ForestrySale.id).limit(args.limit + 1))
            )
            return S.Page[S.ForestrySummary](
                items=[self.sale(s, r) for r in rows[: args.limit]],
                truncated=len(rows) > args.limit,
            )
