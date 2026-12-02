"""Target-role ranking, degree filtering from listing data, versioned packages with apply
kits, the applications dashboard, `careeros run`, and API-key loading."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from typer.testing import CliRunner

from careeros.cli.main import app
from careeros.context import AppContext
from careeros.discovery.analysis import degree_requirement
from careeros.discovery.service import add_manual, assess_all, assess_job
from careeros.documents.service import prepare_deterministic
from careeros.domain.models import EligibilityVerdict
from careeros.matching.scorer import match_all, target_score
from careeros.profile.importer import import_profile
from careeros.tracking.dashboard import application_records, build_dashboard
from tests.conftest import REPO_ROOT


@pytest.fixture
def world(ctx: AppContext, tmp_path: Path) -> AppContext:
    import yaml

    src = REPO_ROOT / "examples" / "profile"
    data = yaml.safe_load((src / "profile.example.yaml").read_text())
    data["profile"]["preferences"]["target_roles"] = ["AI engineer", "LLM"]
    (tmp_path / "sample-essay.md").write_text((src / "sample-essay.md").read_text())
    (tmp_path / "p.yaml").write_text(yaml.safe_dump(data))
    import_profile(ctx, tmp_path / "p.yaml")
    return ctx


def test_target_roles_rank_first(world: AppContext) -> None:
    ai, _ = add_manual(world, company="Northwind (synthetic)", title="AI Engineer Intern",
                       text="Requirements:\n- Python", location="Toronto, ON")  # fmt: skip
    swe, _ = add_manual(world, company="Contoso (synthetic)", title="Software Intern",
                        text="Requirements:\n- Python", location="Toronto, ON")  # fmt: skip
    assess_all(world)
    scores = {m.job_id: m for m in match_all(world)}
    assert scores[ai.id or 0].score > scores[swe.id or 0].score
    assert scores[ai.id or 0].components["target_role"] == 1.0
    assert target_score(swe, []) == 0.5  # no targets set: neutral


def test_listing_degrees_filter_grad_only_roles(world: AppContext) -> None:
    assert degree_requirement("Listing data from SimplifyJobs: x. Degrees: PhD.") == "phd"
    assert degree_requirement("Degrees: Bachelor's, Master's.") == "bachelor"
    assert degree_requirement("", "Research Intern - PhD") == "phd"
    job, _ = add_manual(world, company="X", title="Research Scientist Intern",
                        text="Listing data from SimplifyJobs: AI/ML/Data internship. "
                             "Degrees: Master's, PhD.", location="Toronto, ON")  # fmt: skip
    a, _ = assess_job(world, job.id or 0)
    assert a.verdict is EligibilityVerdict.INELIGIBLE and "degree_level" in a.blocking_criteria


def test_versioned_packages_and_apply_kit(world: AppContext) -> None:
    job, _ = add_manual(world, company="Northwind (synthetic)", title="ML Intern - Summer 2027",
                        text="Requirements:\n- Python and PyTorch", location="Toronto, ON",
                        url="https://example.com/job")  # fmt: skip
    p1 = prepare_deterministic(world, job.id or 0)
    p2 = prepare_deterministic(world, job.id or 0)
    root = world.data_dir / "exports" / f"job-{job.id}"
    assert {d.name for d in root.iterdir()} == {"v1", "v2"}
    meta = json.loads((root / "v2" / "meta.json").read_text())
    assert meta["version"] == 2 and meta["letter_passed"] and meta["keyword_coverage"] == 1.0
    kit = (root / "v2" / "apply.md").read_text()
    assert "https://example.com/job" in kit and "answer yourself" in kit
    assert p1.application_id == p2.application_id
    [rec] = application_records(world)
    assert rec["version"] == 2 and rec["folder"] == root / "v2"


def test_dashboard_lists_applications_with_their_documents(world: AppContext) -> None:
    from careeros.domain.models import ApplicationStatus as S
    from careeros.tracking.lifecycle import transition

    job, _ = add_manual(world, company="Northwind (synthetic)", title="AI Engineer Intern",
                        text="Requirements:\n- Python", location="Toronto, ON")  # fmt: skip
    pkg = prepare_deterministic(world, job.id or 0)
    transition(world, pkg.application_id, S.SUBMITTED)
    page = build_dashboard(world)
    assert "AI Engineer Intern" in page and "submitted" in page
    assert f'href="exports/job-{job.id}/v1/cover_letter.md"' in page
    assert "apply kit" in page and "<script>" in page  # sortable / filterable
    [rec] = application_records(world)
    assert rec["applied"] and rec["prepared"]


def test_run_command(world: AppContext) -> None:
    add_manual(world, company="Northwind (synthetic)", title="AI Engineer Intern - Summer 2027",
               text="Requirements:\n- Python", location="Toronto, ON")  # fmt: skip
    res = CliRunner().invoke(app, ["run", "--top", "1", "--skip-discovery", "--deterministic"])
    assert res.exit_code == 0, res.output
    assert "5/5 Dashboard" in res.output and "letter 100/100" in res.output
    assert (world.data_dir / "dashboard.html").exists()


def test_key_file_and_set_key(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    from careeros.llm.real import anthropic_adapter as aa

    key_file = tmp_path / "key"
    monkeypatch.setattr(aa, "KEY_FILE", key_file)
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    assert aa.load_api_key() is None
    res = CliRunner().invoke(app, ["real", "set-key"], input="not-a-key\n")
    assert res.exit_code == 2 and not key_file.exists()
    res = CliRunner().invoke(app, ["real", "set-key"], input="sk-ant-test-123\n")
    assert res.exit_code == 0 and "sk-ant" not in res.output  # never echoed
    assert oct(key_file.stat().st_mode)[-3:] == "600"
    assert aa.load_api_key() == "sk-ant-test-123"
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-env")
    assert aa.load_api_key() == "sk-ant-env"


def test_detectors_are_optional() -> None:
    from careeros.quality import detectors

    res = CliRunner().invoke(app, ["apply", "detect", "nothing.txt"])
    if not detectors.available():
        assert res.exit_code == 1 and "not installed" in res.output
