"""M8: truthfulness rules, golden deterministic packages (0 unsupported claims), model
path that catches a fabricated claim and retries with feedback, rendering and storage."""

from __future__ import annotations

from typing import ClassVar

import pytest
from typer.testing import CliRunner

from careeros.cli.main import app
from careeros.context import AppContext
from careeros.core.config import ModelProfile
from careeros.discovery.service import discover
from careeros.discovery.sources import DirectoryFetcher
from careeros.documents.service import prepare_deterministic, prepare_with_models
from careeros.documents.truthfulness import (
    GroundingFact,
    check_bullets,
    check_claim,
    check_letter,
)
from careeros.domain.models import ApplicationStatus, DocumentKind
from careeros.llm.adapters.mock import MockAdapter, Outcome
from careeros.llm.contracts import ModelRequest, ModelResponse
from careeros.profile.importer import import_profile
from tests.conftest import REPO_ROOT
from tests.test_discovery_m6 import ALL, BOARDS

FACTS = {
    1: GroundingFact(1, "Built an anomaly detector reaching F1 0.87", ("Python", "PyTorch")),
    2: GroundingFact(2, "Wrote C firmware for a motor controller", ("C", "FreeRTOS")),
}


# ====================================================================== rules
def test_truthfulness_rules() -> None:
    assert check_claim("Built an anomaly detector with PyTorch", [1], FACTS) == []
    assert [v.rule for v in check_claim("Did things", [], FACTS)] == ["T1"]
    assert [v.rule for v in check_claim("Did things", [9], FACTS)] == ["T2"]
    assert [v.rule for v in check_claim("Reached F1 0.95", [1], FACTS)] == ["T3"]
    assert [v.rule for v in check_claim("Deployed on Kubernetes", [1], FACTS)] == ["T4"]
    # An evidenced skill may be named even if this fact does not mention it.
    assert check_claim("Used Docker", [1], FACTS, skills=["Docker"]) == []
    assert [v.rule for v in check_bullets(["plain string"], FACTS)] == ["T1"]


def test_letter_rules() -> None:
    letter = (
        "I am applying for the ML Intern (Summer 2027) role at Acme. "
        "I built an anomaly detector reaching F1 0.87. "
        "Acme serves 40 countries. "
        "I led a team of 12 engineers."
    )
    v = check_letter(letter, [1], FACTS, context="Acme serves 40 countries.",
                     title="ML Intern (Summer 2027) Acme")  # fmt: skip
    assert [(x.rule, x.problem) for x in v] == [("T3", "number 12 is not in the cited facts")]
    v = check_letter("Acme has 900 staff.", [], FACTS)
    assert [x.rule for x in v] == ["T5"]


# ====================================================================== packages
@pytest.fixture
def world(ctx: AppContext) -> AppContext:
    import_profile(ctx, REPO_ROOT / "examples" / "profile" / "profile.example.yaml")
    discover(ctx, DirectoryFetcher(BOARDS), ALL)
    return ctx


def test_golden_deterministic_packages_have_no_unsupported_claims(world: AppContext) -> None:
    for job in world.jobs.list_jobs():
        assert job.id is not None
        pkg = prepare_deterministic(world, job.id)
        assert pkg.unsupported_claims == 0
        assert pkg.method == "deterministic"
        assert "# Alex Example" in pkg.resume_md and "## Projects" in pkg.resume_md
        assert job.title in pkg.letter_md and "Sincerely" in pkg.letter_md
        assert pkg.style_distance is not None
        assert (pkg.export_dir / "resume.md").read_text() == pkg.resume_md


def test_package_is_stored_versioned_and_ready_for_review(world: AppContext) -> None:
    job = world.jobs.list_jobs()[0]
    assert job.id is not None
    first = prepare_deterministic(world, job.id)
    second = prepare_deterministic(world, job.id)
    app_ = world.personal.get_application(second.application_id)
    assert app_.status is ApplicationStatus.READY_FOR_REVIEW
    assert app_.resume_document_id == second.document_ids["resume_tailored"]
    letters = [
        d for d in world.personal.list_documents(DocumentKind.COVER_LETTER) if d.job_id == job.id
    ]
    assert [d.version for d in letters] == [1, 2]
    assert letters[1].parent_document_id == first.document_ids["cover_letter"]
    events = [e.event_type for e in world.personal.list_application_events(app_.id or 0)]
    assert events.count("documents_prepared:deterministic") == 2
    assert app_.submitted_at is None  # never submitted


class FabricatingAdapter(MockAdapter):
    """The first draft of each document step invents a result; later drafts are good."""

    mode_label: ClassVar[str] = "mock"

    def __init__(self) -> None:
        self.fabricated: list[str] = []

    def call(self, profile: ModelProfile, request: ModelRequest) -> ModelResponse:
        step = str(request.simulation.get("step"))
        grounded = request.output_schema.kind.startswith("grounded")
        if grounded and step not in self.fabricated:
            self.fabricated.append(step)
            return self.simulate(profile, request, Outcome("success", quality=0.6))
        if grounded:
            return self.simulate(profile, request, Outcome("success", quality=0.9))
        return super().call(profile, request)


def test_model_path_rejects_fabrication_and_retries_with_feedback(world: AppContext) -> None:
    job = world.jobs.list_jobs()[-1]
    assert job.id is not None
    adapter = FabricatingAdapter()
    pkg = prepare_with_models(world, job.id, adapter=adapter)
    assert sorted(adapter.fabricated) == ["draft_cover_letter", "tailor_resume"]
    assert pkg.method == "model" and pkg.unsupported_claims == 0
    assert "340%" not in pkg.resume_md and "Kubernetes" not in pkg.resume_md
    assert "12 engineers" not in pkg.letter_md
    rows = world.db.query(
        "SELECT t.step, d.decision, d.inputs FROM manager_decisions d"
        " JOIN tasks t ON t.id = d.task_id WHERE t.objective_id=? ORDER BY d.id",
        (pkg.objective_id,),
    )
    feedback = [r for r in rows if r["decision"] == "retry_with_feedback"]
    assert {r["step"] for r in feedback} == {"tailor_resume", "draft_cover_letter"}
    assert all("unsupported claims" in r["inputs"] for r in feedback)


def test_apply_cli(world: AppContext) -> None:
    r = CliRunner()
    res = r.invoke(app, ["apply", "prepare", "1", "--deterministic"])
    assert res.exit_code == 0, res.output
    assert "ready for YOUR review" in res.output and "unsupported claims: 0" in res.output
    res = r.invoke(app, ["apply", "prepare", "1"])
    assert res.exit_code == 0, res.output
