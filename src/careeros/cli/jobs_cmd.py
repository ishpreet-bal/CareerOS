"""`careeros jobs ...` (M6/M7): discovery, manual import, analysis, eligibility, matching."""

from __future__ import annotations

from pathlib import Path
from typing import Annotated

import typer

from careeros.cli.common import ConfigDirOpt, fail, load
from careeros.context import open_context
from careeros.core.config import BoardConfig
from careeros.core.errors import CareerOSError
from careeros.discovery.service import add_manual, analyze_job, assess_all, assess_job, discover
from careeros.discovery.sources import make_fetcher
from careeros.domain.models import JobStatus

jobs_app = typer.Typer(no_args_is_help=True, help="Job postings: discover, add, analyze, assess.")


def _parse_board(spec: str) -> BoardConfig:
    try:
        kind, slug, company = spec.split(":", 2)
        return BoardConfig.model_validate({"kind": kind, "slug": slug, "company": company})
    except ValueError as exc:
        raise typer.BadParameter(f"expected kind:slug:Company Name, got {spec!r}") from exc


@jobs_app.command("discover")
def discover_cmd(
    from_dir: Annotated[
        Path | None,
        typer.Option("--from-dir", help="Read saved <kind>-<slug>.json responses (no network)."),
    ] = None,
    board: Annotated[
        list[str] | None,
        typer.Option("--board", help="kind:slug:Company (repeatable); default: config boards."),
    ] = None,
    config_dir: ConfigDirOpt = None,
) -> None:
    """Poll the configured public job boards (network only if discovery.allow_network)."""
    cfg = load(config_dir)
    boards = tuple(_parse_board(b) for b in board) if board else None
    if not boards and not cfg.discovery.boards:
        typer.echo("No boards configured (discovery.boards) and none given with --board.")
        raise typer.Exit(1)
    try:
        with open_context(cfg) as ctx:
            summary = discover(ctx, make_fetcher(cfg.discovery, from_dir), boards)
    except CareerOSError as exc:
        fail(exc)
    typer.echo("\n".join(summary.lines()))


@jobs_app.command("add")
def add_cmd(
    company: Annotated[str, typer.Option(help="Employer name.")],
    title: Annotated[str, typer.Option(help="Job title.")],
    file: Annotated[Path | None, typer.Option("--file", help="Text file with the posting.")] = None,
    text: Annotated[str | None, typer.Option("--text", help="Posting text.")] = None,
    url: Annotated[str | None, typer.Option(help="Posting URL (stored only).")] = None,
    location: Annotated[str | None, typer.Option(help="Location as written.")] = None,
    config_dir: ConfigDirOpt = None,
) -> None:
    """Add one posting you copied from anywhere (no network, nothing scraped)."""
    body = file.read_text(encoding="utf-8") if file else (text or "")
    cfg = load(config_dir)
    try:
        with open_context(cfg) as ctx:
            job, created = add_manual(
                ctx, company=company, title=title, text=body, url=url, location=location
            )
    except CareerOSError as exc:
        fail(exc)
    typer.echo(f"Job {job.id} {'added' if created else 'already known'}: {job.title}")


@jobs_app.command("list")
def list_cmd(
    all_: Annotated[bool, typer.Option("--all", help="Include closed postings.")] = False,
    limit: Annotated[int, typer.Option(help="Maximum rows.")] = 50,
    config_dir: ConfigDirOpt = None,
) -> None:
    """List stored jobs with their latest eligibility verdict and match score."""
    cfg = load(config_dir)
    with open_context(cfg) as ctx:
        profile = ctx.personal.get_profile()
        version = profile.version if profile else None
        jobs = ctx.jobs.list_jobs(status=None if all_ else JobStatus.OPEN, limit=limit)
        if not jobs:
            typer.echo("No jobs. Try `careeros jobs add` or `careeros jobs discover`.")
        for j in jobs:
            assert j.id is not None
            company = ctx.companies.get(j.company_id).name
            elig = ctx.jobs.get_eligibility(j.id, version) if version else None
            score = ctx.db.query_one(
                "SELECT score FROM match_scores WHERE job_id=? AND profile_version=?",
                (j.id, version),
            )
            typer.echo(
                f"[{j.id}] {j.title} - {company} | {j.location_raw or '?'} | "
                f"{j.role_family.value if j.role_family else '?'} | "
                f"{elig.verdict.value if elig else 'not assessed'}"
                + (f" | match {score['score']:.2f}" if score else "")
                + ("" if j.status is JobStatus.OPEN else f" | {j.status.value}")
            )


