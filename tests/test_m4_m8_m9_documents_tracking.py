"""M8 documents and truthfulness, M4 bridge and evaluation, M9 tracking and end-to-end."""

from __future__ import annotations

from pathlib import Path

import pytest
from typer.testing import CliRunner

from careeros import bridge, evaluation, tracking
from careeros.cli.main import app as cli
from careeros.context import AppContext
from careeros.core.config import AppConfig
from careeros.documents import builder
from careeros.documents.package import prepare
from careeros.documents.truth import Corpus, check
from careeros.domain.models import ApplicationStatus
from careeros.jobs import analysis
from careeros.jobs.normalize import ingest
from careeros.jobs.sources import parse_manual
from careeros.pipeline import run
from careeros.research import research
from careeros.storage.location import find_git_root
from tests.conftest import CONFIG_DIR
from tests.product_helpers import (
    POSTINGS,
    PROFILE,
    full_run,
    load_profile,
    model_calls,
    postings_data,
)


def _inputs(ctx: AppContext, job_id: int = 1) -> builder.AppInputs:
    job = ctx.jobs.get(job_id)
    return builder.gather(ctx, job, analysis.analyze(ctx, job), research(ctx, job.company_id))


@pytest.fixture
def loaded(ctx: AppContext) -> AppContext:
    load_profile(ctx)
    ingest(ctx, parse_manual(postings_data()))
    return ctx


# ====================================================================== truthfulness
def _corpus() -> Corpus:
    return Corpus(
        {
            1: "Built a Python service that logged sensor data from 12 test robots Fictional "
            "Robotics Co",
            2: "Trained a PyTorch autoencoder with 0.87 F1",
        },
        ["Jordan Sample", "Python PyTorch"],
        ["Examplar AI Machine Learning Intern. Requirements: Kubernetes, Go."],
        ["Machine Learning Intern", "Examplar AI"],
    )


@pytest.mark.parametrize(
    "sentence",
    [
        "I built a Python service that logged sensor data from 40 test robots.",  # number
        "I led a team of 8 engineers.",  # number + unmatched accomplishment
        "I have three years of experience.",  # spelled quantity
        "At Google, I built a Python service that logged sensor data.",  # employer
        "My background includes Kubernetes.",  # posting skill claimed as mine
        "I deployed models on AWS.",  # skill nobody mentioned
        "I designed the company's flagship product.",  # accomplishment with no fact
    ],
)
def test_fabrications_are_flagged(sentence: str) -> None:
    rep = check(sentence, _corpus())
    assert not rep.ok, sentence


@pytest.mark.parametrize(
    "sentence",
    [
        "At Fictional Robotics Co, I built a Python service that logged sensor data from 12 "
        "test robots.",
        "I trained a PyTorch autoencoder with 0.87 F1.",
        "I am applying for the Machine Learning Intern position at Examplar AI.",
        "The role asks for Kubernetes and Go.",  # naming the posting's needs is fine
        "Thank you for considering my application.",
    ],
)
def test_supported_statements_pass(sentence: str) -> None:
    rep = check(sentence, _corpus())
    assert rep.ok, rep.issues


def test_placeholders_are_reported_not_judged() -> None:
    rep = check("Hi [[NAME]], [[PERSONALIZE: I led 9 teams at Google]]", _corpus())
    assert rep.ok and len(rep.placeholders) == 2


# ====================================================================== M8 golden package
def test_golden_package_has_zero_unsupported_statements(loaded: AppContext) -> None:
    r = prepare(loaded, 1)
    assert r.unsupported == 0, {k: c["truth"]["unsupported"] for k, c in r.checks.items()}
    assert r.status == "ready_for_review"
    for name in (
        "resume.md",
        "cover_letter.md",
        "answers.md",
        "checklist.md",
        "sources.md",
        "outreach/recruiter.md",
        "outreach/hiring_manager.md",
        "outreach/alumni.md",
    ):
        assert (r.directory / name).is_file(), name
    assert find_git_root(r.directory) is None  # personal files never land in a repository
    assert "style" in r.checks["cover_letter"]  # style distance reported
    assert model_calls(loaded) == 0  # $0: no model call at all


def test_resume_bullets_are_verbatim_profile_facts(loaded: AppContext) -> None:
    inp = _inputs(loaded)
    text, ids = builder.resume(inp)
    facts = {f.id: f.description.rstrip(".") for f in loaded.personal.list_facts()}
    bullets = [ln[2:] for ln in text.splitlines() if ln.startswith("- ")]
    assert bullets and all(b in facts.values() for b in bullets)
    assert set(ids) <= set(facts)


def test_cover_letter_never_invents_motivation(loaded: AppContext) -> None:
    letter, _ = builder.cover_letter(_inputs(loaded))
    assert "[[PERSONALIZE" in letter
    assert "passion" not in letter.lower()


