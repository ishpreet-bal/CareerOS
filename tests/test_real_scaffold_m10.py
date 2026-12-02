"""M10 scaffold: the Anthropic adapter against a fake client (no SDK, no network), the
approval record and the readiness check. Real execution stays impossible."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from typer.testing import CliRunner

from careeros.cli.main import app
from careeros.core.config import AppConfig, ModelProfile
from careeros.llm.contracts import (
    ModelError,
    ModelRateLimitError,
    ModelRequest,
    ModelTimeoutError,
    OutputSchema,
)
from careeros.llm.real.anthropic_adapter import AnthropicAdapter
from careeros.llm.real.approval import (
    ApprovalError,
    load_approval,
    readiness,
    write_approval,
)

PROFILE = ModelProfile(id="claude-tier2", provider="anthropic", provider_model="claude-sonnet-5-5",
                       tier=2)  # fmt: skip


class FakeMessages:
    def __init__(self, reply: Any = None, error: Exception | None = None) -> None:
        self.reply, self.error = reply, error
        self.sent: list[dict[str, Any]] = []

    def create(self, **params: Any) -> Any:
        self.sent.append(params)
        if self.error:
            raise self.error
        return self.reply


def _client(**kw: Any) -> Any:
    return SimpleNamespace(messages=FakeMessages(**kw))


def _msg(text: str, stop: str = "end_turn") -> Any:
    return SimpleNamespace(
        id="msg_1",
        stop_reason=stop,
        content=[
            SimpleNamespace(type="thinking", thinking=""),
            SimpleNamespace(type="text", text=text),
        ],
        usage=SimpleNamespace(input_tokens=120, output_tokens=40),
    )


REQ = ModelRequest(
    task_type="job.classify_role",
    prompt="Classify.",
    system="Be terse.",
    output_schema=OutputSchema(("x",)),
    effort="none",
    max_output_tokens=300,
)


def test_request_translation_and_response_parsing() -> None:
    client = _client(reply=_msg('{"output": {}}'))
    r = AnthropicAdapter(client).call(PROFILE, REQ)
    [sent] = client.messages.sent
    assert sent == {
        "model": "claude-sonnet-5-5",
        "max_tokens": 300,
        "messages": [{"role": "user", "content": "Classify."}],
        "output_config": {"effort": "low"},  # 'none' -> lowest API effort
        "system": "Be terse.",
    }
    assert (r.text, r.input_tokens, r.output_tokens, r.finish_reason) == (
        '{"output": {}}', 120, 40, "stop")  # fmt: skip
    assert r.provider_request_id == "msg_1"


def test_cap_and_refusal() -> None:
    capped = AnthropicAdapter(_client(reply=_msg("x", "max_tokens"))).call(PROFILE, REQ)
    assert capped.finish_reason == "length"
    r = AnthropicAdapter(_client(reply=_msg("partial", "refusal"))).call(PROFILE, REQ)
    assert r.finish_reason == "refusal" and r.text == ""


class _Err(Exception):
    def __init__(self, status: int | None) -> None:
        super().__init__("boom")
        self.status_code = status


class APITimeoutError(Exception):
    pass


@pytest.mark.parametrize(
    ("exc", "kind"),
    [(_Err(429), ModelRateLimitError), (_Err(529), ModelTimeoutError),
     (_Err(500), ModelTimeoutError), (APITimeoutError(), ModelTimeoutError),
     (_Err(400), ModelError)],
)  # fmt: skip
def test_error_mapping(exc: Exception, kind: type) -> None:
    with pytest.raises(kind) as info:
        AnthropicAdapter(_client(error=exc)).call(PROFILE, REQ)
    if kind is ModelError:
        assert type(info.value) is ModelError


def test_profile_needs_provider_model() -> None:
    with pytest.raises(ModelError):
        AnthropicAdapter(_client()).call(PROFILE.model_copy(update={"provider_model": None}), REQ)


def test_approval_record(tmp_path: Path) -> None:
    assert load_approval(tmp_path) is None
    rec = write_approval(tmp_path, provider="anthropic", models=["claude-tier3"],
                         monthly_cap_usd=5, days=30, approved_by="me")  # fmt: skip
    assert load_approval(tmp_path) == rec and not rec.expired()
    assert rec.expired(datetime.now(UTC) + timedelta(days=31))
    with pytest.raises(ApprovalError):
        write_approval(tmp_path, provider="anthropic", models=["x"], monthly_cap_usd=5,
                       days=365, approved_by="me")  # fmt: skip
    (tmp_path / "approvals" / "real-execution.yaml").write_text("provider: anthropic\n")
    with pytest.raises(ApprovalError):
        load_approval(tmp_path)


def test_readiness_reports_everything_missing(cfg: AppConfig, tmp_path: Path,
                                              monkeypatch: pytest.MonkeyPatch) -> None:  # fmt: skip
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    checks = {c.name: c for c in readiness(cfg, tmp_path)}
    assert not checks["approval record"].ok and not checks["API key"].ok
    assert checks["model profiles"].ok  # verified Haiku/Sonnet profiles are committed
    assert not checks["real mode configured"].ok  # but the committed config stays mock
    assert checks["kill switch"].ok
    (tmp_path / "KILL").write_text("")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-test-not-real")
    checks = {c.name: c for c in readiness(cfg, tmp_path)}
    assert not checks["kill switch"].ok and checks["API key"].ok
    assert "sk-test" not in checks["API key"].detail  # never shown


def test_real_cli(cfg: AppConfig) -> None:
    r = CliRunner()
    out = r.invoke(app, ["real", "check"]).output
    assert "[ ] approval record" in out and "re-checks the approval" in out
    refused = r.invoke(app, ["real", "approve", "--model", "claude-tier3", "--cap", "5"])
    assert refused.exit_code == 2
    res = r.invoke(app, ["real", "approve", "--model", "claude-tier3", "--cap", "5", "--by", "me",
                         "--i-understand-this-costs-money"])  # fmt: skip
    assert res.exit_code == 0 and "enables nothing" in res.output
    assert "[x] approval record" in r.invoke(app, ["real", "check"]).output