@jobs_app.command("show")
def show_cmd(job_id: int, config_dir: ConfigDirOpt = None) -> None:
    """Show one job, its analysis and eligibility reasons."""
    cfg = load(config_dir)
    try:
        with open_context(cfg) as ctx:
            j = ctx.jobs.get(job_id)
            typer.echo(f"{j.title} - {ctx.companies.get(j.company_id).name}")
            typer.echo(f"  url: {j.url or '-'}")
            typer.echo(
                f"  location: {j.location_raw or '?'} countries={j.countries} "
                f"remote={j.remote_type.value} term={j.term or '?'}"
            )
            a = ctx.jobs.get_analysis(job_id) or analyze_job(ctx, job_id)
            for k in (
                "required_skills",
                "preferred_skills",
                "degree_requirements",
                "graduation_window",
                "work_auth_requirements",
            ):
                typer.echo(f"  {k}: {a.get(k)}")
            profile = ctx.personal.get_profile()
            if profile:
                e = ctx.jobs.get_eligibility(job_id, profile.version)
                if e:
                    typer.echo(f"  eligibility: {e.verdict.value}")
                    for r in e.reasons:
                        typer.echo(f"    - {r}")
    except CareerOSError as exc:
        fail(exc)


@jobs_app.command("assess")
def assess_cmd(
    job_id: Annotated[int | None, typer.Argument(help="One job; omit for all open jobs.")] = None,
    config_dir: ConfigDirOpt = None,
) -> None:
    """Run the eligibility rules (unknown inputs -> needs_user_confirmation, never a guess)."""
    cfg = load(config_dir)
    try:
        with open_context(cfg) as ctx:
            results = [assess_job(ctx, job_id)[0]] if job_id else assess_all(ctx)
    except CareerOSError as exc:
        fail(exc)
    counts: dict[str, int] = {}
    for a in results:
        counts[a.verdict.value] = counts.get(a.verdict.value, 0) + 1
        if job_id:
            typer.echo(f"Job {a.job_id}: {a.verdict.value}")
            for r in a.reasons:
                typer.echo(f"  - {r}")
    if not job_id:
        typer.echo(", ".join(f"{k}: {v}" for k, v in sorted(counts.items())) or "No open jobs.")


@jobs_app.command("match")
def match_cmd(config_dir: ConfigDirOpt = None) -> None:
    """Score every open job against your profile (deterministic, $0)."""
    from careeros.matching.scorer import match_all

    cfg = load(config_dir)
    try:
        with open_context(cfg) as ctx:
            matches = match_all(ctx)
    except CareerOSError as exc:
        fail(exc)
    typer.echo(f"Scored {len(matches)} open job(s). See `careeros shortlist`.")


@jobs_app.command("research")
def research_cmd(
    job_id: int,
    notes: Annotated[
        str | None, typer.Option(help="Your own notes about the employer (a held source).")
    ] = None,
    force: Annotated[bool, typer.Option("--force", help="Ignore cached research.")] = False,
    config_dir: ConfigDirOpt = None,
) -> None:
    """Research a job's employer from the posting (cached; mock models unless approved)."""
    from careeros.research.service import research_company

    cfg = load(config_dir)
    try:
        with open_context(cfg) as ctx:
            job = ctx.jobs.get(job_id)
            r = research_company(ctx, job.company_id, job_id=job_id, notes=notes, force=force)
    except CareerOSError as exc:
        fail(exc)
    if r.status != "done":
        typer.echo(f"Research not finished: {r.status} (objective {r.objective_id}).")
        raise typer.Exit(1)
    typer.echo(("CACHED " if r.cached else "") + f"research (expires {r.expires_at}):")
    typer.echo(f"  {r.summary}")
    for t in r.talking_points:
        typer.echo(f"  - {t}")
    for f in r.verified_facts:
        typer.echo(f"  verified: {f['text']}")
    for u in r.unverified:
        typer.echo(f"  unverified: {u}")


