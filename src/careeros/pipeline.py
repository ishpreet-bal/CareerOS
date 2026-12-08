"""End-to-end pipeline (M9): sources -> analysis -> eligibility -> match -> shortlist ->
review-ready packages and outreach drafts. Deterministic and $0. Submitting and sending
are separate, opt-in steps (apply/, mail/, autopilot; ADR 0010)."""

from __future__ import annotations

from dataclasses import dataclass, field

from careeros.context import AppContext
from careeros.core.clock import utc_now_iso
from careeros.core.db import to_json
from careeros.documents.package import PackageResult, prepare
from careeros.jobs import analysis as job_analysis
from careeros.jobs.eligibility import assess_and_save
from careeros.jobs.normalize import IngestSummary, ingest
from careeros.jobs.sources import Fetcher, RawPosting
from careeros.matching import ShortlistRow, fact_text, save, score, shortlist
from careeros.text import TfIdf


@dataclass
class PipelineResult:
    ingested: list[IngestSummary] = field(default_factory=list)
    scored: int = 0
    shortlist: list[ShortlistRow] = field(default_factory=list)
    packages: list[PackageResult] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)


def _source_id(ctx: AppContext, kind: str, slug: str) -> int:
    row = ctx.db.query_one(
        "SELECT id FROM job_sources WHERE kind=? AND json_extract(config,'$.slug')=?",
        (kind, slug),
    )
    if row is not None:
        return int(row["id"])
    with ctx.db.transaction() as c:
        cur = c.execute(
            "INSERT INTO job_sources (kind, config) VALUES (?,?)", (kind, to_json({"slug": slug}))
        )
    assert cur.lastrowid is not None
    return cur.lastrowid


def fetch_boards(ctx: AppContext, fetcher: Fetcher | None = None) -> list[IngestSummary]:
    fetcher = fetcher or Fetcher(ctx.config.sources)
    out = []
    for board in ctx.config.sources.boards:
        postings = fetcher.fetch_board(board)
        sid = _source_id(ctx, board.kind, board.slug)
        out.append(ingest(ctx, postings, source_id=sid))
        with ctx.db.transaction() as c:
            c.execute(
                "UPDATE job_sources SET last_polled_at=?, last_status=? WHERE id=?",
                (utc_now_iso(), f"ok: {len(postings)} postings", sid),
            )
    return out


def score_all(ctx: AppContext) -> int:
    profile = ctx.personal.get_profile()
    if profile is None:
        return 0
    facts = ctx.personal.list_facts()
    jobs = [
        ctx.jobs.get(int(r["id"]))
        for r in ctx.db.query("SELECT id FROM jobs WHERE status='open' ORDER BY id")
    ]
    tfidf = TfIdf([*(j.description_raw or "" for j in jobs), *(fact_text(f) for f in facts)])
    for job in jobs:
        a = job_analysis.analyze(ctx, job)
        assess_and_save(ctx, job, a)
        save(ctx, score(ctx, job, a, facts, tfidf), profile.version)
    return len(jobs)


def run(
    ctx: AppContext,
    *,
    postings: list[RawPosting] | None = None,
    fetch: bool = False,
    top: int | None = None,
    fetcher: Fetcher | None = None,
) -> PipelineResult:
    res = PipelineResult()
    if postings:
        res.ingested.append(ingest(ctx, postings))
    if fetch:
        res.ingested += fetch_boards(ctx, fetcher)
    res.scored = score_all(ctx)
    res.shortlist = shortlist(ctx, limit=top or ctx.config.search.shortlist_size)
    for row in res.shortlist:
        if row.application_id is not None:
            app = ctx.personal.get_application(row.application_id)
            if app.status.value not in ("shortlisted", "preparing"):
                continue  # already reviewed or submitted: leave it alone
        try:
            res.packages.append(prepare(ctx, row.job_id))
        except ValueError as exc:
            res.errors.append(f"job {row.job_id}: {exc}")
    return res
