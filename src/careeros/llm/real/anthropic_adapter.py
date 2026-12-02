"""Anthropic (Claude) adapter - M10 scaffold. NOT ACTIVE.

This class is complete and unit-tested against a fake client, but it cannot be used:
``offline = False``, so ``AdapterRegistry.register`` and the per-call safety gate refuse
it, and the config loader rejects real mode, real providers and any real budget. Turning
it on is the M10 approval step described in ``docs/CONNECTING.md`` - you choose the
models, the budget cap and an expiry, and the locks are opened deliberately.

Requires the optional dependency: ``pip install -e ".[anthropic]"`` (official SDK).

Design notes:
* The SDK's own retries are disabled (``max_retries=0``): every retry must go through the
  Career Manager so it is budgeted, recorded and fenced. A hidden SDK retry would be a
  second, unaccounted charge.
* Effort: CareerOS's abstract levels map to the API's ``output_config.effort``. Current
  models think adaptively and do not allow thinking to be disabled, so ``none`` maps to
  ``low``.
* ``max_output_tokens`` (the hard cap the gateway reserved for) is sent as ``max_tokens``;
  a reply cut at the cap is reported as ``finish_reason="length"``.
* A safety refusal (``stop_reason == "refusal"``) is reported as ``finish_reason=
  "refusal"`` with no text, so the manager treats it as a failed attempt.
"""

from __future__ import annotations

import os
import re
import time
from pathlib import Path
from typing import Any, ClassVar

from careeros.core.config import Effort, ModelProfile
from careeros.llm.contracts import (
    ModelError,
    ModelRateLimitError,
    ModelRequest,
    ModelResponse,
    ModelTimeoutError,
)

API_EFFORT: dict[Effort, str] = {
    "none": "low",
    "low": "low",
    "medium": "medium",
    "high": "high",
    "max": "max",
}
API_KEY_ENV = "ANTHROPIC_API_KEY"
#: Where `careeros real set-key` stores the key on your own computer (0600, outside git).
KEY_FILE = Path("~/.config/careeros/anthropic_api_key").expanduser()


def load_api_key() -> str | None:
    """$ANTHROPIC_API_KEY, else the key file written by `careeros real set-key`."""
    env = os.environ.get(API_KEY_ENV)
    if env:
        return env
    try:
        key = KEY_FILE.read_text(encoding="utf-8").strip()
    except OSError:
        return None
    return key or None


def _default_client(timeout_s: float) -> Any:
    import anthropic  # optional extra

    return anthropic.Anthropic(api_key=load_api_key(), max_retries=0, timeout=timeout_s)


class AnthropicAdapter:
    provider: ClassVar[str] = "anthropic"
    #: Real network calls that cost money: never registrable before M10 approval.
    offline: ClassVar[bool] = False
    mode_label: ClassVar[str] = "real"
    supports_provider_idempotency: ClassVar[bool] = False

    def __init__(self, client: Any = None, *, timeout_s: float = 120.0) -> None:
        self._client = client if client is not None else _default_client(timeout_s)

    def map_effort(self, effort: Effort) -> dict[str, Any]:
        return {"output_config": {"effort": API_EFFORT[effort]}}

    def build_params(self, profile: ModelProfile, request: ModelRequest) -> dict[str, Any]:
        if not profile.provider_model:
            raise ModelError(f"model profile {profile.id!r} has no provider_model")
        params: dict[str, Any] = {
            "model": profile.provider_model,
            "max_tokens": request.max_output_tokens,
            "messages": [{"role": "user", "content": request.prompt}],
            **self.map_effort(request.effort),
        }
        if request.system:
            params["system"] = request.system
        return params

    def call(self, profile: ModelProfile, request: ModelRequest) -> ModelResponse:
        params = self.build_params(profile, request)
        start = time.monotonic()
        try:
            msg = self._client.messages.create(**params)
        except Exception as exc:
            raise _map_error(exc, int((time.monotonic() - start) * 1000)) from exc
        latency = int((time.monotonic() - start) * 1000)
        stop = getattr(msg, "stop_reason", None)
        text = (
            ""
            if stop == "refusal"
            else "".join(
                getattr(b, "text", "") for b in msg.content if getattr(b, "type", "") == "text"
            )
        )
        text = extract_json_object(text)
        finish = {"end_turn": "stop", "max_tokens": "length", "refusal": "refusal"}.get(
            str(stop), str(stop)
        )
        return ModelResponse(
            text=text,
            input_tokens=int(msg.usage.input_tokens),
            output_tokens=int(msg.usage.output_tokens),
            latency_ms=latency,
            finish_reason=finish,
            provider_request_id=getattr(msg, "id", None),
        )


_FENCE = re.compile(r"^```(?:json)?\s*(.*?)\s*```$", re.S)


def extract_json_object(text: str) -> str:
    """CareerOS asks for one JSON object. Real models sometimes wrap it in a ```json
    fence or add a sentence around it: return the outermost {...} when the text is not
    already bare JSON (the gateway still validates it; nothing is repaired or invented)."""
    t = text.strip()
    m = _FENCE.match(t)
    if m:
        t = m.group(1).strip()
    if t.startswith("{") and t.endswith("}"):
        return t
    start, end = t.find("{"), t.rfind("}")
    return t[start : end + 1] if 0 <= start < end else text


def _map_error(exc: Exception, latency_ms: int) -> ModelError:
    """SDK exceptions -> CareerOS model errors (no usage is known for a failed call;
    the gateway charges the reservation conservatively when it cannot tell)."""
    status = getattr(exc, "status_code", None)
    name = type(exc).__name__
    if status == 429:
        return ModelRateLimitError(f"anthropic: rate limited ({exc})", latency_ms=latency_ms)
    if name == "APITimeoutError" or status == 408:
        return ModelTimeoutError(f"anthropic: timeout ({exc})", latency_ms=latency_ms)
    if isinstance(status, int) and status >= 500:  # includes 529 overloaded
        return ModelTimeoutError(f"anthropic: server error {status}", latency_ms=latency_ms)
    if name == "APIConnectionError":
        return ModelTimeoutError(f"anthropic: connection error ({exc})", latency_ms=latency_ms)
    return ModelError(f"anthropic: {name} {status or ''} {exc}".strip(), latency_ms=latency_ms)
