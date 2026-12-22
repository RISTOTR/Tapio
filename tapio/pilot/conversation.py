"""Server-owned conversation focus. Failed follow-ups never replace the selection."""

import json
import re
from datetime import datetime
from email.utils import parsedate_to_datetime

from tapio.pilot.query_plan import (
    MONTH,
    MONTHS,
    Period,
    QueryPlan,
    selected_attachment_request,
    validate_plan,
)


def exclusion_followup(question):
    return bool(re.match(r"\s*(?:exclude|excluding|leave out|remove)\b", question, re.I))


def contract_followup(question):
    return bool(re.search(r"\b(?:it|that contract|this contract)\b", question, re.I))


def source_followup(question):
    return bool(
        re.search(
            r"\b(?:date of the email|(?:open|show|find)(?: me)? (?:that|this|the) "
            r"(?:email|contract)|find the contract)\b",
            question,
            re.I,
        )
    )


def mail_followup(question):
    return bool(re.search(r"\b(?:check|search)(?: in)? (?:the )?gmail\b", question, re.I))


def short_date(question):
    return re.search(r"(?<![\d-])(\d{2})-(\d{2})(?![\d-])", question)


def document_followup(question, previous):
    """Re-read a saved document selection; unrelated questions still use the planner."""
    records = (previous or {}).get("document_records") or (previous or {}).get("records", [])
    reference = bool(
        re.search(
            r"\b(?:these|those|their|this document|that document|the documents|the terms|"
            r"the price list|section \d+|clause \d+)\b",
            question,
            re.I,
        )
    )
    impact = bool(
        re.search(r"\b(?:it|this|that)\b", question, re.I)
        and re.search(
            r"\b(?:affect|effect|impact|mean|explain|analy[sz]e|cost|bills?|"
            r"save|savings|prices?|discount)\b",
            question,
            re.I,
        )
    )
    return any(r.get("text_handle") for r in records) and (reference or impact)


def selected_emails(question, previous):
    """Quoted subjects narrow the saved selection; they never trigger a new search."""
    saved = (previous or {}).get("records", [])
    records = [r for r in saved if r.get("source") in {"Gmail read-only", "Stored email evidence"}]
    if not records:
        records = [
            r
            for r in ((previous or {}).get("focus") or {}).get("records", [])
            if r.get("source") in {"Gmail read-only", "Stored email evidence"}
        ]
    text = " ".join(question.casefold().split())
    named = [
        r for r in records if r.get("subject") and " ".join(r["subject"].casefold().split()) in text
    ]
    if named:
        return named
    quoted = re.findall(r'["“]([^"”]+)["”]', question)
    if quoted:
        matched = [
            r
            for r in records
            if any(
                " ".join(title.casefold().split())
                in " ".join(r.get("subject", "").casefold().split())
                for title in quoted
            )
        ]
        if matched or selected_attachment_request(question):
            return matched
    if re.search(r"\b(?:latest|most recent)\s+emails?\b", question, re.I):

        def stamp(record):
            value = record.get("date", "")
            try:
                return parsedate_to_datetime(value).date()
            except (ValueError, TypeError, AttributeError):
                try:
                    return datetime.fromisoformat(value).date()
                except (ValueError, TypeError):
                    return None

        dated = [(stamp(r), r) for r in records]
        if any(d is None for d, _ in dated):
            return []
        month = re.search(r"\b(" + MONTH + r")\b", question, re.I)
        years = {int(y) for y in re.findall(r"\b20\d{2}\b", question)}
        days = {int(d) for d in re.findall(r"\b(\d{1,2})(?:st|nd|rd|th)\b", question, re.I)}
        if month:
            if not years:
                years = {d.year for d, _ in dated}
            if len(years) != 1:
                return []
            dated = [
                (d, r)
                for d, r in dated
                if d.year in years
                and d.month == MONTHS[month[0].lower()]
                and (not days or d.day in days)
            ]
            if days and {d.day for d, _ in dated} != days:
                return []
        elif years:
            dated = [(d, r) for d, r in dated if d.year in years]
        count = re.search(r"\b(\d+|one|two|three)\s+(?:latest|most recent)", question, re.I)
        raw_count = count[1].lower() if count else "1"
        number = {"one": 1, "two": 2, "three": 3}.get(raw_count)
        number = number if number is not None else int(raw_count)
        if not 1 <= number <= 3 or len(dated) < number:
            return []
        return [r for _, r in sorted(dated, key=lambda item: item[0], reverse=True)[:number]]
    exact_date = re.search(r"\b(\d{1,2})\s+(" + MONTH + r")\s+(20\d{2})\b", question, re.I)
    if exact_date:
        try:
            wanted = datetime(
                int(exact_date[3]), MONTHS[exact_date[2].lower()], int(exact_date[1])
            ).date()
        except ValueError:
            return []
        selected = []
        for record in records:
            try:
                stamp = parsedate_to_datetime(record.get("date", "")).date()
            except (ValueError, TypeError, AttributeError):
                try:
                    stamp = datetime.fromisoformat(record.get("date", "")).date()
                except (ValueError, TypeError):
                    continue
            if stamp == wanted:
                selected.append(record)
        return selected
    return records


