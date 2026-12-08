"""Apply to one job in the browser (ADR 0010).

Modes:
- ``check``  - open the form and work out every answer, fill nothing (a dry run).
- ``fill``   - fill the form; a visible browser then waits for *you* to review and submit.
- ``submit`` - fill and submit, only when every gate passes; otherwise it falls back to
  ``fill`` (visible browser) or stops and tells you what is missing (headless).

Gates for ``submit`` (all must hold): automation.auto_submit is on and autopilot is not
paused; the package is ready_for_review (zero unsupported statements); eligibility is
``eligible``; the posting does not forbid automated applications; daily and per-company
caps; the form is on a supported board; every required field has an answer the user
stated; no [[...]] marker would be submitted; and no CAPTCHA challenge is showing.
A submission counts only when the page confirms it.
"""

from __future__ import annotations

import re
import urllib.parse
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import timedelta
from pathlib import Path
from typing import Literal

from careeros.apply import answers as bank
from careeros.apply.browser import FormDriver
from careeros.apply.fields import Fill, FormField, is_consent, resolve
from careeros.apply.knowledge import MARKER, build, markdown_to_html
from careeros.context import AppContext
from careeros.core.clock import utc_now, utc_now_iso
from careeros.core.db import from_json, to_json
from careeros.domain.models import Application, ApplicationStatus

Mode = Literal["check", "fill", "submit"]
Result = Literal["submitted", "filled", "blocked", "needs_you", "failed", "unconfirmed"]

SUPPORTED_HOSTS = (
    "job-boards.greenhouse.io",
    "boards.greenhouse.io",
    "jobs.lever.co",
    "jobs.ashbyhq.com",
)
#: Postings that ask applicants not to use automated tools are never auto-submitted.
NO_AUTOMATION = re.compile(
    r"(?i)(automated|auto-?apply|bot)s? (tools?|software|submissions?|applications?) "
    r"(are|is|will be) (not (permitted|allowed|accepted)|prohibited|rejected)|"
    r"do not use (ai|automated|bots?)|applications? (submitted|generated) (by|with|using) "
    r"(ai|automated|bots?)[^.]{0,40}(rejected|disqualified|not be considered)"
)
PAUSE_KEY = "autopilot.paused"


@dataclass
class ApplyOutcome:
    application_id: int
    mode: Mode
    result: Result
    reasons: list[str] = field(default_factory=list)
    filled: list[dict[str, str]] = field(default_factory=list)
    pending_questions: list[str] = field(default_factory=list)
    url: str | None = None
    screenshot: Path | None = None
    attempt_id: int | None = None


def is_paused(ctx: AppContext) -> bool:
    return ctx.db.get_meta(PAUSE_KEY) == "1"


def set_paused(ctx: AppContext, paused: bool) -> None:
    ctx.db.set_meta(PAUSE_KEY, "1" if paused else "0")


def apply_url(ctx: AppContext, job_url: str | None, source_id: int | None, ext: str | None) -> str:
    """The board's own application page for a posting URL."""
    if not job_url:
        raise ValueError("this posting has no URL")
    u = urllib.parse.urlparse(job_url)
    host = u.hostname or ""
    if host == "jobs.lever.co" and not u.path.rstrip("/").endswith("/apply"):
        return job_url.rstrip("/") + "/apply"
    if host == "jobs.ashbyhq.com" and not u.path.rstrip("/").endswith("/application"):
        return job_url.split("?")[0].rstrip("/") + "/application"
    if host in SUPPORTED_HOSTS:
        return job_url
    # Greenhouse boards hosted on a company site link back with ?gh_jid=<id>; the board's
    # own hosted form is the embeddable one for that board token.
    q = urllib.parse.parse_qs(u.query)
    gh = (q.get("gh_jid") or [""])[0] or ext
    if source_id is not None and gh:
        row = ctx.db.query_one(
            "SELECT kind, json_extract(config,'$.slug') AS slug FROM job_sources WHERE id=?",
            (source_id,),
        )
        if row is not None and row["kind"] == "greenhouse" and row["slug"]:
            return (
                "https://job-boards.greenhouse.io/embed/job_app?for="
                f"{urllib.parse.quote(row['slug'])}&token={urllib.parse.quote(str(gh))}"
            )
    raise ValueError(f"{host or job_url} is not a supported application board")


def _today_submissions(ctx: AppContext) -> int:
    since = (utc_now() - timedelta(days=1)).isoformat()
    r = ctx.db.query_one(
        "SELECT COUNT(*) AS n FROM apply_attempts WHERE result='submitted' AND finished_at>=?",
        (since,),
    )
    return int(r["n"]) if r else 0


