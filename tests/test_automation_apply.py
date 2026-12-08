"""ADR 0010: applying in the browser - every gate, with a fake browser (no network)."""

from __future__ import annotations

from pathlib import Path

import pytest

from careeros.apply import answers, runner
from careeros.apply.fields import FormField
from careeros.context import AppContext
from careeros.domain.models import ApplicationStatus
from tests.automation_helpers import STANDARD_FORM, FakeDriver, automation, setup


def _run(ctx: AppContext, app_id: int, mode: str, d: FakeDriver) -> runner.ApplyOutcome:
    return runner.run(ctx, app_id, mode, lambda: d)  # type: ignore[arg-type]


@pytest.fixture
def ready(ctx: AppContext, tmp_path: Path) -> int:
    """The eligible synthetic application (Canada, citizen), ready for review."""
    ids = setup(ctx, tmp_path)
    app = ctx.personal.get_application(ids[0])
    assert app.status is ApplicationStatus.READY_FOR_REVIEW
    automation(ctx)
    return ids[0]


def test_submits_when_every_gate_passes(ctx: AppContext, ready: int) -> None:
    d = FakeDriver()
    out = _run(ctx, ready, "submit", d)
    assert out.result == "submitted", out.reasons
    assert d.submitted and d.closed
    assert d.opened == ["https://jobs.lever.co/example0/00000000/apply"]
    assert d.filled["Full name*"] == "Jordan Sample"
    assert d.filled["Are you legally authorized to work in Canada?*"] == "Yes"
    assert d.filled["Gender"] == "Decline to self-identify"
    assert "Send me marketing emails about future opportunities" not in d.filled
    assert Path(str(d.filled["Resume/CV*"])).name == "resume.pdf"
    # The motivation filled the letter's [[PERSONALIZE]], so the letter is uploaded too.
    assert Path(str(d.filled["Cover letter"])).name == "cover_letter.pdf"
    app = ctx.personal.get_application(ready)
    assert app.status is ApplicationStatus.SUBMITTED and app.submitted_at
    hist = runner.history(ctx, ready)
    assert hist[0]["result"] == "submitted" and hist[0]["mode"] == "submit"


def test_check_mode_fills_and_submits_nothing(ctx: AppContext, ready: int) -> None:
    d = FakeDriver()
    out = _run(ctx, ready, "check", d)
    assert out.result == "filled" and not d.filled and not d.submitted
    assert ctx.personal.get_application(ready).status is ApplicationStatus.READY_FOR_REVIEW


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({"auto_submit": False}, "auto_submit is off"),
        ({"max_submissions_per_day": 0}, "daily cap"),
    ],
)
def test_config_gates_prevent_submission(
    ctx: AppContext, ready: int, change: dict[str, object], reason: str
) -> None:
    automation(ctx, **change)
    d = FakeDriver()
    out = _run(ctx, ready, "submit", d)
    assert out.result == "needs_you" and not d.submitted
    assert any(reason in r for r in out.reasons), out.reasons
    assert d.filled  # the form is still filled for the user


def test_visible_browser_hands_over_to_the_user(ctx: AppContext, ready: int) -> None:
    automation(ctx, auto_submit=False, headless=False)
    d = FakeDriver(user_finishes="Thank you for applying")
    out = _run(ctx, ready, "submit", d)
    assert not d.submitted  # CareerOS did not click submit; the user did
    assert out.result == "submitted"
    note = ctx.personal.list_application_events(ready)[-1].details["note"]
    assert "you, in the browser" in str(note)


def test_pause_stops_submission(ctx: AppContext, ready: int) -> None:
    runner.set_paused(ctx, True)
    out = _run(ctx, ready, "submit", d := FakeDriver())
    assert not d.submitted and any("paused" in r for r in out.reasons)
    runner.set_paused(ctx, False)
    assert _run(ctx, ready, "submit", FakeDriver()).result == "submitted"


def test_unknown_eligibility_never_submits(ctx: AppContext, tmp_path: Path) -> None:
    ids = setup(ctx, tmp_path)
    automation(ctx)
    us_job = ids[1]  # US posting; no US work authorization stated
    out = _run(ctx, us_job, "submit", d := FakeDriver())
    assert not d.submitted
    assert any("needs_user_confirmation" in r for r in out.reasons)


def test_posting_that_forbids_automation_is_not_auto_submitted(ctx: AppContext, ready: int) -> None:
    app = ctx.personal.get_application(ready)
    with ctx.db.transaction() as c:
        c.execute(
            "UPDATE jobs SET description_raw = description_raw || ? WHERE id=?",
            ("\nApplications submitted using automated tools will be rejected.", app.job_id),
        )
    out = _run(ctx, ready, "submit", d := FakeDriver())
    assert not d.submitted and any("automated tools" in r for r in out.reasons)


