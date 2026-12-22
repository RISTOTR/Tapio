import asyncio
from types import SimpleNamespace

import pytest

from apps.api.tests.test_ask_conversation_focus import History
from tapio.pilot import planned_answers as answers


@pytest.mark.parametrize(
    "code",
    [
        "LIVE_PROVIDER_QUOTA_EXHAUSTED",
        "LIVE_PROVIDER_HTTP_429",
        "LIVE_PROVIDER_HTTP_401",
        "LIVE_PROVIDER_UNAVAILABLE",
        "LIVE_KEY_NOT_CONFIGURED",
    ],
)
def test_provider_error_does_not_blame_question(tmp_path, code):
    pilot = SimpleNamespace(
        history=History(tmp_path), model_factory=lambda p: SimpleNamespace(usage=[])
    )

    async def planner(*args, **kwargs):
        raise ValueError(code)

    result = asyncio.run(
        answers.answer_planned(
            pilot,
            "compare my elenia transaction in November 2026 vs November 2025",
            planner=planner,
        )
    )
    assert result.failure_category == "MODEL_PROVIDER_UNAVAILABLE"
    assert "specify the subject" not in result.answer
    assert "provider" in result.answer
    if code.endswith("429"):
        assert "Rephrasing" in result.answer


def test_provider_quota_response_is_sanitized(monkeypatch):
    import io
    import urllib.error

    from tapio.pilot.provider_transport import post

    def reject(*args, **kwargs):
        raise urllib.error.HTTPError(
            "https://example.test",
            429,
            "private message",
            {},
            io.BytesIO(b'{"error":{"code":"credit_balance_exhausted","message":"private"}}'),
        )

    monkeypatch.setattr("urllib.request.urlopen", reject)
    with pytest.raises(ValueError, match="^LIVE_PROVIDER_QUOTA_EXHAUSTED$"):
        post("synthetic", {})


def test_pilot_transport_keeps_model_and_settings_checks(monkeypatch, tmp_path):
    from tapio.pilot.config import MODEL, SETTINGS
    from tapio.pilot.service import AcceptedModel

    calls = []

    def post(key, payload):
        calls.append(payload)
        return {"model": MODEL}

    monkeypatch.setattr("tapio.pilot.provider_transport.post", post)
    model = AcceptedModel("synthetic", model=MODEL, protocol_dir=tmp_path)
    payload = {"model": MODEL, **SETTINGS}
    assert model._post(payload)["model"] == MODEL
    assert model.request_count == 1
    with pytest.raises(ValueError, match="PILOT_MODEL_SETTINGS_CHANGED"):
        model._post({**payload, "store": True})
    assert len(calls) == 1
