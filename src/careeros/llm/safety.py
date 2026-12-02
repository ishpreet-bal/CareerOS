"""The real-execution gate. Checked on every call, independently of config validation.

Offline simulators run only in mock/scripted modes. A real provider (M10) runs only when
ALL of these hold, re-checked per call:

1. ``execution.mode == "real"`` and ``allow_real_models``;
2. the profile is a real provider listed in ``execution.real_models``;
3. the adapter is that provider's real adapter;
4. a valid, unexpired approval record names the provider and this model, and its cap is
   at least ``budgets.real_monthly_usd``;
5. no kill switch file exists.

The monthly cap itself is enforced by the real budget ledger (reservations before every
call). In real mode no simulator is ever called: outputs are never silently fake.
"""

from __future__ import annotations

from collections.abc import Callable

from careeros.core.config import OFFLINE_PROVIDERS, REAL_PROVIDERS, AppConfig, ModelProfile
from careeros.llm.base import ModelAdapter
from careeros.llm.contracts import RealExecutionBlockedError

ALLOWED_MODES = frozenset({"mock", "scripted"})

#: Raises RealExecutionBlockedError unless an approval covers ``profile`` (see
#: ``llm/real/approval.py``). Without one, real calls are always refused.
ApprovalCheck = Callable[[ModelProfile], None]


def check_call_allowed(
    config: AppConfig,
    profile: ModelProfile,
    adapter: ModelAdapter,
    approval_check: ApprovalCheck | None = None,
) -> None:
    offline_adapter = bool(getattr(adapter, "offline", False))
    if profile.provider in OFFLINE_PROVIDERS:
        if config.execution.mode not in ALLOWED_MODES:
            raise RealExecutionBlockedError(
                f"Mode {config.execution.mode!r}: simulated model {profile.id!r} is not used."
            )
        if not offline_adapter or adapter.provider not in OFFLINE_PROVIDERS:
            raise RealExecutionBlockedError(
                f"Adapter {type(adapter).__name__} is not an offline simulator."
            )
        if not profile.enabled:
            raise RealExecutionBlockedError(f"Model {profile.id!r} is disabled.")
        return
    # ---- a real provider
    ex = config.execution
    if ex.mode != "real" or not ex.allow_real_models:
        raise RealExecutionBlockedError(
            f"Model {profile.id!r} uses provider {profile.provider!r}; real providers need "
            "mode 'real' and an approval (docs/CONNECTING.md)."
        )
    if profile.provider not in REAL_PROVIDERS or profile.id not in ex.real_models:
        raise RealExecutionBlockedError(f"Model {profile.id!r} is not an approved real model.")
    if offline_adapter or adapter.provider != profile.provider:
        raise RealExecutionBlockedError(
            f"Adapter {type(adapter).__name__} does not serve {profile.provider!r}."
        )
    if approval_check is None:
        raise RealExecutionBlockedError("No approval check is configured for real calls.")
    approval_check(profile)