def _company_applications(ctx: AppContext, company_id: int, days: int) -> int:
    since = (utc_now() - timedelta(days=days)).isoformat()
    r = ctx.db.query_one(
        "SELECT COUNT(*) AS n FROM application_events e JOIN applications a"
        " ON a.id=e.application_id JOIN jobs j ON j.id=a.job_id WHERE j.company_id=?"
        " AND e.event_type='status_changed' AND e.to_status='submitted'"
        " AND e.occurred_at>=?",
        (company_id, since),
    )
    return int(r["n"]) if r else 0


def _package_dir(ctx: AppContext, app_id: int) -> Path | None:
    r = ctx.db.query_one(
        "SELECT details FROM application_events WHERE application_id=? AND"
        " event_type='package_prepared' ORDER BY id DESC LIMIT 1",
        (app_id,),
    )
    if r is None:
        return None
    d = from_json(r["details"], {}).get("directory")
    return Path(d) if d else None


def preflight(ctx: AppContext, app: Application, mode: Mode) -> tuple[list[str], list[str]]:
    """(blocking reasons, reasons that only prevent automatic submission)."""
    assert app.id is not None
    block: list[str] = []
    no_submit: list[str] = []
    job = ctx.jobs.get(app.job_id)
    auto = ctx.config.automation
    if app.status is ApplicationStatus.SUBMITTED or app.submitted_at:
        block.append("already submitted")
    elif app.status is not ApplicationStatus.READY_FOR_REVIEW:
        block.append(
            f"application is '{app.status.value}', not ready_for_review (run careeros prepare "
            "and fix any unsupported statements)"
        )
    try:
        apply_url(ctx, job.url, job.source_id, job.external_id)
    except ValueError as exc:
        block.append(str(exc))
    if mode == "submit":
        if not auto.auto_submit:
            no_submit.append("automation.auto_submit is off in your configuration")
        if is_paused(ctx):
            no_submit.append("autopilot is paused (careeros autopilot resume)")
        elig = ctx.db.query_one(
            "SELECT verdict FROM eligibility_assessments WHERE job_id=? ORDER BY id DESC LIMIT 1",
            (job.id,),
        )
        verdict = elig["verdict"] if elig else "uncertain"
        if auto.require_eligible and verdict != "eligible":
            no_submit.append(f"eligibility is '{verdict}', not 'eligible'")
        if NO_AUTOMATION.search(job.description_raw or ""):
            no_submit.append("the posting asks applicants not to use automated tools")
        if _today_submissions(ctx) >= auto.max_submissions_per_day:
            no_submit.append(f"daily cap reached ({auto.max_submissions_per_day} submissions)")
        if (
            _company_applications(ctx, job.company_id, auto.company_window_days)
            >= auto.max_applications_per_company
        ):
            no_submit.append(
                f"already {auto.max_applications_per_company} application(s) to this company "
                f"in {auto.company_window_days} days"
            )
    return block, no_submit


def _record(ctx: AppContext, out: ApplyOutcome, started: str) -> int:
    with ctx.db.transaction() as c:
        cur = c.execute(
            "INSERT INTO apply_attempts (application_id, mode, result, reasons, fields, url,"
            " screenshot_path, started_at, finished_at) VALUES (?,?,?,?,?,?,?,?,?)",
            (
                out.application_id,
                out.mode,
                out.result,
                to_json(out.reasons + [f"question: {q}" for q in out.pending_questions]),
                to_json(out.filled),
                out.url,
                str(out.screenshot) if out.screenshot else None,
                started,
                utc_now_iso(),
            ),
        )
    assert cur.lastrowid is not None
    return cur.lastrowid


def _prepare_files(ctx: AppContext, driver: FormDriver, app: Application, pkg: Path) -> None:
    title = f"{ctx.personal.get_profile().full_name or 'Resume'}"  # type: ignore[union-attr]
    if app.resume_document_id is not None and not (pkg / "resume.pdf").exists():
        md = ctx.personal.read_document_content(app.resume_document_id).decode("utf-8")
        driver.render_pdf(markdown_to_html(md, title), pkg / "resume.pdf")
    if app.cover_letter_document_id is not None:
        md = ctx.personal.read_document_content(app.cover_letter_document_id).decode("utf-8")
        if not MARKER.search(md):
            driver.render_pdf(
                markdown_to_html(md, f"{title} cover letter"), pkg / "cover_letter.pdf"
            )


