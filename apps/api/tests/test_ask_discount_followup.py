"""Discount email: date selection and continued explanation after a partial reading."""

import asyncio
from types import SimpleNamespace

import pytest

from apps.api.tests.test_ask_conversation_focus import History
from apps.api.tests.test_document_analysis import document, finding
from apps.api.tests.test_document_analysis import text_store as text_store
from tapio.pilot import planned_answers as answers
from tapio.pilot.conversation import (
    document_followup,
    followup_plan,
    load_previous,
    selected_emails,
)
from tapio.pilot.document_analysis import Reading
from tapio.pilot.query_plan import QueryPlan
from tapio.pilot.workspace_answers import response


@pytest.mark.parametrize("date", ["Thu, 19 Nov 2026", "19 November 2026"])
def test_displayed_email_date_selects_exact_message(date):
    messages = [
        dict(source="Gmail read-only", reference=str(day), date=f"{day} Nov 2026 18:44:30 +0000")
        for day in (2, 19, 25)
    ]
    previous = dict(records=messages)
    selected = selected_emails(f"Analyze the content of this email: {date}", previous)
    assert [r["reference"] for r in selected] == ["19"]
    assert not selected_emails("Analyze this email: 18 Nov 2026", previous)


def test_impact_question_reuses_partial_document_without_mail_or_planner(text_store, monkeypatch):
    record = document(["The network price is reduced by 95 percent."])
    history = History(text_store)
    history.save(
        "partial",
        dict(
            question="Analyze the content of this Elenia email: Thu, 19 Nov 2026",
            query_plan=QueryPlan(intent="ATTACHMENT_ANALYSIS").model_dump(mode="json"),
            document_records=[record],
            response=response("Partial reading", records=[record])
            .model_copy(update={"failure_category": "DOCUMENT_ANALYSIS_PARTIAL"})
            .model_dump(mode="json"),
            conversation_focus=None,
        ),
    )
    for key, parent in [("failed1", "partial"), ("failed2", "failed1")]:
        history.save(
            key,
            dict(
                question="Analyze how much it can affect my electricity grid bills",
                previous_session=parent,
                query_plan=dict(intent="UNSUPPORTED"),
                document_records=[record],
                response=dict(failure_category="INTERPRETATION_FAILED"),
                conversation_focus=None,
            ),
        )
    previous = load_previous(history, "failed2")
    question = (
        "Analyze how much it can affect my elecricity grid bills during the first months of 2027"
    )
    assert previous["focus"] is not None
    assert document_followup(question, previous)
    assert followup_plan(question, previous).intent == "ATTACHMENT_ANALYSIS"

    class Reader:
        identity = "discount-test-reader"

        async def read(self, asked, passages):
            assert asked == question
            return Reading(findings=[finding(source="D1")], missing_information=[])

    async def forbidden(*args, **kwargs):
        raise AssertionError("Use saved text; do not repeat search or planning")

    monkeypatch.setattr(answers, "supporting_mail", forbidden)
    monkeypatch.setattr(answers, "analyze_attachments", forbidden)
    pilot = SimpleNamespace(
        history=history, document_reader=Reader(), model_factory=lambda p: SimpleNamespace(usage=[])
    )
    result = asyncio.run(answers.answer_planned(pilot, question, "failed2", planner=forbidden))
    assert "95 percent" in result.answer
    assert result.failure_category != "INTERPRETATION_FAILED"
    assert load_previous(history, result.session.id)["document_records"]


def test_generic_it_does_not_make_an_unrelated_question_a_document_reading():
    previous = dict(document_records=[dict(text_handle="cached-source")])
    assert not document_followup("Will it rain tomorrow?", previous)
