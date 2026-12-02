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
import os
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from careeros.core.config import AppConfig
from careeros.core.errors import CareerOSError
from careeros.llm.real.anthropic_adapter import API_KEY_ENV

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
            bool(os.environ.get(API_KEY_ENV)),
            f"${API_KEY_ENV} {'is set' if os.environ.get(API_KEY_ENV) else 'is not set'}"
            " (value never shown)",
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
            False,
            f"allow {PROVIDER_HOSTS.get(provider, '?')} in the environment's network "
            "policy (cannot be verified from here)",
        )
    )
    locked = cfg.execution.mode != "real"
    out.append(
        Check(
            "code locks",
            False,
            "closed (as designed): real mode, real providers and real budgets are "
            "rejected until the M10 change in docs/CONNECTING.md"
            if locked
            else "open",
        )
    )
    return out