def run(
    ctx: AppContext,
    app_id: int,
    mode: Mode,
    driver_factory: Callable[[], FormDriver],
    *,
    log: Callable[[str], None] = lambda s: None,
) -> ApplyOutcome:
    app = ctx.personal.get_application(app_id)
    assert app.id is not None
    job = ctx.jobs.get(app.job_id)
    started = utc_now_iso()
    out = ApplyOutcome(app.id, mode, "blocked")
    block, no_submit = preflight(ctx, app, mode)
    if block:
        out.reasons = block
        out.attempt_id = _record(ctx, out, started)
        return out
    out.url = apply_url(ctx, job.url, job.source_id, job.external_id)
    auto = ctx.config.automation
    pkg = _package_dir(ctx, app.id) or (ctx.data_dir / "packages" / f"{app.id:04d}")
    pkg.mkdir(parents=True, exist_ok=True)
    driver = driver_factory()
    try:
        if mode != "check":
            _prepare_files(ctx, driver, app, pkg)
        k = build(ctx, app, pkg)
        log(f"opening {out.url}")
        driver.open(out.url)
        form = driver.fields()
        if not form:
            out.result, out.reasons = "failed", ["no form fields found on the page"]
            return out
        unresolved: list[FormField] = []
        plan: list[tuple[FormField, Fill]] = []
        for f in form:
            got = resolve(f, k, lambda q: _bank(ctx, q, job.company_id))
            if got is None:
                if f.required:
                    unresolved.append(f)
                continue
            if f.kind == "checkbox" and not f.required and is_consent(f.label):
                continue  # never opt the user into marketing/SMS
            if isinstance(got.value, str) and MARKER.search(got.value):
                unresolved.append(f)
                continue
            plan.append((f, got))
        for f in unresolved:
            bank.record_pending(ctx, f.label or f.name, options=f.options, job_id=job.id)
        out.pending_questions = [f.label or f.name for f in unresolved]
        out.filled = [{"field": f.label[:80], "source": g.source} for f, g in plan]
        if mode == "check":
            out.result = "needs_you" if unresolved else "filled"
            out.reasons = no_submit
            return out
        failed_fields = [f for f, g in plan if not driver.fill(f, g)]
        failed = [f for f in failed_fields if f.required]
        if failed_fields:
            out.reasons.append("could not fill: " + "; ".join(f.label[:60] for f in failed_fields))
        for f in failed:  # e.g. the school is not in the board's list: ask the user
            bank.record_pending(ctx, f.label or f.name, options=f.options, job_id=job.id)
            out.pending_questions.append(f.label or f.name)
        out.screenshot = pkg / f"form-{utc_now().strftime('%Y%m%dT%H%M%S')}.png"
        driver.screenshot(out.screenshot)
        can_submit = mode == "submit" and not no_submit and not unresolved and not failed
        if not can_submit:
            out.reasons += no_submit
            if unresolved:
                out.reasons.append(f"{len(unresolved)} required question(s) need your answer")
            if auto.headless:
                out.result = "needs_you"
                return out
            log("filled; review the form in the browser window and submit it yourself")
            done = driver.wait_for_user(auto.captcha_wait_seconds * 5)
            if done:
                _mark_submitted(ctx, app.id, out, done, by="you, in the browser CareerOS filled")
            else:
                out.result = "filled"
            return out
        if not driver.submit():
            out.result, out.reasons = "failed", ["could not find the form's submit button"]
            return out
        evidence = _await_result(driver, auto.headless, auto.captcha_wait_seconds, out)
        if evidence:
            _mark_submitted(ctx, app.id, out, evidence, by="careeros (auto_submit)")
        return out
    finally:
        try:
            driver.close()
        finally:
            out.attempt_id = _record(ctx, out, started)


def _bank(ctx: AppContext, question: str, company_id: int) -> str | None:
    got = bank.lookup(ctx, question, company_id=company_id)
    return got.answer if got else None


def _await_result(
    driver: FormDriver, headless: bool, captcha_wait: int, out: ApplyOutcome
) -> str | None:
    for _ in range(10):
        got = driver.confirmation()
        if got:
            return got
        if driver.challenge_visible():
            if headless:
                out.result = "needs_you"
                out.reasons.append("a CAPTCHA challenge appeared; run with a visible browser")
                return None
            out.reasons.append("a CAPTCHA challenge appeared; waiting for you to solve it")
            got = driver.wait_for_user(captcha_wait)
            if got:
                return got
            out.result = "needs_you"
            out.reasons.append("challenge not solved in time")
            return None
        errs = driver.errors()
        if errs:
            out.result = "failed"
            out.reasons.append("the form reported: " + "; ".join(errs[:5]))
            return None
        driver.wait_for_user(1.5)
    out.result = "unconfirmed"
    out.reasons.append("submitted, but the page did not confirm it; check your email/the board")
    return None


def _mark_submitted(
    ctx: AppContext, app_id: int, out: ApplyOutcome, evidence: str, by: str
) -> None:
    from careeros import tracking

    out.result = "submitted"
    out.reasons.append(f"confirmed: {evidence}")
    tracking.set_status(
        ctx, app_id, ApplicationStatus.SUBMITTED, note=f"submitted by {by}; {evidence}"
    )


def history(ctx: AppContext, app_id: int | None = None) -> list[dict[str, object]]:
    sql = "SELECT * FROM apply_attempts"
    params: tuple[object, ...] = ()
    if app_id is not None:
        sql += " WHERE application_id=?"
        params = (app_id,)
    return [dict(r) for r in ctx.db.query(sql + " ORDER BY id DESC", params)]