def selection_exclusions(question, focus):
    """Resolve exclusions only against explicit labels or the saved selection."""
    text = re.sub(r"^\s*(?:exclude|excluding|leave out|remove)\s+", "", question, flags=re.I)
    text = re.sub(r"\s+from\s+(?:those|these|the).*", "", text, flags=re.I).strip(" .")
    classifications, merchants = [], []
    names = {r.get("counterparty") for r in focus.get("records", []) if r.get("counterparty")}

    def key(value):
        # Permit a repeated-letter typo only when it resolves to one selected merchant.
        return re.sub(r"(.)\1+", r"\1", value.casefold().strip())

    for clause in re.split(r",|\band\b|\bor\b", text, flags=re.I):
        clause = clause.strip()
        clause = re.sub(r"^(?:anything|everything|all)(?: that is)?\s+", "", clause, flags=re.I)
        matches = [name for name in names if key(name) == key(clause)]
        if len(matches) == 1:
            merchants.extend(matches)
            continue
        try:
            parsed = validate_plan("Exclude " + clause, QueryPlan(intent="TRANSACTION_SEARCH"))
            remainder = clause.casefold()
            for item in parsed.exclusions:
                for label in (item.category, item.context):
                    if label:
                        remainder = re.sub(
                            r"\b" + label.lower().replace("_", " ") + r"\b", "", remainder
                        )
            if re.sub(r"\b(?:costs?|expenses?|transactions?|payments?)\b|\s+", "", remainder):
                raise ValueError("Unresolved exclusion")
            classifications.extend(parsed.exclusions)
        except ValueError:
            raise ValueError("Name the category, context, or exact merchant to exclude.") from None
    return classifications, merchants


def omitted_year(question):
    return bool(
        re.search(r"\b" + MONTH + r"\b", question, re.I) and not re.search(r"\b20\d{2}\b", question)
    )


def same_period(question):
    return bool(
        re.search(r"\bsame period\b", question, re.I) and not re.search(r"\b20\d{2}\b", question)
    )


def period_followup_question(question, previous):
    focus = (previous or {}).get("focus") or {}
    plan = focus.get("plan") or {}
    periods = plan.get("periods", [])
    if len(periods) != 1:
        raise ValueError("Specify the date range; the previous period is not unambiguous.")
    p = periods[0]
    return re.sub(
        r"\bsame period\b", f"period {p['date_from']} to {p['date_to']}", question, flags=re.I
    )


def is_followup(question):
    return (
        selected_attachment_request(question)
        or same_period(question)
        or exclusion_followup(question)
        or contract_followup(question)
        or source_followup(question)
        or mail_followup(question)
        or bool(short_date(question))
        or omitted_year(question)
        or bool(
            re.search(
                r"\b(these|those|them|which ones|their|that payment|this payment|"
                r"each (?:invoice|document)(?! of| from| for))\b",
                question,
                re.I,
            )
        )
    )


def load_previous(history, session_id):
    if not session_id:
        return None
    path = history.directory(session_id) / "question.json"
    if not path.exists():
        return None
    saved = json.loads(path.read_text())
    previous = dict(
        question=saved["question"],
        plan=saved.get("query_plan"),
        records=saved.get("response", {}).get("supporting_records", []),
        document_records=saved.get("document_records", []),
    )
    focus = saved.get("conversation_focus")
    # Compatibility with earlier histories: recover the root selection, not a failed turn.
    visited = set()
    cursor = saved
    for _ in range(20):
        if focus is not None:
            break
        if not is_followup(cursor["question"]):
            if cursor.get("response", {}).get("failure_category") in (
                None,
                "PARTIAL_PERIOD_COVERAGE",
                "DOCUMENT_ANALYSIS_PARTIAL",
            ):
                focus = dict(
                    question=cursor["question"],
                    plan=cursor.get("query_plan"),
                    records=cursor.get("response", {}).get("supporting_records", []),
                )
            break
        parent = cursor.get("previous_session")
        if not parent or parent in visited:
            break
        visited.add(parent)
        path = history.directory(parent) / "question.json"
        if not path.exists():
            break
        cursor = json.loads(path.read_text())
        focus = cursor.get("conversation_focus")
    previous["focus"] = focus
    return previous


