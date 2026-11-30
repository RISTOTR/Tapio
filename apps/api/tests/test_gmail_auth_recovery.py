"""Network outages must not tell the user to replace a valid Gmail grant."""

import json
from types import SimpleNamespace

import pytest
import requests
from google.auth.exceptions import RefreshError, TransportError

from integrations.gmail.auth import SCOPES, GmailSettings, credentials
from tapio.tools.errors import ToolFailure


@pytest.mark.parametrize(
    "error,expected",
    [
        (TransportError("private transport details"), "GMAIL_API_FAILURE"),
        (requests.ConnectionError("private connection details"), "GMAIL_API_FAILURE"),
        (requests.Timeout("private timeout details"), "GMAIL_API_FAILURE"),
        (RefreshError("invalid_grant"), "AUTHENTICATION_REQUIRED"),
        (RefreshError("server_error", retryable=True), "GMAIL_API_FAILURE"),
    ],
)
def test_refresh_failure_classification(tmp_path, monkeypatch, error, expected):
    token = tmp_path / "token.json"
    original = json.dumps({"scopes": list(SCOPES)})
    token.write_text(original)

    def refresh(request):
        raise error

    fake = SimpleNamespace(expired=True, refresh_token="synthetic", refresh=refresh)
    monkeypatch.setattr(
        "google.oauth2.credentials.Credentials.from_authorized_user_info", lambda _: fake
    )
    with pytest.raises(ToolFailure) as caught:
        credentials(GmailSettings(token=token))
    assert str(caught.value) == expected
    assert token.read_text() == original


@pytest.mark.parametrize(
    "status,expected",
    [(401, "AUTHENTICATION_REQUIRED"), (429, "GMAIL_API_FAILURE"), (503, "GMAIL_API_FAILURE")],
)
def test_grant_inspection_failure_classification(tmp_path, monkeypatch, status, expected):
    token = tmp_path / "token.json"
    original = json.dumps({"scopes": list(SCOPES)})
    token.write_text(original)
    fake = SimpleNamespace(expired=False, valid=True, token="synthetic")
    monkeypatch.setattr(
        "google.oauth2.credentials.Credentials.from_authorized_user_info", lambda _: fake
    )
    response = requests.Response()
    response.status_code = status
    monkeypatch.setattr("requests.get", lambda *args, **kwargs: response)
    with pytest.raises(ToolFailure) as caught:
        credentials(GmailSettings(token=token))
    assert str(caught.value) == expected
    assert token.read_text() == original


@pytest.mark.parametrize("reason", ["accessNotConfigured", "SERVICE_DISABLED"])
def test_disabled_api_is_not_a_login_failure(reason):
    from integrations.gmail.client import GmailClient
    from tapio.pilot.evidence_routing import gmail_failure_reason, needs_gmail_auth

    class Disabled(Exception):
        content = json.dumps({"error": {"errors": [{"reason": reason}]}}).encode()

    def execute(**kwargs):
        raise Disabled("private Google details")

    with pytest.raises(ToolFailure) as caught:
        GmailClient.execute(SimpleNamespace(execute=execute))
    assert str(caught.value) == "GMAIL_API_DISABLED"
    grouped = ExceptionGroup("MCP wrapper", [caught.value])
    assert not needs_gmail_auth(grouped)
    assert "Enable the Gmail API" in gmail_failure_reason(grouped)
    assert "private Google details" not in gmail_failure_reason(grouped)
