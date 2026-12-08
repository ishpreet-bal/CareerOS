"""Application and outreach tracking (M9).

CareerOS records what happened ("submitted", "sent", "they replied"): what the user did
themselves, and - when the user turned automation on (ADR 0010) - what CareerOS did for
them in the browser or from their mailbox. Follow-ups become due a
configurable number of days after a message the user sent got no reply.
"""

from __future__ import annotations

import html
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from typing import Any

from careeros.context import AppContext
from careeros.core.clock import utc_now, utc_now_iso
from careeros.core.db import to_json
from careeros.core.errors import CareerOSError
from careeros.domain.models import ApplicationStatus

TERMINAL = {
    ApplicationStatus.ACCEPTED,
    ApplicationStatus.REJECTED,
    ApplicationStatus.WITHDRAWN,
}
_ORDER = [
    ApplicationStatus.SHORTLISTED,
    ApplicationStatus.PREPARING,
    ApplicationStatus.READY_FOR_REVIEW,
    ApplicationStatus.SUBMITTED,
    ApplicationStatus.ASSESSMENT,
    ApplicationStatus.INTERVIEW,
    ApplicationStatus.OFFER,
    ApplicationStatus.ACCEPTED,
]


class TrackingError(CareerOSError):
    pass


def set_status(
    ctx: AppContext,
    app_id: int,
    status: ApplicationStatus,
    *,
    note: str | None = None,
    force: bool = False,
) -> None:
    app = ctx.personal.get_application(app_id)
    if app.status in TERMINAL and not force:
        raise TrackingError(f"Application {app_id} is already {app.status.value}")
    if (
        status is ApplicationStatus.SUBMITTED
        and app.status not in (ApplicationStatus.READY_FOR_REVIEW, ApplicationStatus.PREPARING)
        and not force
    ):
        raise TrackingError(f"Application {app_id} is {app.status.value}; cannot mark submitted")
    if (
        status in _ORDER
        and app.status in _ORDER
        and _ORDER.index(status) < _ORDER.index(app.status)
        and not force
    ):
        raise TrackingError(
            f"{app.status.value} -> {status.value} moves backwards; use --force if intended"
        )
    ctx.personal.update_application_status(app_id, status, details={"note": note} if note else {})
    if status in (
        ApplicationStatus.OFFER,
        ApplicationStatus.REJECTED,
        ApplicationStatus.ACCEPTED,
        ApplicationStatus.NO_RESPONSE,
    ):
        with ctx.db.transaction() as c:
            c.execute(
                "UPDATE applications SET outcome_at=COALESCE(outcome_at, ?) WHERE id=?",
                (utc_now_iso(), app_id),
            )


def add_note(ctx: AppContext, app_id: int, note: str) -> None:
    ctx.personal.get_application(app_id)
    with ctx.db.transaction() as c:
        c.execute(
            "INSERT INTO application_events (application_id, event_type, details, occurred_at)"
            " VALUES (?,?,?,?)",
            (app_id, "note", to_json({"note": note}), utc_now_iso()),
        )


def set_deadline(ctx: AppContext, app_id: int, deadline: str) -> None:
    ctx.personal.get_application(app_id)
    with ctx.db.transaction() as c:
        c.execute(
            "UPDATE applications SET deadline=?, updated_at=? WHERE id=?",
            (deadline, utc_now_iso(), app_id),
        )


# ------------------------------------------------------------------ contacts / outreach
def add_contact(
    ctx: AppContext,
    name: str,
    *,
    company: str | None = None,
    role: str | None = None,
    email: str | None = None,
    profile_url: str | None = None,
    source: str | None = None,
    connection: str | None = None,
) -> int:
    company_id = None
    if company:
        row = ctx.db.query_one("SELECT id FROM companies WHERE name=?", (company,))
        company_id = row["id"] if row else None
    with ctx.db.transaction() as c:
        cur = c.execute(
            "INSERT INTO contacts (name, role, company_id, email, profile_url, source,"
            " connection, created_at) VALUES (?,?,?,?,?,?,?,?)",
            (name, role, company_id, email, profile_url, source, connection, utc_now_iso()),
        )
    assert cur.lastrowid is not None
    return cur.lastrowid


