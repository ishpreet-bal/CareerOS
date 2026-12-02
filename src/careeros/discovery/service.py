"""Discovery pipeline (M6): fetch -> parse -> filter -> normalize -> dedupe/store, plus
manual import, analysis and eligibility over stored jobs. Deterministic, $0."""

from __future__ import annotations

from dataclasses import dataclass, field

from careeros.context import AppContext
from careeros.core.config import BoardConfig
from careeros.core.errors import CareerOSError
from careeros.discovery.analysis import analyze
from careeros.discovery.eligibility import Candidate, RuleResult, assess
from careeros.discovery.normalize import (
    RawPosting,
    countries_from_location,
    is_internship,
    remote_type,
    role_family,
    term_from,
)
from careeros.discovery.sources import PARSERS, Fetcher, SourceError, parse_simplify
from careeros.domain.models import Company, EligibilityAssessment, Job, JobStatus


@dataclass
class BoardResult:
    board: str
    fetched: int = 0
    kept: int = 0
    new: int = 0
    closed: int = 0
    error: str | None = None


@dataclass
class DiscoverySummary:
    boards: list[BoardResult] = field(default_factory=list)
    new_job_ids: list[int] = field(default_factory=list)

    def lines(self) -> list[str]:
        out = []
        for b in self.boards:
            if b.error:
                out.append(f"{b.board}: ERROR {b.error}")
            else:
                out.append(
                    f"{b.board}: {b.fetched} postings, {b.kept} kept, {b.new} new, "
                    f"{b.closed} closed"
                )
        out.append(f"New jobs: {len(self.new_job_ids)}")
        return out


def to_job(ctx: AppContext, p: RawPosting, source_id: int | None) -> Job:
    company = ctx.companies.get_or_create(Company(name=p.company, ats_type=p.source))
    assert company.id is not None
    countries = sorted(set(countries_from_location(p.location)) | set(p.extra_countries))
    return Job(
        company_id=company.id,
        source_id=source_id,
        external_id=p.external_id,
        url=p.url,
        title=p.title,
        role_family=role_family(p.title, p.description),
        location_raw=p.location,
        countries=[c.upper() for c in countries if len(c) == 2],
        remote_type=remote_type(p.workplace, p.location),
        employment_type=p.employment_type,
        term=term_from(p.title, p.description),
        posted_at=p.posted_at,
        description_raw=p.description or None,
    )


def store_postings(
    ctx: AppContext, postings: list[RawPosting], source_id: int | None
) -> tuple[int, list[int]]:
    kept, new_ids = 0, []
    profile = ctx.personal.get_profile()
    raw_excluded = profile.preferences.get("exclude_companies") if profile else None
    excluded = {str(c).lower() for c in raw_excluded or []}
    for p in postings:
        if ctx.config.discovery.internships_only and not is_internship(p.title, p.employment_type):
            continue
        if p.company.lower() in excluded:
            continue
        kept += 1
        job, created = ctx.jobs.upsert(to_job(ctx, p, source_id))
        if created and job.id is not None:
            new_ids.append(job.id)
            analyze_job(ctx, job.id)
    return kept, new_ids


def discover(
    ctx: AppContext, fetcher: Fetcher, boards: tuple[BoardConfig, ...] | None = None
) -> DiscoverySummary:
    summary = DiscoverySummary()
    for board in boards if boards is not None else ctx.config.discovery.boards:
        if not board.enabled:
            continue
        res = BoardResult(board=f"{board.kind}/{board.slug}")
        summary.boards.append(res)
        sid = ctx.jobs.source_id(board.kind, {"slug": board.slug, "company": board.company})
        try:
            payload = fetcher.get_json(board)
            if board.kind == "simplify":
                dc = ctx.config.discovery
                postings = parse_simplify(
                    payload,
                    board.company,
                    categories=dc.aggregate_categories,
                    countries=tuple(
                        dc.aggregate_countries
                        if dc.aggregate_countries is not None
                        else ctx.config.eligibility.target_countries
                    ),
                )
            else:
                postings = PARSERS[board.kind](payload, board.company)
        except SourceError as exc:
            res.error = str(exc)
            ctx.jobs.mark_polled(sid, f"error: {exc}")
            if "disabled" in str(exc):
                break  # the same for every board
            continue
        res.fetched = len(postings)
        res.kept, new = store_postings(ctx, postings, sid)
        res.new = len(new)
        summary.new_job_ids += new
        # Closed = no longer listed at all (independent of the internship filter).
        res.closed = ctx.jobs.close_missing(sid, {p.external_id for p in postings})
        ctx.jobs.mark_polled(sid, f"ok: {res.fetched} postings")
    return summary


def add_manual(
    ctx: AppContext,
    *,
    company: str,
    title: str,
    text: str,
    url: str | None = None,
    location: str | None = None,
) -> tuple[Job, bool]:
    """Import one posting you pasted or saved (no network). Not filtered."""
    if not text.strip():
        raise CareerOSError("The posting text is empty.")
    sid = ctx.jobs.source_id("manual", {})
    posting = RawPosting(
        source="manual",
        external_id=url or f"manual:{company}:{title}:{location}",
        title=title,
        company=company,
        url=url,
        location=location,
        description=text.strip(),
    )
    job, created = ctx.jobs.upsert(to_job(ctx, posting, sid))
    assert job.id is not None
    analyze_job(ctx, job.id)
    return job, created


def analyze_job(ctx: AppContext, job_id: int) -> dict[str, object]:
    job = ctx.jobs.get(job_id)
    a = analyze(job.title, job.description_raw or "").as_dict()
    ctx.jobs.save_analysis(job_id, a)
    return a


def candidate(ctx: AppContext) -> Candidate:
    profile = ctx.personal.get_profile()
    if profile is None or profile.id is None:
        raise CareerOSError("No profile: run `careeros profile import <file>` first.")
    auths = {a.country: a for a in ctx.personal.list_work_authorizations(profile.id)}
    return Candidate(profile=profile, auth=auths)


def assess_job(
    ctx: AppContext, job_id: int, cand: Candidate | None = None
) -> tuple[EligibilityAssessment, list[RuleResult]]:
    cand = cand or candidate(ctx)
    job = ctx.jobs.get(job_id)
    analysis = ctx.jobs.get_analysis(job_id) or analyze_job(ctx, job_id)
    a, results = assess(job, analysis, cand, ctx.config)
    return ctx.jobs.save_eligibility(a), results


def assess_all(ctx: AppContext) -> list[EligibilityAssessment]:
    cand = candidate(ctx)
    return [
        assess_job(ctx, j.id, cand)[0]
        for j in ctx.jobs.list_jobs(status=JobStatus.OPEN)
        if j.id is not None
    ]
