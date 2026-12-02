"""Maps provider names to adapter instances.

Offline simulators can always be registered. A real adapter (M10) only with
``allow_real=True``, which the Career Manager passes only in real mode after the approval
record has been checked; every call is checked again by the safety gate.
"""

from __future__ import annotations

from careeros.core.config import OFFLINE_PROVIDERS, REAL_PROVIDERS, ModelProfile
from careeros.llm.base import ModelAdapter
from careeros.llm.contracts import RealExecutionBlockedError


class AdapterRegistry:
    def __init__(self) -> None:
        self._adapters: dict[str, ModelAdapter] = {}

    def register(self, adapter: ModelAdapter, *, allow_real: bool = False) -> None:
        offline = bool(getattr(adapter, "offline", False))
        if offline and adapter.provider in OFFLINE_PROVIDERS:
            self._adapters[adapter.provider] = adapter
            return
        if allow_real and not offline and adapter.provider in REAL_PROVIDERS:
            self._adapters[adapter.provider] = adapter
            return
        raise RealExecutionBlockedError(
            f"Refusing to register {type(adapter).__name__} for provider "
            f"{adapter.provider!r}: real adapters need an approved real-mode configuration."
        )

    def for_profile(self, profile: ModelProfile) -> ModelAdapter:
        try:
            return self._adapters[profile.provider]
        except KeyError:
            raise RealExecutionBlockedError(
                f"No adapter is available for provider {profile.provider!r}."
            ) from None

    @property
    def providers(self) -> frozenset[str]:
        return frozenset(self._adapters)