def test_work_authorization_answers_only_from_confirmed_status(loaded: AppContext) -> None:
    ca, _ = builder.answers(_inputs(loaded, 1))  # CA job, CA citizen confirmed
    assert "work in CA?**\n\nYes." in ca
    us, _ = builder.answers(_inputs(loaded, 2))  # US job, US unknown
    assert "[[CONFIRM: your work authorization for US]]" in us
    assert "[[CONFIRM: whether you need sponsorship in US]]" in us


def test_prepare_never_submits_and_outreach_stays_draft(loaded: AppContext) -> None:
    r = prepare(loaded, 1)
    app = loaded.personal.get_application(r.application_id)
    assert app.status is ApplicationStatus.READY_FOR_REVIEW and app.submitted_at is None
    rows = loaded.db.query("SELECT status, sent_at FROM outreach")
    assert rows and all(o["status"] == "draft" and o["sent_at"] is None for o in rows)


def test_reprepare_versions_documents_and_refuses_after_submission(loaded: AppContext) -> None:
    r1 = prepare(loaded, 1)
    first = loaded.personal.get_application(r1.application_id).cover_letter_document_id
    prepare(loaded, 1)
    app = loaded.personal.get_application(r1.application_id)
    assert app.cover_letter_document_id != first
    doc = loaded.personal.get_document(app.cover_letter_document_id)  # type: ignore[arg-type]
    assert doc.version == 2 and doc.parent_document_id == first
    assert loaded.db.query_one("SELECT COUNT(*) AS n FROM outreach")["n"] == 3  # replaced
    tracking.set_status(loaded, r1.application_id, ApplicationStatus.SUBMITTED)
    with pytest.raises(ValueError, match="before you submit"):
        prepare(loaded, 1)


def test_unsupported_profile_bullet_wording_still_cannot_leak_posting_skills(
    loaded: AppContext,
) -> None:
    """Drafts name required skills only if the profile has them."""
    inp = _inputs(loaded, 2)  # asks for RTOS, which the profile lacks
    letter, _ = builder.cover_letter(inp)
    assert "RTOS" not in letter


# ====================================================================== M4 bridge
def test_bridge_rejects_fabrication_and_keeps_the_draft(loaded: AppContext) -> None:
    r = prepare(loaded, 1)
    before = (r.directory / "cover_letter.md").read_text()
    ex, path = bridge.export(loaded, r.application_id, "cover_letter")
    prompt = path.read_text()
    assert "Use ONLY the candidate facts" in prompt and "F1" in prompt.replace(" ", "")
    fabricated = before.replace("Sincerely", "I led 12 engineers at Google. Sincerely")
    reply = f"{bridge.BEGIN}\n{fabricated}\n{bridge.END}"
    res = bridge.import_reply(loaded, ex, reply)
    assert not res.accepted and any("Google" in i for i in res.issues)
    assert (r.directory / "cover_letter.md").read_text() == before
    with pytest.raises(bridge.BridgeError, match="already"):
        bridge.import_reply(loaded, ex, reply)
    assert model_calls(loaded) == 0


def test_bridge_rejects_a_reply_that_fills_the_users_markers(loaded: AppContext) -> None:
    r = prepare(loaded, 1)
    text = (r.directory / "cover_letter.md").read_text()
    ex, _ = bridge.export(loaded, r.application_id, "cover_letter")
    filled = text.split("[[")[0] + "I love this company.\n\nSincerely,\nJordan Sample\n"
    res = bridge.import_reply(loaded, ex, filled)
    assert not res.accepted and any("markers" in i for i in res.issues)


def test_bridge_accepts_a_faithful_revision(loaded: AppContext) -> None:
    r = prepare(loaded, 1)
    text = (r.directory / "cover_letter.md").read_text()
    ex, _ = bridge.export(loaded, r.application_id, "cover_letter")
    revised = text.replace(
        "I would welcome the chance to discuss the role.", "I would be glad to talk about the role."
    )
    res = bridge.import_reply(loaded, ex, f"{bridge.BEGIN}\n{revised}\n{bridge.END}")
    assert res.accepted, res.issues
    assert "glad to talk" in (r.directory / "cover_letter.md").read_text()
    app = loaded.personal.get_application(r.application_id)
    doc = loaded.personal.get_document(app.cover_letter_document_id)  # type: ignore[arg-type]
    assert doc.version == 2


def test_bridge_outreach_revision(loaded: AppContext) -> None:
    r = prepare(loaded, 1)
    o = loaded.db.query_one("SELECT * FROM outreach WHERE kind='recruiter'")
    ex, _ = bridge.export(loaded, r.application_id, "outreach", outreach_id=int(o["id"]))
    res = bridge.import_reply(loaded, ex, o["body"].replace("short call", "brief call"))
    assert res.accepted, res.issues
    assert (
        "brief call"
        in loaded.db.query_one("SELECT body FROM outreach WHERE id=?", (o["id"],))["body"]
    )