apply_app = typer.Typer(
    no_args_is_help=True,
    help="Prepare packages; fill, review, approve and submit applications (ADR 0012).",
)


@apply_app.command("prepare")
def prepare_cmd(
    job_id: int,
    deterministic: Annotated[
        bool,
        typer.Option("--deterministic", help="No models at all: facts verbatim + templates."),
    ] = False,
    config_dir: ConfigDirOpt = None,
) -> None:
    """Draft a tailored resume, cover letter and answers for one job, fact-checked."""
    from careeros.documents.service import prepare_deterministic, prepare_with_models

    cfg = load(config_dir)
    try:
        with open_context(cfg) as ctx:
            pkg = (prepare_deterministic if deterministic else prepare_with_models)(ctx, job_id)
    except CareerOSError as exc:
        fail(exc)
    typer.echo(
        f"Package for job {pkg.job_id} ({pkg.method}); application {pkg.application_id}"
        " is ready for YOUR review."
    )
    typer.echo(f"  unsupported claims: {pkg.unsupported_claims}")
    if pkg.style_distance is not None:
        typer.echo(f"  cover-letter style distance: {pkg.style_distance} (lower = more like you)")
    typer.echo(f"  files: {pkg.export_dir}")


@apply_app.command("check")
def check_cmd(
    text_file: Path,
    job: Annotated[int | None, typer.Option(help="Job id, to check against its posting.")] = None,
    kind: Annotated[str, typer.Option(help="letter | answer | bullets")] = "letter",
    config_dir: ConfigDirOpt = None,
) -> None:
    """Run the writing check (and ATS keyword coverage with --job) on any text you wrote."""
    from careeros.discovery.service import analyze_job
    from careeros.documents.keywords import coverage, posting_terms
    from careeros.quality.human_style import check_text

    cfg = load(config_dir)
    text = text_file.read_text(encoding="utf-8")
    with open_context(cfg) as ctx:
        style = ctx.personal.latest_style_profile()
        company, terms = None, []
        if job is not None:
            j = ctx.jobs.get(job)
            company = ctx.companies.get(j.company_id).name
            terms = posting_terms(ctx.jobs.get_analysis(job) or analyze_job(ctx, job), j.title)
            cov = coverage(terms, text, ctx.personal.list_facts(), ctx.personal.list_skills())
            typer.echo("\n".join(cov.lines()))
        r = check_text(text, kind=kind, company=company, posting_terms=terms,
                       style_profile=style.features if style else None)  # fmt: skip
    typer.echo(f"Writing check: {r.score}/100 {'PASS' if r.passed else 'NEEDS WORK'}")
    for i in r.issues:
        typer.echo(f"- {i}")


@apply_app.command("batch")
def batch_cmd(
    top: Annotated[int, typer.Option(help="How many shortlisted jobs to prepare.")] = 10,
    deterministic: Annotated[
        bool, typer.Option("--deterministic", help="No models at all ($0).")
    ] = False,
    eligible_only: Annotated[
        bool, typer.Option("--eligible-only", help="Skip jobs needing your confirmation.")
    ] = False,
    config_dir: ConfigDirOpt = None,
) -> None:
    """Prepare packages for the top shortlisted jobs that do not have one yet."""
    from careeros.documents.service import prepare_deterministic, prepare_with_models
    from careeros.matching.shortlist import shortlist

    cfg = load(config_dir)
    done = 0
    with open_context(cfg) as ctx:
        for row in shortlist(ctx, top=10_000):
            if done >= top:
                break
            if row.application_status not in (None, "shortlisted"):
                continue
            if eligible_only and row.verdict != "eligible":
                continue
            try:
                pkg = (prepare_deterministic if deterministic else prepare_with_models)(
                    ctx, row.job_id
                )
            except CareerOSError as exc:
                typer.echo(f"#{row.job_id} {row.title} - {row.company}: SKIPPED ({exc})")
                if "API_KEY" in str(exc) or "approval" in str(exc).lower():
                    raise typer.Exit(1) from exc
                continue
            done += 1
            style = pkg.letter_style
            typer.echo(
                f"#{row.job_id} {row.title} - {row.company}: keywords "
                f"{pkg.keywords.ratio if pkg.keywords else 0:.0%}, letter "
                f"{style.score if style else '-'}/100, resume pages {pkg.resume_pages}"
            )
    typer.echo(f"Prepared {done} package(s). Review them before submitting anything.")


