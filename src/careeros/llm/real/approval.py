"""M10 approval record and readiness check. Nothing here enables real execution.

The architecture (section 13, M10) requires a written approval naming the provider, the
models, a budget cap and an expiry before any real call. That record lives in the data
directory (never in git): ``<data dir>/approvals/real-execution.yaml``. A kill switch -
the file ``<data dir>/KILL`` - blocks real calls whenever it exists.

``readiness`` lists every precondition and whether it is met, so you can see exactly
what is left to connect. The code locks (config validators, registry, safety gate) stay
closed until the M10 change described in ``docs/CONNECTING.md`` is made and reviewed.
"""

from __future__ import annotations

import importlib.util
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from careeros.core.config import AppConfig, ModelProfile
from careeros.core.errors import CareerOSError
from careeros.llm.contracts import RealExecutionBlockedError
from careeros.llm.real.anthropic_adapter import API_KEY_ENV, KEY_FILE, load_api_key

APPROVAL_FILE = Path("approvals") / "real-execution.yaml"
KILL_FILE = "KILL"
#: Hosts a real provider needs in the environment's network policy.
PROVIDER_HOSTS = {"anthropic": "api.anthropic.com"}


class ApprovalError(CareerOSError):
    pass


class RealExecutionApproval(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)

    provider: str = Field(pattern=r"^[a-z][a-z0-9_]{1,30}$")
    #: Model profile ids (from models.yaml) the approval covers.
    models: list[str] = Field(min_length=1)
    monthly_cap_usd: float = Field(gt=0, le=1000)
    approved_by: str = Field(min_length=1)
    approved_at: datetime
    expires_at: datetime
    note: str | None = None

    def expired(self, now: datetime | None = None) -> bool:
        return (now or datetime.now(UTC)) >= self.expires_at


def approval_path(data_dir: Path) -> Path:
    return data_dir / APPROVAL_FILE


def load_approval(data_dir: Path) -> RealExecutionApproval | None:
    p = approval_path(data_dir)
    if not p.exists():
        return None
    try:
        return RealExecutionApproval.model_validate(yaml.safe_load(p.read_text()) or {})
    except (ValidationError, yaml.YAMLError) as exc:
        raise ApprovalError(f"invalid approval record {p}: {exc}") from exc


def write_approval(
    data_dir: Path,
    *,
    provider: str,
    models: list[str],
    monthly_cap_usd: float,
    days: int,
    approved_by: str,
    note: str | None = None,
) -> RealExecutionApproval:
    if not 1 <= days <= 90:
        raise ApprovalError("an approval must expire within 1-90 days")
    now = datetime.now(UTC).replace(microsecond=0)
    rec = RealExecutionApproval(
        provider=provider,
        models=models,
        monthly_cap_usd=monthly_cap_usd,
        approved_by=approved_by,
        approved_at=now,
        expires_at=now + timedelta(days=days),
        note=note,
    )
    p = approval_path(data_dir)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(yaml.safe_dump(rec.model_dump(mode="json"), sort_keys=False))
    return rec


def approval_guard(cfg: AppConfig, data_dir: Path) -> Callable[[ModelProfile], None]:
    """The per-call approval check for the safety gate (re-reads the record each call, so
    revoking it, letting it expire or creating the KILL file takes effect immediately)."""

    def check(profile: ModelProfile) -> None:
        if (data_dir / KILL_FILE).exists():
            raise RealExecutionBlockedError(f"Kill switch {data_dir / KILL_FILE} is set.")
        try:
            appr = load_approval(data_dir)
        except ApprovalError as exc:
            raise RealExecutionBlockedError(str(exc)) from exc
        if appr is None:
            raise RealExecutionBlockedError("No real-execution approval record.")
        if appr.expired():
            raise RealExecutionBlockedError(f"The approval expired {appr.expires_at:%Y-%m-%d}.")
        if appr.provider != profile.provider or profile.id not in appr.models:
            raise RealExecutionBlockedError(f"The approval does not cover {profile.id!r}.")
        if cfg.budgets.real_monthly_usd > appr.monthly_cap_usd + 1e-9:
            raise RealExecutionBlockedError(
                f"budgets.real_monthly_usd ${cfg.budgets.real_monthly_usd:.2f} exceeds the "
                f"approved cap ${appr.monthly_cap_usd:.2f}."
            )

    return check


@dataclass(frozen=True)
class Check:
    name: str
    ok: bool
    detail: str


def readiness(cfg: AppConfig, data_dir: Path, provider: str = "anthropic") -> list[Check]:
    out: list[Check] = []
    try:
        appr = load_approval(data_dir)
    except ApprovalError as exc:
        appr = None
        out.append(Check("approval record", False, str(exc)))
    else:
        if appr is None:
            out.append(
                Check(
                    "approval record",
                    False,
                    f"none at {approval_path(data_dir)} (`careeros real approve`)",
                )
            )
        elif appr.expired():
            out.append(Check("approval record", False, f"expired {appr.expires_at:%Y-%m-%d}"))
        elif appr.provider != provider:
            out.append(Check("approval record", False, f"covers {appr.provider}, not {provider}"))
        else:
            out.append(
                Check(
                    "approval record",
                    True,
                    f"{appr.models}, cap ${appr.monthly_cap_usd:.2f}/month, "
                    f"expires {appr.expires_at:%Y-%m-%d}",
                )
            )
    out.append(
        Check(
            "kill switch",
            not (data_dir / KILL_FILE).exists(),
            f"{data_dir / KILL_FILE} "
            + ("EXISTS: real calls blocked" if (data_dir / KILL_FILE).exists() else "absent"),
        )
    )
    out.append(
        Check(
            "API key",
            bool(load_api_key()),
            f"${API_KEY_ENV} or {KEY_FILE} "
            + ("found" if load_api_key() else "not found")
            + " (value never shown)",
        )
    )
    out.append(
        Check(
            "SDK installed",
            importlib.util.find_spec(provider) is not None,
            f"pip install -e '.[{provider}]'",
        )
    )
    profiles = [m for m in cfg.models if m.provider == provider]
    priced = [
        m
        for m in profiles
        if m.provider_model and m.pricing.verified_at and not m.pricing.simulated
    ]
    out.append(
        Check(
            "model profiles",
            bool(priced),
            f"{len(priced)}/{len(profiles)} {provider} profiles have provider_model and"
            " verified pricing (see config/models.real.example.yaml)",
        )
    )
    out.append(
        Check(
            "network",
            True,
            f"{PROVIDER_HOSTS.get(provider, '?')} must be reachable from where CareerOS runs",
        )
    )
    real = cfg.execution.mode == "real"
    out.append(
        Check(
            "real mode configured",
            real,
            f"mode={cfg.execution.mode}, real_models={list(cfg.execution.real_models)}, "
            f"real_monthly_usd=${cfg.budgets.real_monthly_usd:.2f}",
        )
    )
    return out