def mark_sent(ctx: AppContext, outreach_id: int, *, contact_id: int | None = None) -> str:
    """The user sent this draft themselves. Schedules a follow-up."""
    row = ctx.db.query_one("SELECT * FROM outreach WHERE id=?", (outreach_id,))
    if row is None:
        raise TrackingError(f"Outreach {outreach_id} not found")
    if row["status"] != "draft":
        raise TrackingError(f"Outreach {outreach_id} is already {row['status']}")
    now = utc_now().replace(microsecond=0)
    due = (now + timedelta(days=ctx.config.search.follow_up_days)).isoformat()
    with ctx.db.transaction() as c:
        c.execute(
            "UPDATE outreach SET status='sent', sent_at=?, follow_up_due=?, updated_at=?,"
            " contact_id=COALESCE(?, contact_id) WHERE id=? AND status='draft'",
            (
                now.isoformat(),
                due if row["kind"] != "follow_up" else None,
                now.isoformat(),
                contact_id,
                outreach_id,
            ),
        )
        c.execute(
            "INSERT INTO application_events (application_id, event_type, details, occurred_at)"
            " VALUES (?,?,?,?)",
            (
                row["application_id"],
                "outreach_sent",
                to_json({"outreach_id": outreach_id, "kind": row["kind"]}),
                now.isoformat(),
            ),
        )
    return due


def mark_outcome(ctx: AppContext, outreach_id: int, status: str) -> None:
    if status not in ("replied", "no_reply", "closed"):
        raise TrackingError("status must be replied, no_reply or closed")
    with ctx.db.transaction() as c:
        cur = c.execute(
            "UPDATE outreach SET status=?, follow_up_due=NULL, updated_at=? WHERE id=?"
            " AND status='sent'",
            (status, utc_now_iso(), outreach_id),
        )
        if cur.rowcount == 0:
            raise TrackingError(f"Outreach {outreach_id} is not a sent message")


def due_follow_ups(ctx: AppContext) -> list[dict[str, Any]]:
    rows = ctx.db.query(
        "SELECT o.*, j.title, c.name AS company FROM outreach o"
        " JOIN applications a ON a.id = o.application_id JOIN jobs j ON j.id = a.job_id"
        " JOIN companies c ON c.id = j.company_id"
        " WHERE o.status='sent' AND o.follow_up_due IS NOT NULL AND o.follow_up_due <= ?"
        " AND NOT EXISTS (SELECT 1 FROM outreach f WHERE f.parent_id = o.id)"
        " ORDER BY o.follow_up_due",
        (utc_now_iso(),),
    )
    return [dict(r) for r in rows]


def draft_follow_up(ctx: AppContext, outreach_id: int) -> int:
    from careeros.documents import builder
    from careeros.jobs import analysis as job_analysis
    from careeros.research import research

    row = ctx.db.query_one("SELECT * FROM outreach WHERE id=?", (outreach_id,))
    if row is None or row["status"] != "sent":
        raise TrackingError(f"Outreach {outreach_id} is not a sent message")
    app = ctx.personal.get_application(row["application_id"])
    job = ctx.jobs.get(app.job_id)
    inp = builder.gather(ctx, job, job_analysis.analyze(ctx, job), research(ctx, job.company_id))
    e = builder.follow_up(inp, row["sent_at"])
    now = utc_now_iso()
    with ctx.db.transaction() as c:
        cur = c.execute(
            "INSERT INTO outreach (application_id, contact_id, kind, status, subject, body,"
            " parent_id, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?)",
            (
                app.id,
                row["contact_id"],
                "follow_up",
                "draft",
                e.subject,
                e.body,
                outreach_id,
                now,
                now,
            ),
        )
    assert cur.lastrowid is not None
    return cur.lastrowid


# ------------------------------------------------------------------ reporting
@dataclass
class Report:
    by_status: dict[str, int]
    by_family: dict[str, dict[str, int]]
    submitted: int
    responses: int
    outreach_sent: int
    outreach_replied: int
    deadlines: list[dict[str, Any]]
    follow_ups: list[dict[str, Any]]

    @property
    def response_rate(self) -> float | None:
        return self.responses / self.submitted if self.submitted else None

    @property
    def reply_rate(self) -> float | None:
        return self.outreach_replied / self.outreach_sent if self.outreach_sent else None