@jobs_app.command("reanalyze")
def reanalyze_cmd(config_dir: ConfigDirOpt = None) -> None:
    """Re-run the deterministic analysis on every open job (after rule updates)."""
    cfg = load(config_dir)
    with open_context(cfg) as ctx:
        jobs = ctx.jobs.list_jobs(status=JobStatus.OPEN)
        for j in jobs:
            if j.id is not None:
                analyze_job(ctx, j.id)
    typer.echo(f"Re-analyzed {len(jobs)} open job(s).")


@apply_app.command("detect")
def detect_cmd(
    paths: Annotated[list[Path], typer.Argument(help="Text/Markdown files, or export dirs.")],
) -> None:
    """Score cover letters/answers with local open-source AI-text detectors (optional)."""
    from careeros.quality.detectors import Detectors, available

    if not available():
        typer.echo("Detectors not installed. See src/careeros/quality/detectors.py.")
        raise typer.Exit(1)
    files: list[Path] = []
    for p in paths:
        files += (
            sorted(p.glob("cover_letter.md")) + sorted(p.glob("answers.md")) if p.is_dir() else [p]
        )
    det = Detectors()
    for f in files:
        scores = det.score(f.read_text(encoding="utf-8"))
        typer.echo(f"{f}: " + ", ".join(f"{s.detector} {s.p_ai:.2f}" for s in scores))
    typer.echo("P(AI) from open-source detectors; noisy, and they also flag human writing.")


@apply_app.command("audit")
def audit_cmd(config_dir: ConfigDirOpt = None) -> None:
    """Grade every prepared package against the current playbook (consistency check)."""
    import json

    from careeros.documents.playbook import PLAYBOOK_VERSION, grade_letter
    from careeros.tracking.dashboard import application_records

    cfg = load(config_dir)
    rows = 0
    failing = 0
    with open_context(cfg) as ctx:
        for r in application_records(ctx):
            folder = r["folder"]
            if folder is None or not (folder / "cover_letter.md").exists():
                continue
            rows += 1
            letter = (folder / "cover_letter.md").read_text(encoding="utf-8")
            meta = (
                json.loads((folder / "meta.json").read_text())
                if (folder / "meta.json").exists()
                else {}
            )
            terms = list(meta.get("keywords_matched", []))
            terms += [w for w in r["title"].split() if len(w) > 3]
            g = grade_letter(letter, company=r["company"], posting_terms=terms)
            ok = g.passed and meta.get("resume_pages") in (1, None)
            failing += not ok
            typer.echo(
                f"{'OK  ' if ok else 'FIX '} #{r['job_id']} {r['title'][:44]}"
                f" - {r['company'][:18]}: "
                f"letter {g.score}/100 ({g.metrics.get('words')} words), resume "
                f"{meta.get('resume_playbook', '-')}/100, {meta.get('resume_pages', '?')} page"
                + ("" if g.passed else f" | {g.feedback(2)}")
            )
    typer.echo(f"{rows} package(s) audited against {PLAYBOOK_VERSION}; {failing} need work.")


# --------------------------------------------------------------------------- applying


@apply_app.command("fill")
def fill_cmd(
    job_ids: Annotated[list[int] | None, typer.Argument(help="Jobs (default: next batch).")] = None,
    limit: Annotated[int | None, typer.Option(help="Batch size (default: config).")] = None,
    config_dir: ConfigDirOpt = None,
) -> None:
    """Read each job's application form and answer every question; writes a review page.
    Nothing is sent: approve the batch, then `careeros apply submit`."""
    from careeros.apply import batch as B
    from careeros.documents.service import prepare_deterministic, prepare_with_models

    cfg = load(config_dir)
    if not cfg.apply.allow_network:
        fail(CareerOSError("Reading application forms is off: set apply.allow_network: true."))
    try:
        with open_context(cfg) as ctx:
            ids = job_ids or B.candidates(ctx, limit or cfg.apply.batch_size)
            if not ids:
                fail(CareerOSError("No prepared packages on Greenhouse/Ashby/Lever to fill."))
            real = cfg.execution.mode == "real"

            def prepare(jid: int) -> None:
                if real:
                    try:
                        prepare_with_models(ctx, jid)
                        return
                    except CareerOSError as exc:
                        typer.echo(f"  #{jid}: model drafting unavailable ({str(exc)[:80]}...);"
                                   " using the no-model draft.")  # fmt: skip
                prepare_deterministic(ctx, jid)

            batch = B.fill(ctx, ids, prepare=prepare)
            _print_batch(batch, B.batch_dir(ctx, batch.id))
    except CareerOSError as exc:
        fail(exc)