def test_company_cap(ctx: AppContext, ready: int) -> None:
    automation(ctx, max_applications_per_company=1)
    assert _run(ctx, ready, "submit", FakeDriver()).result == "submitted"
    # A second posting at the same company within the window is not auto-submitted.
    from careeros.jobs.normalize import ingest
    from careeros.jobs.sources import RawPosting

    s = ingest(
        ctx,
        [
            RawPosting(
                company="Examplar AI",
                title="Data Intern (Summer 2027)",
                description="Python and SQL. Must be legally authorized to work in Canada.",
                url="https://jobs.lever.co/example0/99",
                location="Toronto, ON",
            )
        ],
        keep_filtered=True,
    )
    from careeros.documents.package import prepare

    r = prepare(ctx, s.job_ids[0])  # type: ignore[index]
    out = _run(ctx, r.application_id, "submit", d := FakeDriver())
    assert not d.submitted and any("this company" in x for x in out.reasons)


def test_unanswered_required_question_is_asked_once_then_reused(
    ctx: AppContext, ready: int
) -> None:
    q = FormField("f9", "Are you fluent in French?*", "radio", True, ["Yes", "No"])
    out = _run(ctx, ready, "submit", d := FakeDriver(form=[*STANDARD_FORM, q]))
    assert out.result == "needs_you" and not d.submitted
    assert out.pending_questions == ["Are you fluent in French?*"]
    pending = answers.pending(ctx)
    assert [p.question for p in pending] == ["Are you fluent in French?*"]
    answers.answer_by_id(ctx, pending[0].id, "No")
    out = _run(ctx, ready, "submit", d := FakeDriver(form=[*STANDARD_FORM, q]))
    assert out.result == "submitted" and d.filled["Are you fluent in French?*"] == "No"


def test_letter_with_marker_is_never_submitted(ctx: AppContext, tmp_path: Path) -> None:
    ids = setup(ctx, tmp_path, motivation=None)
    automation(ctx)
    form = [*STANDARD_FORM[:4], FormField("c", "Cover letter*", "file", True, name="cover")]
    out = _run(ctx, ids[0], "submit", d := FakeDriver(form=form))
    assert not d.submitted and "Cover letter*" not in d.filled
    assert out.pending_questions == ["Cover letter*"]


def test_challenge_in_headless_browser_stops(ctx: AppContext, ready: int) -> None:
    out = _run(ctx, ready, "submit", FakeDriver(challenge=True))
    assert out.result == "needs_you" and any("CAPTCHA" in r for r in out.reasons)
    assert ctx.personal.get_application(ready).status is ApplicationStatus.READY_FOR_REVIEW


def test_challenge_in_visible_browser_waits_for_the_user(ctx: AppContext, ready: int) -> None:
    automation(ctx, headless=False)
    d = FakeDriver(challenge=True, user_finishes="Thank you for applying")
    out = _run(ctx, ready, "submit", d)
    assert out.result == "submitted"
    assert any("waiting for you" in r for r in out.reasons)


def test_form_errors_and_missing_confirmation_do_not_count(ctx: AppContext, ready: int) -> None:
    out = _run(ctx, ready, "submit", FakeDriver(page_errors=["Phone is invalid"]))
    assert out.result == "failed" and "Phone is invalid" in out.reasons[-1]
    out = _run(ctx, ready, "submit", FakeDriver(confirm_after_submit=None))
    assert out.result == "unconfirmed"
    assert ctx.personal.get_application(ready).status is ApplicationStatus.READY_FOR_REVIEW


def test_failed_required_fill_becomes_a_question(ctx: AppContext, ready: int) -> None:
    out = _run(ctx, ready, "submit", d := FakeDriver(fail_fill={"f1"}))
    assert not d.submitted and "Email*" in out.pending_questions


def test_preflight_blocks(ctx: AppContext, ready: int) -> None:
    assert _run(ctx, ready, "submit", FakeDriver()).result == "submitted"
    out = _run(ctx, ready, "submit", d := FakeDriver())
    assert out.result == "blocked" and out.reasons == ["already submitted"] and not d.opened


def test_unsupported_board_is_blocked(ctx: AppContext, ready: int) -> None:
    app = ctx.personal.get_application(ready)
    with ctx.db.transaction() as c:
        c.execute("UPDATE jobs SET url='https://careers.example.com/x' WHERE id=?", (app.job_id,))
    out = _run(ctx, ready, "submit", d := FakeDriver())
    assert out.result == "blocked" and "not a supported" in out.reasons[0] and not d.opened


def test_apply_urls(ctx: AppContext) -> None:
    assert runner.apply_url(ctx, "https://jobs.lever.co/acme/123", None, None) == (
        "https://jobs.lever.co/acme/123/apply"
    )
    assert runner.apply_url(ctx, "https://jobs.ashbyhq.com/acme/abc?x=1", None, None) == (
        "https://jobs.ashbyhq.com/acme/abc/application"
    )
    url = "https://job-boards.greenhouse.io/acme/jobs/42"
    assert runner.apply_url(ctx, url, None, None) == url
    with pytest.raises(ValueError, match="not a supported"):
        runner.apply_url(ctx, "https://acme.example/jobs?gh_jid=42", None, None)
