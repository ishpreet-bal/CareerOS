"""ADR 0010: automatic outreach from the user's mailbox, with a fake mailbox."""

from __future__ import annotations

from datetime import timedelta
from pathlib import Path

import pytest

from careeros import tracking
from careeros.apply import runner
from careeros.context import AppContext
from careeros.core.clock import utc_now
from careeros.mail import auto
from careeros.mail.mailer import Incoming, MailError, SmtpMailer, build_message, parse_incoming
from tests.automation_helpers import MOTIVATION, FakeDriver, FakeMailer, automation, setup


@pytest.fixture
def submitted(ctx: AppContext, tmp_path: Path) -> int:
    ids = setup(ctx, tmp_path)
    automation(ctx)
    out = runner.run(ctx, ids[0], "submit", lambda: FakeDriver())
    assert out.result == "submitted"
    return ids[0]


def _contact(ctx: AppContext, name: str = "Avery Recruiter", **kw: object) -> int:
    args: dict[str, object] = dict(
        company="Examplar AI",
        role="University Recruiter",
        email="avery@example.com",
        source="company careers page",
    )
    args.update(kw)
    return tracking.add_contact(ctx, name, **args)  # type: ignore[arg-type]


def test_off_by_default_sends_nothing(ctx: AppContext, submitted: int) -> None:
    automation(ctx, auto_send_email=False)
    _contact(ctx)
    m = FakeMailer()
    res = auto.run(ctx, m)
    assert m.sent == [] and "auto_send_email is off" in res.skipped[0]


def test_sends_personalized_reviewed_email_with_resume(ctx: AppContext, submitted: int) -> None:
    cid = _contact(ctx)
    m = FakeMailer()
    res = auto.run(ctx, m)
    assert len(m.sent) == 1, res
    msg = m.sent[0]
    body = msg.get_body(("plain",)).get_content()  # type: ignore[union-attr]
    assert msg["To"] == "avery@example.com"
    assert body.startswith("Hi Avery,")
    assert MOTIVATION in body and "[[" not in body
    assert [p.get_filename() for p in msg.iter_attachments()] == ["resume.pdf"]
    row = ctx.db.query_one("SELECT * FROM outreach WHERE contact_id=?", (cid,))
    assert row["status"] == "sent" and row["kind"] == "recruiter" and row["message_id"]
    assert row["follow_up_due"]
    # Nothing else goes to this company while that message is waiting.
    _contact(ctx, "Blake Manager", role="Engineering Manager", email="blake@example.com")
    assert auto.run(ctx, m).sent == [] and len(m.sent) == 1


def test_only_after_submission_and_only_recorded_contacts(ctx: AppContext, tmp_path: Path) -> None:
    setup(ctx, tmp_path)
    automation(ctx)
    _contact(ctx)
    m = FakeMailer()
    assert auto.run(ctx, m).sent == []  # nothing submitted yet


def test_contact_without_source_or_email_is_skipped(ctx: AppContext, submitted: int) -> None:
    _contact(ctx, source=None)
    _contact(ctx, "No Email", email=None)
    m = FakeMailer()
    auto.run(ctx, m)
    assert m.sent == []


def test_alumni_email_needs_the_users_connection(ctx: AppContext, submitted: int) -> None:
    _contact(ctx, "Casey Alum", role="Engineer", connection="We both studied at Example Poly")
    m = FakeMailer()
    auto.run(ctx, m)
    body = m.sent[0].get_body(("plain",)).get_content()  # type: ignore[union-attr]
    assert "We both studied at Example Poly." in body and "[[" not in body


def test_unfilled_marker_is_never_sent(ctx: AppContext, tmp_path: Path) -> None:
    ids = setup(ctx, tmp_path, motivation=None)
    automation(ctx)
    # Without a motivation the letter keeps its marker: submit by hand-off is simulated.
    tracking.set_status(ctx, ids[0], tracking.ApplicationStatus.SUBMITTED)
    _contact(ctx)
    m = FakeMailer()
    res = auto.run(ctx, m)
    assert m.sent == [] and "unfilled" in res.skipped[0]


def test_daily_cap(ctx: AppContext, submitted: int) -> None:
    automation(ctx, max_emails_per_day=0)
    _contact(ctx)
    m = FakeMailer()
    res = auto.run(ctx, m)
    assert m.sent == [] and "cap" in res.skipped[0]