def _print_batch(batch: object, folder: Path) -> None:
    from careeros.apply.batch import Batch

    assert isinstance(batch, Batch)
    for i in batch.items:
        typer.echo(f"  {i.state:<13} #{i.job_id} {i.title[:50]} - {i.company[:24]}"
                   + (f"  ({i.note})" if i.note else ""))  # fmt: skip
        for a in i.missing():
            opts = f"  [{' / '.join(a.options[:6])}]" if a.options else ""
            typer.echo(f"      ? {a.label[:90]}{opts}")
    typer.echo(f"Review page: {folder / 'review.html'}")
    typer.echo(f"Batch: {batch.id}")


@apply_app.command("answer")
def answer_cmd(
    question: Annotated[str, typer.Argument(help="The question, as shown (or part of it).")],
    answer: Annotated[str, typer.Argument(help="Your answer (yes/no, an option, or text).")],
    batch_id: Annotated[str | None, typer.Option("--batch")] = None,
    config_dir: ConfigDirOpt = None,
) -> None:
    """Answer a question CareerOS couldn't; it is remembered for every later form."""
    from careeros.apply import batch as B

    cfg = load(config_dir)
    try:
        with open_context(cfg) as ctx:
            batch = B.load(ctx, batch_id)
            asked = {a.label for i in batch.items for a in i.missing()}
            matches = [q for q in asked if question.lower() in q.lower()] or [question]
            for q in matches:
                B.remember(ctx, q, answer)
            batch = B.refresh(ctx, batch)
            typer.echo(f"Saved for {len(matches)} question(s).")
            _print_batch(batch, B.batch_dir(ctx, batch.id))
    except CareerOSError as exc:
        fail(exc)


@apply_app.command("approve")
def approve_cmd(
    batch_id: Annotated[str | None, typer.Argument()] = None,
    skip: Annotated[list[int] | None, typer.Option(help="Job ids to leave out.")] = None,
    config_dir: ConfigDirOpt = None,
) -> None:
    """Approve the batch as shown on its review page (binds to the exact answers)."""
    from careeros.apply import batch as B

    cfg = load(config_dir)
    try:
        with open_context(cfg) as ctx:
            batch = B.refresh(ctx, B.load(ctx, batch_id))
            done = B.approve(ctx, batch, skip=skip or [])
            waiting = [i for i in batch.items if i.state == B.NEEDS_YOU]
            typer.echo(f"Approved {len(done)} application(s) in {batch.id}.")
            if waiting:
                typer.echo(f"{len(waiting)} still need your answers (not approved).")
            typer.echo("Send them with: careeros apply submit")
    except CareerOSError as exc:
        fail(exc)


@apply_app.command("submit")
def submit_cmd(
    batch_id: Annotated[str | None, typer.Argument()] = None,
    dry_run: Annotated[
        bool, typer.Option("--dry-run", help="Fill each form and screenshot it; never send.")
    ] = False,
    job: Annotated[list[int] | None, typer.Option(help="Only these job ids.")] = None,
    config_dir: ConfigDirOpt = None,
) -> None:
    """Send the approved applications in a batch (or fill them only, with --dry-run)."""
    from careeros.apply import batch as B

    cfg = load(config_dir)
    try:
        with open_context(cfg) as ctx:
            batch = B.load(ctx, batch_id)
            results = B.submit(ctx, batch, dry_run=dry_run, only=job or None)
            if not results:
                typer.echo("Nothing approved to send. Run `careeros apply approve` first.")
            for item, detail in results:
                typer.echo(f"  {item.state:<13} #{item.job_id} {item.title[:50]}: {detail}")
            typer.echo(f"Evidence and review page: {B.batch_dir(ctx, batch.id)}")
    except CareerOSError as exc:
        fail(exc)
