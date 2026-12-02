"""M7: TF-IDF/rule matching, shortlist, research cache (repeated research costs $0)."""

from __future__ import annotations

from datetime import timedelta

import pytest
from typer.testing import CliRunner

from careeros.cli.main import app
from careeros.context import AppContext
from careeros.core.clock import utc_now
from careeros.discovery.service import add_manual, assess_all
from careeros.domain.models import EligibilityVerdict, WorkAuthorization, WorkAuthStatus
from careeros.matching.scorer import TfIdf, match_all
from careeros.matching.shortlist import format_shortlist, shortlist
from careeros.profile.importer import import_profile
from careeros.research.service import cached_research, research_company
from tests.conftest import REPO_ROOT

PROFILE = REPO_ROOT / "examples" / "profile" / "profile.example.yaml"


@pytest.fixture
def jobs(ctx: AppContext) -> dict[str, int]:
    import_profile(ctx, PROFILE)
    p = ctx.personal.get_profile()
    assert p is not None and p.id is not None
    ctx.personal.set_work_authorization(
        WorkAuthorization(
            profile_id=p.id, country="CA", status=WorkAuthStatus.CITIZEN, confirmed_by_user=True
        )
    )
    specs = {
        "ml": ("Northwind ML", "Machine Learning Intern - Summer 2027", "Toronto, ON",
               "Requirements:\n- Python and PyTorch\n- Train anomaly detection models on "
               "sensor data"),
        "fw": ("Contoso Devices", "Embedded Firmware Intern - Summer 2027", "Ottawa, Ontario",
               "Requirements:\n- C and FreeRTOS\n- Motor controller firmware"),
        "web": ("Fabrikam Web", "Frontend Intern - Summer 2027", "Vancouver, BC",
                "Requirements:\n- React, TypeScript and GraphQL"),
        "far": ("Tailspin Toys", "ML Intern - Summer 2027", "Berlin, Germany",
                "Requirements:\n- Python and PyTorch"),
    }  # fmt: skip
    ids = {}
    for k, (company, title, loc, text) in specs.items():
        job, _ = add_manual(ctx, company=company, title=title, text=text, location=loc)
        assert job.id is not None
        ids[k] = job.id
    assess_all(ctx)
    return ids


def test_ranking_is_explainable_and_respects_eligibility(
    ctx: AppContext, jobs: dict[str, int]
) -> None:
    ranked = match_all(ctx)
    order = [m.job_id for m in ranked]
    assert order.index(jobs["ml"]) < order.index(jobs["web"])
    assert order.index(jobs["fw"]) < order.index(jobs["web"])
    by_id = {m.job_id: m for m in ranked}
    ml = by_id[jobs["ml"]]
    assert ml.components["required_coverage"] == 1.0
    assert "required skills 2/2" in ml.rationale and ml.top_fact_ids
    web = by_id[jobs["web"]]
    assert set(web.components["missing_required"]) == {"React", "TypeScript", "GraphQL"}
    assert by_id[jobs["far"]].score == 0.0  # ineligible (outside target countries)
    rows = shortlist(ctx)
    assert jobs["far"] not in [r.job_id for r in rows]
    assert rows[0].job_id == jobs["ml"] and rows[0].verdict == EligibilityVerdict.ELIGIBLE.value
    assert jobs["far"] in [r.job_id for r in shortlist(ctx, include_ineligible=True)]
    assert "Machine Learning Intern" in format_shortlist(rows)


def test_rescoring_updates_in_place(ctx: AppContext, jobs: dict[str, int]) -> None:
    match_all(ctx)
    match_all(ctx)
    n = ctx.db.query_one("SELECT COUNT(*) AS n FROM match_scores")
    assert n is not None and n["n"] == 4


def test_tfidf_basics() -> None:
    t = TfIdf(["python pytorch models", "react typescript", "python data"])
    a, b = t.vector("python pytorch"), t.vector("react")
    assert TfIdf.cosine(a, a) == pytest.approx(1.0)
    assert TfIdf.cosine(a, b) == 0.0


def test_repeated_research_costs_nothing(ctx: AppContext, jobs: dict[str, int]) -> None:
    job = ctx.jobs.get(jobs["ml"])
    first = research_company(ctx, job.company_id, job_id=job.id)
    assert first.status == "done" and not first.cached and first.verified_facts
    calls = ctx.db.query("SELECT id FROM model_calls")
    second = research_company(ctx, job.company_id, job_id=job.id)
    assert second.cached and second.summary == first.summary
    assert len(ctx.db.query("SELECT id FROM model_calls")) == len(calls)  # $0: no new calls
    objectives = ctx.orchestration.list_objectives()
    assert len(objectives) == 1


def test_research_expires(ctx: AppContext, jobs: dict[str, int]) -> None:
    job = ctx.jobs.get(jobs["fw"])
    research_company(ctx, job.company_id, job_id=job.id)
    past = (utc_now() - timedelta(days=1)).isoformat(timespec="seconds")
    with ctx.db.transaction() as c:
        c.execute("UPDATE company_research SET expires_at=?", (past,))
    assert cached_research(ctx, job.company_id) is None


def test_research_needs_a_held_source(ctx: AppContext, jobs: dict[str, int]) -> None:
    from careeros.core.errors import CareerOSError

    job = ctx.jobs.get(jobs["web"])
    with pytest.raises(CareerOSError, match="does not browse the web"):
        research_company(ctx, job.company_id)


def test_cli(ctx: AppContext, jobs: dict[str, int]) -> None:
    r = CliRunner()
    assert "Scored 4" in r.invoke(app, ["jobs", "match"]).output
    out = r.invoke(app, ["shortlist", "--top", "2"]).output
    assert out.count("\n 1.") + out.startswith(" 1.") >= 1 and " 3." not in out
    out = r.invoke(app, ["jobs", "research", str(jobs["ml"])]).output
    assert "verified:" in out
    assert r.invoke(app, ["jobs", "research", str(jobs["ml"])]).output.startswith("CACHED")
