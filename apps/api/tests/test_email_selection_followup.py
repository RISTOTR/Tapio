"""Replay the reported latest-email follow-ups without model or mailbox calls."""

import asyncio

import pytest

from tapio.pilot import planned_answers as answers
from tapio.pilot.conversation import is_followup, selected_emails
from tapio.pilot.query_plan import interpret, selected_attachment_request
from tapio.pilot.workspace_answers import response


@pytest.mark.parametrize(
    "question",
    [
        "Analyze the two latest emails",
        "can you analyze the two latest emails (25th and 19th of November) "
        "and tell me if that will affect me and change how much I need to pay",
        "can you analyze the two latest emails (25th and 19th of November 2026) "
        "and tell me if that will affect me and change how much I need to pay",
    ],
)
def test_latest_emails_reuse_selection_after_failed_turn(question, monkeypatch, tmp_path):
    records = [
        dict(source="Gmail read-only", reference=str(day), date=f"{day} Nov 2026 12:00:00 +0000")
        for day in (2, 19, 25)
    ]
    scope = dict(
        question="Find Elenia emails in 2026",
        plan=dict(
            intent="DOCUMENT_LOOKUP",
            merchants=["Elenia"],
            periods=[dict(date_from="2026-01-01", date_to="2026-12-31")],
        ),
        records=records,
    )
    previous = dict(records=[], focus=scope)
    assert is_followup(question) and selected_attachment_request(question)
    assert [r["reference"] for r in selected_emails(question, previous)] == ["25", "19"]

    class NoModel:
        def transport(self, payload):
            raise AssertionError("No paid planner call")

    plan = asyncio.run(interpret(NoModel(), question, previous=scope))
    assert plan.merchants == ["Elenia"]

    async def forbidden(*args):
        raise AssertionError("No fresh Gmail search")

    async def analyze(pilot, question, selected):
        assert [r["reference"] for r in selected] == ["25", "19"]
        return response("Selected two emails")

    monkeypatch.setattr(answers, "supporting_mail", forbidden)
    monkeypatch.setattr(answers, "analyze_attachments", analyze)
    result = asyncio.run(answers.execute(None, plan, question, previous, tmp_path))
    assert result.answer == "Selected two emails"


def test_unmatched_explicit_date_does_not_silently_select_other_emails():
    previous = dict(
        records=[dict(source="Gmail read-only", reference="one", date="25 Nov 2026 12:00:00 +0000")]
    )
    assert not selected_emails(
        "Analyze the two latest emails (25th and 18th of November)", previous
    )