# ====================================================================== M9 tracking
def test_status_tracking_and_follow_ups(loaded: AppContext) -> None:
    r = prepare(loaded, 1)
    aid = r.application_id
    with pytest.raises(tracking.TrackingError, match="backwards"):
        tracking.set_status(loaded, aid, ApplicationStatus.SHORTLISTED)
    tracking.set_status(loaded, aid, ApplicationStatus.SUBMITTED)
    o = int(loaded.db.query_one("SELECT id FROM outreach WHERE kind='recruiter'")["id"])
    due = tracking.mark_sent(loaded, o)
    assert due > loaded.db.query_one("SELECT sent_at FROM outreach WHERE id=?", (o,))["sent_at"]
    assert tracking.due_follow_ups(loaded) == []
    with loaded.db.transaction() as c:
        c.execute("UPDATE outreach SET follow_up_due='2000-01-01' WHERE id=?", (o,))
    [d] = tracking.due_follow_ups(loaded)
    fid = tracking.draft_follow_up(loaded, int(d["id"]))
    assert tracking.due_follow_ups(loaded) == []  # drafted once
    f = loaded.db.query_one("SELECT * FROM outreach WHERE id=?", (fid,))
    assert f["status"] == "draft" and f["parent_id"] == o
    tracking.mark_outcome(loaded, o, "replied")
    tracking.set_status(loaded, aid, ApplicationStatus.INTERVIEW)
    rep = tracking.report(loaded)
    assert rep.submitted == 1 and rep.responses == 1 and rep.reply_rate == 1.0
    assert tracking.write_dashboard(loaded, rep).is_file()


def test_submitted_requires_a_prepared_application(loaded: AppContext) -> None:
    from careeros.domain.models import Application

    app = loaded.personal.create_application(Application(job_id=2))
    assert app.id is not None
    with pytest.raises(tracking.TrackingError):
        tracking.set_status(loaded, app.id, ApplicationStatus.SUBMITTED)


# ====================================================================== M9 end-to-end
def test_end_to_end_discovery_to_tracked_application(ctx: AppContext) -> None:
    res = full_run(ctx)
    assert res.scored == 2 and len(res.packages) == 2
    assert all(p.unsupported == 0 for p in res.packages)
    apps = ctx.personal.list_applications()
    assert {a.status for a in apps} == {ApplicationStatus.READY_FOR_REVIEW}
    tracking.set_status(ctx, apps[0].id, ApplicationStatus.SUBMITTED)  # type: ignore[arg-type]
    # Re-running neither duplicates applications nor rebuilds packages already handed to
    # the user (that would overwrite the markers they filled in).
    again = run(ctx)
    assert len(ctx.personal.list_applications()) == 2 and again.packages == []
    assert model_calls(ctx) == 0


# ====================================================================== M4 evaluation
def test_evaluation_over_100_simulated_objectives(cfg: AppConfig) -> None:
    r = evaluation.run(cfg, 100)
    assert sum(r.statuses.values()) == 100 and r.statuses.get("done", 0) >= 90
    assert r.groups and r.buckets and r.brier is not None and 0 <= r.ece <= 1  # type: ignore[operator]
    assert sum(b["n"] for b in r.buckets) == sum(g["results"] for g in r.groups)
    text = evaluation.format_report(r)
    assert "UNCALIBRATED" in text


# ====================================================================== CLI
def test_cli_workflow(cfg: AppConfig, tmp_path: Path) -> None:
    runner = CliRunner()
    opts = ["--config-dir", str(CONFIG_DIR)]
    out = runner.invoke(cli, ["profile", "validate", str(PROFILE)])
    assert out.exit_code == 0 and "Profile OK" in out.output
    assert runner.invoke(cli, ["profile", "import", str(PROFILE), *opts]).exit_code == 0
    out = runner.invoke(cli, ["pipeline", "--postings", str(POSTINGS), *opts])
    assert out.exit_code == 0, out.output
    assert "ready_for_review, 0 unsupported" in out.output
    out = runner.invoke(cli, ["shortlist", *opts])
    assert "Examplar AI" in out.output
    assert runner.invoke(cli, ["apps", "status", "1", "submitted", *opts]).exit_code == 0
    assert runner.invoke(cli, ["outreach", "sent", "1", *opts]).exit_code == 0
    out = runner.invoke(cli, ["apps", "report", *opts])
    assert "Submitted: 1" in out.output
    out = runner.invoke(cli, ["profile", "template", str(CONFIG_DIR / "x.yaml")])
    assert out.exit_code == 2  # refuses to write a personal template inside the repo
    t = tmp_path / "me.yaml"
    assert runner.invoke(cli, ["profile", "template", str(t)]).exit_code == 0
    assert "work_authorization: []" in t.read_text()