def test_dry_run_and_pause(ctx: AppContext, submitted: int) -> None:
    _contact(ctx)
    m = FakeMailer()
    res = auto.run(ctx, m, dry_run=True)
    assert m.sent == [] and res.sent[0].startswith("[dry run]")
    runner.set_paused(ctx, True)
    assert auto.run(ctx, m).skipped == ["autopilot is paused"] and m.sent == []


def test_reply_stops_follow_up(ctx: AppContext, submitted: int) -> None:
    _contact(ctx)
    m = FakeMailer()
    auto.run(ctx, m)
    m.inbox.append(Incoming("avery@example.com", "Re: hi", "today"))
    res = auto.run(ctx, m)
    assert res.replies == ["Avery Recruiter replied"]
    row = ctx.db.query_one("SELECT * FROM outreach WHERE status='replied'")
    assert row is not None and row["follow_up_due"] is None


def test_bounce_closes(ctx: AppContext, submitted: int) -> None:
    _contact(ctx)
    m = FakeMailer()
    auto.run(ctx, m)
    m.inbox.append(Incoming("mailer-daemon@example.com", "Undelivered", "x", "avery@example.com"))
    res = auto.run(ctx, m)
    assert "bounced" in res.replies[0]
    assert (
        ctx.db.query_one("SELECT status FROM outreach WHERE contact_id IS NOT NULL")["status"]
        == "closed"
    )


def test_exactly_one_follow_up_threaded_as_a_reply(ctx: AppContext, submitted: int) -> None:
    _contact(ctx)
    m = FakeMailer()
    auto.run(ctx, m)
    first = m.sent[0]
    past = (utc_now() - timedelta(days=1)).isoformat()
    with ctx.db.transaction() as c:
        c.execute("UPDATE outreach SET follow_up_due=? WHERE status='sent'", (past,))
    auto.run(ctx, m)
    assert len(m.sent) == 2
    fu = m.sent[1]
    assert fu["In-Reply-To"] == first["Message-ID"] and fu["Subject"].startswith("Re:")
    assert "Hi Avery," in fu.get_body(("plain",)).get_content()  # type: ignore[union-attr]
    auto.run(ctx, m)
    assert len(m.sent) == 2  # never a second follow-up


def test_smtp_failure_is_logged_and_nothing_marked_sent(ctx: AppContext, submitted: int) -> None:
    _contact(ctx)
    res = auto.run(ctx, FakeMailer(fail=True))
    assert res.errors and res.sent == []
    assert ctx.db.query_one("SELECT result FROM email_log")["result"] == "failed"
    assert ctx.db.query_one("SELECT COUNT(*) AS n FROM outreach WHERE status='sent'")["n"] == 0


def test_credentials_only_from_environment(
    ctx: AppContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("CAREEROS_SMTP_PASSWORD", raising=False)
    with pytest.raises(MailError, match="app password"):
        SmtpMailer.from_env(ctx.config.automation, "me@example.com")
    monkeypatch.setenv("CAREEROS_SMTP_PASSWORD", "not-a-real-password")
    m = SmtpMailer.from_env(ctx.config.automation, "me@example.com")
    assert m.user == "me@example.com"
    # The password is never stored anywhere CareerOS writes.
    for (dump,) in ctx.db.query("SELECT group_concat(value) FROM meta"):
        assert "not-a-real-password" not in str(dump)


def test_parse_incoming_detects_bounces() -> None:
    raw = (
        b"From: Mail Delivery Subsystem <mailer-daemon@example.com>\r\n"
        b"Subject: Delivery Status Notification (Failure)\r\n\r\n"
        b"Final-Recipient: rfc822; avery@example.com\r\nStatus: 5.1.1\r\n"
    )
    got = parse_incoming(raw)
    assert got.bounced_address == "avery@example.com"
    ok = parse_incoming(b"From: Avery <Avery@Example.com>\r\nSubject: Re: hi\r\n\r\nThanks")
    assert ok.sender == "avery@example.com" and ok.bounced_address is None


def test_build_message_threads_and_attaches(tmp_path: Path) -> None:
    pdf = tmp_path / "resume.pdf"
    pdf.write_bytes(b"%PDF")
    msg = build_message(
        from_addr="me@example.com",
        from_name="Jordan Sample",
        to="you@example.com",
        subject="Hi",
        body="Body",
        attachments=[pdf],
        in_reply_to="<x@example.com>",
    )
    assert msg["References"] == "<x@example.com>" and msg["Message-ID"].endswith("@example.com>")
    assert [a.get_content_type() for a in msg.iter_attachments()] == ["application/pdf"]
