"""Autopilot (ADR 0010): one command that runs the whole application process.

find postings -> score and shortlist -> prepare packages -> apply in the browser ->
email the contacts you recorded -> read replies -> follow up once -> report what needs you.

Each step obeys its own gates (see apply.runner and mail.auto); autopilot adds a global
pause switch and a dry-run mode that changes nothing outside CareerOS.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from careeros import pipeline, tracking
from careeros.apply import answers as bank
from careeros.apply import runner
from careeros.apply.browser import BrowserUnavailableError, FormDriver
from careeros.context import AppContext
from careeros.core.clock import utc_now
from careeros.core.db import from_json
from careeros.core.errors import CareerOSError
from careeros.mail import auto as mail_auto
from careeros.mail.mailer import Mailer


@dataclass
class AutopilotReport:
    dry_run: bool
    paused: bool = False
    fetched: int = 0
    shortlisted: int = 0
    prepared: list[str] = field(default_factory=list)
    applied: list[runner.ApplyOutcome] = field(default_factory=list)
    mail: mail_auto.SendResult | None = None
    needs_you: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    report_path: Path | None = None


def _waiting_on_user(ctx: AppContext, app_id: int) -> list[str]:
    """Questions from the last attempt that the user still has not answered."""
    r = ctx.db.query_one(
        "SELECT result, reasons FROM apply_attempts WHERE application_id=? ORDER BY id DESC"
        " LIMIT 1",
        (app_id,),
    )
    if r is None or r["result"] != "needs_you":
        return []
    qs = [x[len("question: ") :] for x in from_json(r["reasons"], []) if x.startswith("question: ")]
    open_q = {b.question for b in bank.pending(ctx)}
    still = [q for q in qs if q.strip() in open_q]
    return still if still and len(still) == len(qs) else []


def run(
    ctx: AppContext,
    *,
    driver_factory: Callable[[], FormDriver] | None,
    mailer_factory: Callable[[], Mailer] | None,
    dry_run: bool = False,
    top: int | None = None,
    log: Callable[[str], None] = lambda s: None,
) -> AutopilotReport:
    rep = AutopilotReport(dry_run=dry_run)
    if runner.is_paused(ctx) and not dry_run:
        rep.paused = True
        return rep
    # 1-3: find, score, prepare.
    if ctx.config.sources.live_fetch_enabled and ctx.config.sources.boards:
        try:
            for s in pipeline.fetch_boards(ctx):
                rep.fetched += s.created
        except CareerOSError as exc:
            rep.errors.append(f"fetching boards: {exc}")
    res = pipeline.run(ctx, top=top)
    rep.shortlisted = len(res.shortlist)
    rep.prepared = [f"application {p.application_id}: {p.status}" for p in res.packages]
    rep.errors += res.errors
    # 4: apply, best match first.
    order = [r.application_id for r in res.shortlist if r.application_id is not None]
    ready = [
        int(r["id"])
        for r in ctx.db.query("SELECT id FROM applications WHERE status='ready_for_review'")
    ]
    queue = [a for a in order if a in ready] + [a for a in ready if a not in order]
    for app_id in queue:
        waiting = _waiting_on_user(ctx, app_id)
        if waiting:
            rep.needs_you.append(
                f"application {app_id}: answer {len(waiting)} question(s) "
                "(careeros answers pending)"
            )
            continue
        if driver_factory is None:
            rep.needs_you.append(f"application {app_id}: ready; browser add-on not installed")
            continue
        try:
            out = runner.run(ctx, app_id, "check" if dry_run else "submit", driver_factory, log=log)
        except BrowserUnavailableError as exc:
            rep.errors.append(str(exc))
            break
        except Exception as exc:  # one broken page must not stop the run
            rep.errors.append(f"application {app_id}: {type(exc).__name__}: {exc}")
            continue
        rep.applied.append(out)
        if out.result in ("needs_you", "blocked", "unconfirmed", "failed", "filled"):
            rep.needs_you.append(
                f"application {app_id}: {out.result} - " + "; ".join(out.reasons[:4])
            )
    # 5-6: email, replies, follow-ups.
    if mailer_factory is not None:
        try:
            rep.mail = mail_auto.run(ctx, mailer_factory(), dry_run=dry_run)
        except CareerOSError as exc:
            rep.errors.append(f"email: {exc}")
    for q in bank.pending(ctx):
        rep.needs_you.append(f"question {q.id} (seen {q.seen_count}x): {q.question[:120]}")
    rep.report_path = _write(ctx, rep)
    return rep


def format_report(rep: AutopilotReport) -> str:
    if rep.paused:
        return "Autopilot is paused. Resume with: careeros autopilot resume"
    lines = [
        f"Autopilot {'dry run' if rep.dry_run else 'run'} - {utc_now().isoformat()[:16]}Z",
        f"New postings: {rep.fetched}; shortlist: {rep.shortlisted}; "
        f"packages prepared: {len(rep.prepared)}",
        "",
        "Applications:",
    ]
    for o in rep.applied:
        lines.append(f"  {o.application_id}: {o.result}" + (f" ({o.url})" if o.url else ""))
    if not rep.applied:
        lines.append("  none attempted")
    if rep.mail is not None:
        lines += ["", "Email:"]
        lines += [f"  sent: {x}" for x in rep.mail.sent]
        lines += [f"  reply: {x}" for x in rep.mail.replies]
        lines += [f"  skipped: {x}" for x in rep.mail.skipped]
        lines += [f"  error: {x}" for x in rep.mail.errors]
    if rep.needs_you:
        lines += ["", "Needs you:"] + [f"  - {x}" for x in rep.needs_you]
    if rep.errors:
        lines += ["", "Errors:"] + [f"  - {x}" for x in rep.errors]
    return "\n".join(lines)


def _write(ctx: AppContext, rep: AutopilotReport) -> Path:
    d = ctx.data_dir / "autopilot"
    d.mkdir(parents=True, exist_ok=True)
    path = d / f"{utc_now().strftime('%Y-%m-%dT%H%M%S')}.md"
    path.write_text(format_report(rep) + "\n", encoding="utf-8")
    tracking.write_dashboard(ctx, tracking.report(ctx))
    return path