def report(ctx: AppContext, *, deadline_days: int = 14) -> Report:
    by_status: dict[str, int] = {}
    by_family: dict[str, dict[str, int]] = {}
    submitted = responses = 0
    past_submit = {s.value for s in _ORDER[_ORDER.index(ApplicationStatus.SUBMITTED) :]} | {
        "rejected",
        "no_response",
        "withdrawn",
    }
    responded = {"assessment", "interview", "offer", "accepted", "rejected"}
    for r in ctx.db.query(
        "SELECT a.status, COALESCE(j.role_family,'other') AS fam FROM applications a"
        " JOIN jobs j ON j.id = a.job_id"
    ):
        by_status[r["status"]] = by_status.get(r["status"], 0) + 1
        fam = by_family.setdefault(r["fam"], {})
        fam[r["status"]] = fam.get(r["status"], 0) + 1
        if r["status"] in past_submit:
            submitted += 1
        if r["status"] in responded:
            responses += 1
    sent = ctx.db.query_one(
        "SELECT COUNT(*) AS n, SUM(status='replied') AS r FROM outreach WHERE sent_at IS NOT NULL"
    )
    horizon = (utc_now() + timedelta(days=deadline_days)).date().isoformat()
    deadlines = [
        dict(r)
        for r in ctx.db.query(
            "SELECT a.id, a.deadline, a.status, j.title, c.name AS company FROM applications a"
            " JOIN jobs j ON j.id=a.job_id JOIN companies c ON c.id=j.company_id"
            " WHERE a.deadline IS NOT NULL AND a.deadline <= ? AND a.status IN"
            " ('shortlisted','preparing','ready_for_review') ORDER BY a.deadline",
            (horizon,),
        )
    ]
    return Report(
        by_status,
        by_family,
        submitted,
        responses,
        int(sent["n"] or 0) if sent else 0,
        int(sent["r"] or 0) if sent else 0,
        deadlines,
        due_follow_ups(ctx),
    )


def format_report(r: Report) -> str:
    lines = ["Applications by status:"]
    for k, v in sorted(r.by_status.items()):
        lines.append(f"  {k:18} {v}")
    rr = f"{r.response_rate:.0%}" if r.response_rate is not None else "n/a"
    orr = f"{r.reply_rate:.0%}" if r.reply_rate is not None else "n/a"
    lines += [
        f"Submitted: {r.submitted}  responses: {r.responses}  response rate: {rr}",
        f"Outreach sent: {r.outreach_sent}  replies: {r.outreach_replied}  reply rate: {orr}",
        "By role family:",
    ]
    for fam, counts in sorted(r.by_family.items()):
        lines.append(f"  {fam:10} " + ", ".join(f"{k}={v}" for k, v in sorted(counts.items())))
    lines.append(f"Deadlines in the next 14 days: {len(r.deadlines)}")
    for d in r.deadlines:
        lines.append(
            f"  app {d['id']}: {d['deadline']} {d['company']} — {d['title']} [{d['status']}]"
        )
    lines.append(f"Follow-ups due: {len(r.follow_ups)}")
    for f in r.follow_ups:
        lines.append(
            f"  outreach {f['id']} ({f['kind']}) {f['company']} — {f['title']}, "
            f"due {f['follow_up_due'][:10]}"
        )
    return "\n".join(lines)


def write_dashboard(ctx: AppContext, r: Report) -> Path:
    """A static HTML dashboard in the data directory (never in the repository)."""
    out = ctx.data_dir / "reports" / "dashboard.html"
    out.parent.mkdir(parents=True, exist_ok=True)
    rows = "".join(
        f"<tr><td>{html.escape(k)}</td><td>{v}</td></tr>" for k, v in sorted(r.by_status.items())
    )
    dl = (
        "".join(
            f"<li>{html.escape(str(d['deadline']))} — {html.escape(d['company'])}: "
            f"{html.escape(d['title'])}</li>"
            for d in r.deadlines
        )
        or "<li>none</li>"
    )
    fu = (
        "".join(
            f"<li>{html.escape(f['company'])}: {html.escape(f['title'])} ({html.escape(f['kind'])})"
            "</li>"
            for f in r.follow_ups
        )
        or "<li>none</li>"
    )
    rr = f"{r.response_rate:.0%}" if r.response_rate is not None else "n/a"
    orr = f"{r.reply_rate:.0%}" if r.reply_rate is not None else "n/a"
    out.write_text(
        "<!doctype html><meta charset=utf-8><title>CareerOS dashboard</title>"
        "<style>body{font:15px system-ui;max-width:720px;margin:2em auto;padding:0 16px}"
        "td{padding:2px 12px}</style>"
        f"<h1>CareerOS</h1><p>Response rate {rr}; outreach reply rate {orr}</p>"
        f"<h2>Applications</h2><table>{rows}</table>"
        f"<h2>Deadlines (14 days)</h2><ul>{dl}</ul><h2>Follow-ups due</h2><ul>{fu}</ul>",
        encoding="utf-8",
    )
    return out