def followup_plan(question, previous):
    if document_followup(question, previous):
        return QueryPlan(intent="ATTACHMENT_ANALYSIS", action="ANALYZE_ATTACHMENTS")
    if not is_followup(question) or same_period(question):
        return None
    focus = (previous or {}).get("focus")
    if not focus or not focus.get("plan"):
        return QueryPlan(
            intent="UNSUPPORTED",
            clarification=(
                "There is no saved selection for this follow-up. "
                "First find the intended transactions or documents."
            ),
        )
    plan = QueryPlan.model_validate(focus["plan"]).model_copy(deep=True)
    if short_date(question):
        stamp = short_date(question)
        candidates = [
            r
            for r in focus.get("records", [])
            if r.get("booking_date", "")[5:] in {stamp[0], stamp[2] + "-" + stamp[1]}
            and r.get("counterparty")
            and r["counterparty"].casefold() in question.casefold()
        ]
        if len(candidates) != 1:
            return QueryPlan(
                intent="UNSUPPORTED",
                clarification=(
                    "Specify the full payment date and merchant; "
                    "the short date does not identify one selected payment."
                ),
            )
        row = candidates[0]
        plan.periods = [Period(date_from=row["booking_date"], date_to=row["booking_date"])]
        plan.merchants = [row["counterparty"]]
        plan.intent = "PAYMENT_PURPOSE"
        plan.action = "FIND_EVIDENCE"
        plan.evidence_mode = "INSPECT"
        plan.evidence_requirements = ["PURPOSE"]
        plan.constraints = []
        plan.clarification = None
        return plan
    if exclusion_followup(question):
        try:
            classifications, _ = selection_exclusions(question, focus)
        except ValueError as exc:
            return QueryPlan(intent="UNSUPPORTED", clarification=str(exc))
        plan.exclusions.extend(classifications)
        plan.clarification = None
        return plan
    if contract_followup(question) and plan.intent == "DOCUMENT_LOOKUP":
        return plan
    if source_followup(question) and plan.intent == "DOCUMENT_LOOKUP":
        return plan
    if mail_followup(question) and plan.intent == "DOCUMENT_LOOKUP":
        plan.evidence_requirements = list(dict.fromkeys([*plan.evidence_requirements, "EMAIL"]))
        plan.clarification = None
        return plan
    plan.constraints = []
    plan.clarification = None
    plan.evidence_requirements = []
    plan.evidence_mode = "REQUIRE"
    q = question.lower()
    if omitted_year(question):
        years = {p.date_from.year for p in plan.periods} | {p.date_to.year for p in plan.periods}
        if len(years) != 1 or not plan.merchants or not any(m.lower() in q for m in plan.merchants):
            return QueryPlan(
                intent="UNSUPPORTED",
                clarification="Which year should I use? "
                "I cannot tie this month unambiguously to the previous selection.",
            )
        scoped_question = re.sub(
            r"\b(" + MONTH + r")\b",
            lambda m: m[0] + " " + str(next(iter(years))),
            question,
            flags=re.I,
        )
        scoped = validate_plan(scoped_question, plan)
        if re.search(r"why|inspect", q):
            scoped.evidence_mode = "INSPECT"
            scoped.action = "FIND_EVIDENCE"
        return scoped
    if re.search(r"customer|account.holder", q):
        plan.intent = "DOCUMENT_LOOKUP"
        return plan
    if re.search(r"non.finnish|spanish|foreign.*(?:card|account)", q):
        plan.action = "LIST"
        plan.intent = "TRANSACTION_SEARCH"
        return plan
    if re.search(r"missing|weak|receipts?|invoices?", q):
        plan.intent = "TRANSACTION_SEARCH"
        plan.action = "FIND_EVIDENCE"
        plan.evidence_mode = "GAPS" if re.search(r"missing|weak", q) else "REQUIRE"
        plan.evidence_requirements = ["RECEIPT", "INVOICE"]
        if re.search(r"\b(?:gmail|email)\b", q):
            plan.evidence_requirements.append("EMAIL")
        return plan
    return QueryPlan(
        intent="UNSUPPORTED",
        clarification=(
            "The previous selection is retained. Specify what to check about those records."
        ),
    )
