"""M10: approval-bound real execution, exercised with a fake Anthropic client (no SDK, no
network, no money). Every lock is checked: config, approval record, model coverage,
expiry, kill switch, cap, real budget ledger, and no simulator mixed into real mode."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import yaml

from careeros.context import AppContext, open_context_at
from careeros.core.config import AppConfig
from careeros.core.errors import ConfigError
from careeros.domain.models import ObjectiveStatus
from careeros.llm.contracts import RealExecutionBlockedError
from careeros.llm.real.anthropic_adapter import AnthropicAdapter, extract_json_object
from careeros.llm.real.approval import approval_path, write_approval
from careeros.manager.manager import CareerManager, ObjectiveRequest

APPROVED = ("claude-tier3", "claude-tier2")


def real_cfg(cfg: AppConfig, **budgets: Any) -> AppConfig:
    data = cfg.model_dump()
    data["execution"].update(mode="real", allow_real_models=True, real_models=list(APPROVED))
    data["budgets"].update({"real_monthly_usd": 5.0, **budgets})
    return AppConfig.model_validate(data)


class FakeClaude:
    """Stands in for ``anthropic.Anthropic()``: replies with a fenced JSON payload."""

    def __init__(self) -> None:
        self.sent: list[dict[str, Any]] = []
        self.messages = self

    def create(self, **params: Any) -> Any:
        self.sent.append(params)
        payload = {
            "output": {"role_family": "swe", "rationale": "It is a software role."},
            "confidence": 0.92,
            "evidence": [],
            "assumptions": [],
            "unresolved_questions": [],
            "recommended_next_steps": [],
        }
        return SimpleNamespace(
            id=f"msg_{len(self.sent)}",
            stop_reason="end_turn",
            content=[
                SimpleNamespace(type="text", text="```json\n" + json.dumps(payload) + "\n```")
            ],
            usage=SimpleNamespace(input_tokens=400, output_tokens=120),
        )


@pytest.fixture
def real(cfg: AppConfig, data_dir: Path) -> AppContext:
    write_approval(data_dir, provider="anthropic", models=list(APPROVED), monthly_cap_usd=5,
                   days=30, approved_by="test")  # fmt: skip
    return open_context_at(real_cfg(cfg), data_dir)


def _run(ctx: AppContext, client: FakeClaude) -> tuple[CareerManager, int]:
    m = CareerManager(ctx, adapter=AnthropicAdapter(client))
    oid = m.submit(
        ObjectiveRequest(
            title="triage", kind="job_triage", inputs={"text": "Backend intern, Python, Go."}
        )
    )
    m.run(oid)
    return m, oid


# ====================================================================== config
def test_real_mode_needs_every_switch(cfg: AppConfig) -> None:
    base = cfg.model_dump()
    for execution, real_budget in (
        ({"mode": "real"}, 5.0),  # no allow_real_models / real_models
        ({"mode": "real", "allow_real_models": True, "real_models": list(APPROVED)}, 0.0),
        ({"mode": "mock", "allow_real_models": True}, 0.0),
        ({"mode": "mock"}, 5.0),  # a real budget outside real mode
        ({"mode": "real", "allow_real_models": True, "real_models": ["mock-small"]}, 5.0),
        ({"mode": "real", "allow_real_models": True, "real_models": ["nope"]}, 5.0),
    ):
        data = json.loads(json.dumps(base, default=str))
        data["execution"].update(execution)
        data["budgets"]["real_monthly_usd"] = real_budget
        with pytest.raises(ValueError):
            AppConfig.model_validate(data)
    ok = real_cfg(cfg)
    assert [m.id for m in ok.enabled_models()] == ["claude-tier2", "claude-tier3"]  # no mocks


def test_committed_config_never_enables_real_models(cfg: AppConfig) -> None:
    assert cfg.execution.mode == "mock" and cfg.budgets.real_monthly_usd == 0
    assert {m.provider for m in cfg.enabled_models()} == {"mock"}


def test_unverified_pricing_is_refused(cfg: AppConfig, tmp_path: Path) -> None:
    d = tmp_path / "c"
    import shutil

    shutil.copytree(cfg.config_dir or "", d)
    models = yaml.safe_load((d / "models.yaml").read_text())
    for m in models["models"]:
        if m["id"] == "claude-tier3":
            m["pricing"]["verified_at"] = None
    (d / "models.yaml").write_text(yaml.safe_dump(models))
    main = yaml.safe_load((d / "careeros.example.yaml").read_text())
    main["execution"].update(mode="real", allow_real_models=True, real_models=["claude-tier3"])
    main["budgets"]["real_monthly_usd"] = 5.0
    (d / "careeros.yaml").write_text(yaml.safe_dump(main))
    from careeros.core.config import load_config

    with pytest.raises(ConfigError, match="verified"):
        load_config(d)


# ====================================================================== approved run
def test_approved_run_uses_claude_and_the_real_ledger(real: AppContext) -> None:
    client = FakeClaude()
    _, oid = _run(real, client)
    assert real.orchestration.get_objective(oid).status is ObjectiveStatus.DONE
    rows = real.db.query("SELECT * FROM model_calls")
    assert rows and {r["provider"] for r in rows} == {"anthropic"}
    assert {r["cost_is_simulated"] for r in rows} == {0}
    assert all(r["cost_usd"] > 0 for r in rows if r["status"] == "ok")
    month = real.db.query_one("SELECT * FROM budgets WHERE scope='global_month'")
    assert month["mode"] == "real" and month["limit_usd"] == 5.0 and month["spent_usd"] > 0
    assert client.sent[0]["model"] == "claude-haiku-5-5"  # cheapest model meeting the floor


@pytest.mark.parametrize("breach", ["no_record", "expired", "not_covered", "kill", "over_cap"])
def test_every_lock_blocks_the_call(real: AppContext, breach: str) -> None:
    record = approval_path(real.data_dir)
    if breach == "no_record":
        record.unlink()
    elif breach == "expired":
        data = yaml.safe_load(record.read_text())
        data["expires_at"] = (datetime.now(UTC) - timedelta(days=1)).isoformat()
        record.write_text(yaml.safe_dump(data))
    elif breach == "not_covered":
        write_approval(real.data_dir, provider="anthropic", models=["claude-tier2"],
                       monthly_cap_usd=5, days=30, approved_by="t")  # fmt: skip
    elif breach == "kill":
        (real.data_dir / "KILL").write_text("")
    elif breach == "over_cap":
        write_approval(real.data_dir, provider="anthropic", models=list(APPROVED),
                       monthly_cap_usd=2, days=30, approved_by="t")  # fmt: skip
    client = FakeClaude()
    with pytest.raises(RealExecutionBlockedError):
        _run(real, client)
    assert client.sent == []


def test_kill_switch_stops_a_running_session_between_calls(real: AppContext) -> None:
    client = FakeClaude()
    m = CareerManager(real, adapter=AnthropicAdapter(client))  # approval valid at start
    (real.data_dir / "KILL").write_text("")  # then pulled
    oid = m.submit(ObjectiveRequest(title="t", kind="job_triage", inputs={"text": "Intern."}))
    m.run(oid)
    assert client.sent == []  # re-checked per call
    assert real.db.query("SELECT * FROM model_calls WHERE provider='anthropic'") == [] or all(
        r["status"] != "ok" for r in real.db.query("SELECT * FROM model_calls")
    )


def test_real_cap_stops_spending(cfg: AppConfig, data_dir: Path) -> None:
    write_approval(data_dir, provider="anthropic", models=list(APPROVED), monthly_cap_usd=5,
                   days=30, approved_by="t")  # fmt: skip
    ctx = open_context_at(real_cfg(cfg, real_monthly_usd=0.0001), data_dir)
    client = FakeClaude()
    _, oid = _run(ctx, client)
    assert client.sent == []  # the worst-case reservation does not fit the real cap
    assert ctx.orchestration.get_objective(oid).status is not ObjectiveStatus.DONE


def test_extract_json_object() -> None:
    assert extract_json_object('```json\n{"a": 1}\n```') == '{"a": 1}'
    assert extract_json_object('Here you go: {"a": {"b": 2}} done') == '{"a": {"b": 2}}'
    assert extract_json_object("no json") == "no json"
