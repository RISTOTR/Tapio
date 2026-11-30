"""Reported November 30 regressions: named analysis and opening saved sources."""

import asyncio

from tapio.pilot import planned_answers as answers
from tapio.pilot.conversation import followup_plan, selected_emails
from tapio.pilot.evidence_routing import accepted_answer, terms
from tapio.pilot.query_plan import interpret, selected_attachment_request
from tapio.pilot.workspace_answers import response


class NoModel:
    def transport(self, payload):
        raise AssertionError("No paid planner required")


def test_named_email_analysis_does_not_repeat_listing(monkeypatch, tmp_path):
    question = (
        'analyze the email "Temporary network discount" '
        "how it will affect my prices of electricity grid"
    )
    records = [
        dict(
            source="Gmail read-only",
            reference="selected",
            subject="Example: Temporary network discount",
        ),
        dict(source="Gmail read-only", reference="other", subject="Invoice"),
    ]
    previous = dict(question="Find emails", plan=dict(intent="DOCUMENT_LOOKUP"), records=records)
    assert selected_attachment_request(question)
    assert selected_emails(question, previous) == records[:1]
    plan = asyncio.run(interpret(NoModel(), question, previous=previous))
    assert plan.intent == "ATTACHMENT_ANALYSIS"

    async def analyze(pilot, question, selected):
        assert selected == records[:1]
        return response("Read selected document")

    async def forbidden(*args):
        raise AssertionError("Must not rerun the mailbox listing")

    monkeypatch.setattr(answers, "analyze_attachments", analyze)
    monkeypatch.setattr(answers, "supporting_mail", forbidden)
    result = asyncio.run(answers.execute(None, plan, question, previous, tmp_path))
    assert result.answer == "Read selected document"


def test_open_that_email_reuses_saved_contract_sources(tmp_path):
    question = "can you open that email where is the evidence"
    email = dict(
        source="Stored email evidence", reference="abc123", subject="Contract confirmation"
    )
    previous = dict(
        focus=dict(
            plan=dict(intent="DOCUMENT_LOOKUP"),
            records=[dict(source="Persistent knowledge", subject="unrelated"), email],
        )
    )
    plan = followup_plan(question, previous)
    assert not plan.clarification
    result = asyncio.run(answers.execute(None, plan, question, previous, tmp_path))
    assert len(result.supporting_records) == 1
    assert result.supporting_records[0]["message_link"].endswith("/abc123")
    assert "Contract confirmation" in result.answer


def test_contract_ending_is_not_a_source_search_keyword():
    records = [
        dict(
            source="Stored email evidence",
            accepted_fields={
                "new_contract.contract_type": "FIXED_TERM",
                "new_contract.start_date": "2025-12-01",
                "new_contract.duration_months": 24,
            },
        )
    ]
    assert "2027-11-30" in accepted_answer("Electricity contract ending", records)
    assert not terms("Electricity contract ending")
