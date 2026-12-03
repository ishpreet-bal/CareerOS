"""Application lifecycle, deadlines and outcome analytics (M9).

``submitted`` is recorded when you say you submitted (``careeros app update <id>
submitted``) or when CareerOS sent an application from a batch you approved (ADR 0012). Transitions are validated against
``TRANSITIONS``; every change is an ``application_events`` row.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from statistics import median
from typing import Any

from careeros.context import AppContext
from careeros.core.clock import utc_now
from careeros.core.errors import CareerOSError
from careeros.domain.models import Application, ApplicationStatus, Job, Priority

S = ApplicationStatus
TRANSITIONS: dict[ApplicationStatus, frozenset[ApplicationStatus]] = {
    S.SHORTLISTED: frozenset({S.PREPARING, S.READY_FOR_REVIEW, S.SUBMITTED, S.WITHDRAWN}),
    S.PREPARING: frozenset({S.SHORTLISTED, S.READY_FOR_REVIEW, S.SUBMITTED, S.WITHDRAWN}),
    S.READY_FOR_REVIEW: frozenset({S.PREPARING, S.SUBMITTED, S.WITHDRAWN}),
    S.SUBMITTED: frozenset(
        {S.ASSESSMENT, S.INTERVIEW, S.OFFER, S.REJECTED, S.NO_RESPONSE, S.WITHDRAWN}
    ),
    S.ASSESSMENT: frozenset({S.INTERVIEW, S.OFFER, S.REJECTED, S.NO_RESPONSE, S.WITHDRAWN}),
    S.INTERVIEW: frozenset({S.INTERVIEW, S.OFFER, S.REJECTED, S.NO_RESPONSE, S.WITHDRAWN}),
    S.NO_RESPONSE: frozenset({S.ASSESSMENT, S.INTERVIEW, S.OFFER, S.REJECTED, S.WITHDRAWN}),
    S.OFFER: frozenset({S.ACCEPTED, S.WITHDRAWN, S.REJECTED}),
    S.ACCEPTED: frozenset(),
    S.REJECTED: frozenset(),
    S.WITHDRAWN: frozenset(),
}
TERMINAL = frozenset(s for s, nxt in TRANSITIONS.items() if not nxt)
SUBMITTED_OR_LATER = frozenset(
    {S.SUBMITTED, S.ASSESSMENT, S.INTERVIEW, S.OFFER, S.ACCEPTED, S.REJECTED, S.NO_RESPONSE}
)
RESPONDED = frozenset({S.ASSESSMENT, S.INTERVIEW, S.OFFER, S.ACCEPTED, S.REJECTED})
OUTCOMES = frozenset({S.OFFER, S.ACCEPTED, S.REJECTED, S.NO_RESPONSE, S.WITHDRAWN})


class TransitionError(CareerOSError):
    pass


def track(ctx: AppContext, job_id: int, *, priority: Priority = Priority.NORMAL) -> Application:
    """Start tracking a job (status ``shortlisted``); idempotent."""
    job = ctx.jobs.get(job_id)
    existing = ctx.personal.get_application_for_job(job_id)
    if existing is not None:
        return existing
    return ctx.personal.create_application(
        Application(job_id=job_id, priority=priority, deadline=job.closes_at)
    )


def transition(
    ctx: AppContext, app_id: int, to: ApplicationStatus, *, note: str | None = None
) -> Application:
    app = ctx.personal.get_application(app_id)
    if to not in TRANSITIONS[app.status]:
        allowed = ", ".join(sorted(s.value for s in TRANSITIONS[app.status])) or "none (final)"
        raise TransitionError(
            f"Application {app_id} is {app.status.value}; it can move to: {allowed}"
        )
    details: dict[str, object] = {"by": "user"}
    if note:
        details["note"] = note
    updated = ctx.personal.update_application_status(app_id, to, details=details)
    if to in OUTCOMES and updated.outcome_at is None:
        updated = ctx.personal.update_application(
            updated.model_copy(update={"outcome_at": utc_now().isoformat(timespec="seconds")}),
            event="outcome_recorded",
        )
    return updated


def set_deadline(ctx: AppContext, app_id: int, deadline: str) -> Application:
    try:
        date.fromisoformat(deadline[:10])
    except ValueError as exc:
        raise CareerOSError(f"deadline must be YYYY-MM-DD, got {deadline!r}") from exc
    app = ctx.personal.get_application(app_id)
    return ctx.personal.update_application(
        app.model_copy(update={"deadline": deadline[:10]}), event="deadline_set"
    )


@dataclass
class DeadlineRow:
    application_id: int
    job: Job
    company: str
    deadline: str
    days_left: int
    status: ApplicationStatus


def deadlines(
    ctx: AppContext, *, within_days: int = 14, today: date | None = None
) -> list[DeadlineRow]:
    """Open (not yet submitted) applications with a deadline in the next ``within_days``
    days, plus any already overdue, soonest first."""
    today = today or utc_now().date()
    out = []
    for app in ctx.personal.list_applications():
        if app.status in SUBMITTED_OR_LATER or app.status in TERMINAL:
            continue
        job = ctx.jobs.get(app.job_id)
        raw = app.deadline or job.closes_at
        if not raw:
            continue
        try:
            d = date.fromisoformat(raw[:10])
        except ValueError:
            continue
        left = (d - today).days
        if left <= within_days:
            assert app.id is not None
            out.append(
                DeadlineRow(
                    app.id, job, ctx.companies.get(job.company_id).name, raw[:10], left, app.status
                )
            )
    return sorted(out, key=lambda r: r.days_left)


@dataclass
class Analytics:
    total: int = 0
    by_status: dict[str, int] = field(default_factory=dict)
    submitted: int = 0
    responded: int = 0
    interviews: int = 0
    offers: int = 0
    response_rate: float | None = None
    interview_rate: float | None = None
    offer_rate: float | None = None
    median_days_to_response: float | None = None
    by_role_family: dict[str, dict[str, int]] = field(default_factory=dict)
    by_source: dict[str, dict[str, int]] = field(default_factory=dict)

    def lines(self) -> list[str]:
        def pct(x: float | None) -> str:
            return "n/a" if x is None else f"{100 * x:.0f}%"

        out = [
            f"Applications: {self.total}  ("
            + ", ".join(f"{k} {v}" for k, v in sorted(self.by_status.items()))
            + ")",
            f"Submitted: {self.submitted}; response rate {pct(self.response_rate)}, "
            f"interview rate {pct(self.interview_rate)}, offer rate {pct(self.offer_rate)}",
        ]
        if self.median_days_to_response is not None:
            out.append(f"Median days to first response: {self.median_days_to_response:.1f}")
        for name, table in (("role family", self.by_role_family), ("source", self.by_source)):
            for k, v in sorted(table.items()):
                out.append(
                    f"  by {name} {k}: submitted {v['submitted']}, "
                    f"responded {v['responded']}, interviews {v['interviews']}"
                )
        return out


def _ts(text: str | None) -> datetime | None:
    if not text:
        return None
    try:
        return datetime.fromisoformat(text)
    except ValueError:
        return None


def analytics(ctx: AppContext) -> Analytics:
    a = Analytics()
    statuses: Counter[str] = Counter()
    days: list[float] = []
    for app in ctx.personal.list_applications():
        assert app.id is not None
        a.total += 1
        statuses[app.status.value] += 1
        events = ctx.personal.list_application_events(app.id)
        reached = {e.to_status for e in events if e.to_status is not None} | {app.status}
        submitted = bool(reached & SUBMITTED_OR_LATER)
        responded = bool(reached & RESPONDED)
        interviewed = bool(reached & {S.INTERVIEW, S.OFFER, S.ACCEPTED})
        offered = bool(reached & {S.OFFER, S.ACCEPTED})
        a.submitted += submitted
        a.responded += responded
        a.interviews += interviewed
        a.offers += offered
        sub_at = _ts(app.submitted_at)
        first = next((_ts(e.occurred_at) for e in events if e.to_status in RESPONDED), None)
        if sub_at and first:
            days.append((first - sub_at) / timedelta(days=1))
        job = ctx.jobs.get(app.job_id)
        family = job.role_family.value if job.role_family else "unknown"
        src = ctx.db.query_one("SELECT kind FROM job_sources WHERE id=?", (job.source_id,))
        for key, table in (
            (family, a.by_role_family),
            (src["kind"] if src else "seed", a.by_source),
        ):
            row = table.setdefault(key, {"submitted": 0, "responded": 0, "interviews": 0})
            row["submitted"] += submitted
            row["responded"] += responded
            row["interviews"] += interviewed
    a.by_status = dict(statuses)
    if a.submitted:
        a.response_rate = a.responded / a.submitted
        a.interview_rate = a.interviews / a.submitted
        a.offer_rate = a.offers / a.submitted
    if days:
        a.median_days_to_response = median(days)
    return a


def application_rows(ctx: AppContext) -> list[dict[str, Any]]:
    rows = []
    for app in ctx.personal.list_applications():
        job = ctx.jobs.get(app.job_id)
        rows.append(
            {
                "id": app.id,
                "job_id": job.id,
                "title": job.title,
                "company": ctx.companies.get(job.company_id).name,
                "status": app.status.value,
                "priority": app.priority.value,
                "deadline": app.deadline or job.closes_at,
                "submitted_at": app.submitted_at,
                "url": job.url,
                "has_documents": app.resume_document_id is not None,
            }
        )
    return rows
