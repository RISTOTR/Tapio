"""Pilot HTTP transport with sanitized quota diagnostics; frozen core stays unchanged."""

import json
import urllib.error
import urllib.request


def post(key, payload):
    request = urllib.request.Request(
        "https://api.openai.com/v1/chat/completions",
        data=json.dumps(payload).encode(),
        headers={"Authorization": "Bearer " + key, "Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(request, timeout=40) as response:
            return json.load(response)
    except urllib.error.HTTPError as exc:
        # Never retain response bodies/headers, request objects or credentials in errors.
        if exc.code == 429:
            try:
                error = json.loads(exc.read()).get("error", {})
                quota = (
                    error.get("code")
                    in {
                        "credit_balance_exhausted",
                        "insufficient_quota",
                        "billing_hard_limit_reached",
                    }
                    or error.get("type") == "insufficient_quota"
                )
            except (ValueError, TypeError, AttributeError):
                quota = False
            if quota:
                raise ValueError("LIVE_PROVIDER_QUOTA_EXHAUSTED") from None
        raise ValueError(f"LIVE_PROVIDER_HTTP_{exc.code}") from None
    except (urllib.error.URLError, TimeoutError):
        raise ValueError("LIVE_PROVIDER_UNAVAILABLE") from None
