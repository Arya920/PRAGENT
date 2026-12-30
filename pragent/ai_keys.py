"""Checking the AI provider keys users add on the AI Models page."""

from __future__ import annotations

import re
from typing import Any, Callable, Dict

from .errors import describe
from .llm import make_client, ping

KEY_RE = re.compile(r"^[\x21-\x7e]{8,512}$")
# The provider accepted the key even though the test request produced no usable answer.
_ACCEPTED = ("llm_model_unavailable", "llm_rate_limited", "llm_policy_blocked", "llm_bad_request", "llm_empty",
             "llm_bad_json", "llm_prompt_too_large")
KeyChecker = Callable[[str, str], Dict[str, Any]]   # (provider, key) -> {"status", "code", "message"}


def mask(secret: str) -> str:
    """'••••abcd': enough to recognise a credential, never enough to use it."""
    return "••••" + (secret[-4:] if len(secret) >= 12 else "")


def interpret(provider_name: str, outcome: Dict[str, Any]) -> Dict[str, Any]:
    """A ping outcome (llm.ping) -> valid | invalid | unverified, with a sentence for the user."""
    code = str(outcome.get("code") or "")
    if outcome.get("ok"):
        return {"status": "valid", "code": "", "message": f"{provider_name} accepted the key and answered."}
    if code == "llm_auth":
        return {"status": "invalid", "code": code,
                "message": f"{provider_name} rejected this key. Check that it was copied completely and is still "
                           "active."}
    if code == "llm_quota":
        return {"status": "valid", "code": code,
                "message": f"{provider_name} accepted the key, but the account has no free allowance or credit left "
                           "right now."}
    if code in _ACCEPTED:
        return {"status": "valid", "code": code,
                "message": f"{provider_name} accepted the key (the test model reported: "
                           f"{describe(code)['title'].lower()})."}
    return {"status": "unverified", "code": code,
            "message": f"The key could not be confirmed: {describe(code)['title'].lower()}. You can still add it; "
                       "PRAgent checks it again when it is used."}


def default_checker(settings: Any) -> KeyChecker:
    """Sends one tiny request to the provider's first configured model, using the key being checked."""

    def check(provider: str, key: str) -> Dict[str, Any]:
        name = str((settings.providers.get(provider) or {}).get("name") or provider)
        master, workers = settings.lineup({provider: key})
        spec = next((s for s in master + workers if s.provider == provider and s.ready), None)
        if spec is None:
            return {"status": "unverified", "code": "",
                    "message": f"No {name} model is configured on this server, so the key could not be tested."}
        limit = float(settings.key_check_seconds)
        outcome = ping(make_client(spec, settings), timeout=limit, first_token=min(20.0, limit))
        return dict(interpret(name, outcome), seconds=outcome.get("seconds"))

    return check
