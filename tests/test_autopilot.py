"""ADR 0010: the whole process in one run, with a fake browser and a fake mailbox."""

from __future__ import annotations

from pathlib import Path

from typer.testing import CliRunner

from careeros import autopilot, tracking
from careeros.apply import answers, runner
from careeros.apply.fields import FormField
from careeros.cli.main import app as cli
from careeros.context import AppContext
from careeros.domain.models import ApplicationStatus
from careeros.jobs.sources import parse_ashby, parse_greenhouse
from tests.automation_helpers import (
    STANDARD_FORM,
    FakeDriver,
    FakeMailer,
    automation,
    board_postings,
    profile_with_application,
)
from tests.conftest import CONFIG_DIR


def _setup(ctx: AppContext, tmp: Path) -> None:
    from careeros.jobs.normalize import ingest
    from careeros.jobs.sources import parse_manual
    from careeros.profile.importer import import_profile

    import_profile(ctx, profile_with_application(tmp))
    ingest(ctx, parse_manual(board_postings()))


def test_end_to_end_submits_emails_and_reports(ctx: AppContext, tmp_path: Path) -> None:
    _setup(ctx, tmp_path)
    automation(ctx)
    tracking.add_contact(
        ctx,
        "Avery Recruiter",
        company="Examplar AI",
        role="Recruiter",
        email="avery@example.com",
        source="company careers page",
    )
    drivers: list[FakeDriver] = []

    def factory() -> FakeDriver:
        drivers.append(FakeDriver())
        return drivers[-1]

    mailer = FakeMailer()
    rep = autopilot.run(ctx, driver_factory=factory, mailer_factory=lambda: mailer)
    results = {o.application_id: o.result for o in rep.applied}
    # The eligible Canadian internship is submitted; the US one (authorization unknown)
    # is filled but not submitted, and listed as needing the user.
    assert sorted(results.values()) == ["needs_you", "submitted"], rep.applied
    sub = next(a for a, r in results.items() if r == "submitted")
    assert ctx.personal.get_application(sub).status is ApplicationStatus.SUBMITTED
    assert rep.mail is not None and len(mailer.sent) == 1
    assert any("needs_user_confirmation" in x for x in rep.needs_you)
    assert rep.report_path is not None and rep.report_path.is_file()
    text = autopilot.format_report(rep)
    assert "submitted" in text and "Needs you" in text
    # A second run does nothing new: already submitted, company already contacted.
    rep2 = autopilot.run(ctx, driver_factory=factory, mailer_factory=lambda: mailer)
    assert all(o.application_id != sub for o in rep2.applied)
    assert len(mailer.sent) == 1


def test_dry_run_changes_nothing_outside(ctx: AppContext, tmp_path: Path) -> None:
    _setup(ctx, tmp_path)
    automation(ctx)
    d = FakeDriver()
    mailer = FakeMailer()
    rep = autopilot.run(ctx, driver_factory=lambda: d, mailer_factory=lambda: mailer, dry_run=True)
    assert not d.submitted and not d.filled and mailer.sent == []
    assert all(o.mode == "check" for o in rep.applied)
    statuses = {r["status"] for r in ctx.db.query("SELECT status FROM applications")}
    assert "submitted" not in statuses


def test_paused_does_nothing(ctx: AppContext, tmp_path: Path) -> None:
    _setup(ctx, tmp_path)
    runner.set_paused(ctx, True)
    d = FakeDriver()
    rep = autopilot.run(ctx, driver_factory=lambda: d, mailer_factory=None)
    assert rep.paused and not d.opened
    assert "paused" in autopilot.format_report(rep)


def test_waiting_question_is_not_reopened_every_run(ctx: AppContext, tmp_path: Path) -> None:
    _setup(ctx, tmp_path)
    automation(ctx)
    q = FormField("q", "Are you fluent in French?*", "radio", True, ["Yes", "No"])
    opened: list[str] = []

    def factory() -> FakeDriver:
        d = FakeDriver(form=[*STANDARD_FORM, q])
        d.opened = opened
        return d

    autopilot.run(ctx, driver_factory=factory, mailer_factory=None)
    first = len(opened)
    rep = autopilot.run(ctx, driver_factory=factory, mailer_factory=None)
    assert len(opened) == first  # nothing reopened while the question is unanswered
    assert any("answer 1 question" in x for x in rep.needs_you)
    answers.set_answer(ctx, "Are you fluent in French?", "No")
    rep = autopilot.run(ctx, driver_factory=factory, mailer_factory=None)
    assert any(o.result == "submitted" for o in rep.applied)


def test_cli_answers_and_autopilot_status(cfg: object, tmp_path: Path) -> None:
    r = CliRunner()
    args = ["--config-dir", str(CONFIG_DIR)]
    assert r.invoke(cli, ["autopilot", "status", *args]).exit_code == 0
    assert "paused: False" in r.invoke(cli, ["autopilot", "status", *args]).output
    assert r.invoke(cli, ["autopilot", "pause", *args]).exit_code == 0
    assert "paused: True" in r.invoke(cli, ["autopilot", "status", *args]).output
    r.invoke(cli, ["autopilot", "resume", *args])
    out = r.invoke(cli, ["answers", "set", "Are you fluent in French?", "No", *args])
    assert out.exit_code == 0, out.output
    assert "-> No" in r.invoke(cli, ["answers", "list", *args]).output
    assert "No open questions" in r.invoke(cli, ["answers", "pending", *args]).output


def test_board_parsers_keep_deadline_and_all_locations() -> None:
    gh = parse_greenhouse(
        {
            "jobs": [
                {
                    "id": 1,
                    "title": "Intern",
                    "content": "&lt;p&gt;Build things&lt;/p&gt;",
                    "location": {"name": "Toronto"},
                    "application_deadline": "2027-01-31T23:59:00Z",
                }
            ]
        },
        "Example",
    )
    assert gh[0].extra["deadline"] == "2027-01-31" and "Build things" in gh[0].description
    ab = parse_ashby(
        {
            "jobs": [
                {
                    "id": "a",
                    "title": "Intern",
                    "location": "New York, NY",
                    "secondaryLocations": [{"location": "Remote (Canada)"}],
                    "descriptionPlain": "x",
                }
            ]
        },
        "Example",
    )
    assert ab[0].location == "New York, NY; Remote (Canada)"
