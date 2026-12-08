"""CLI for the application workflow: profile, jobs, shortlist, prepare, apps, outreach,
bridge, eval (M4-M9), and the automation the user turns on (ADR 0010): apply, answers,
autopilot, mail."""

from __future__ import annotations

import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Annotated, Any

import typer
import yaml

from careeros import bridge as bridge_mod
from careeros import evaluation, pipeline, research, tracking
from careeros.context import AppContext, open_context
from careeros.core.config import AppConfig, load_config
from careeros.core.errors import CareerOSError
from careeros.documents.package import prepare as prepare_package
from careeros.domain.models import ApplicationStatus
from careeros.jobs import analysis as job_analysis
from careeros.jobs.eligibility import assess_and_save
from careeros.jobs.normalize import IngestSummary, ingest
from careeros.jobs.sources import RawPosting, SourceError, parse_board, parse_manual
from careeros.matching import shortlist as shortlist_rows
from careeros.profile import importer
from careeros.storage.location import find_git_root

ConfigDirOpt = Annotated[
    Path | None, typer.Option("--config-dir", help="Directory containing careeros YAML files.")
]

profile_app = typer.Typer(no_args_is_help=True, help="Your profile: import, validate, show.")
jobs_app = typer.Typer(no_args_is_help=True, help="Job postings: add, import, fetch, list.")
apps_app = typer.Typer(no_args_is_help=True, help="Track applications.")
outreach_app = typer.Typer(no_args_is_help=True, help="Outreach drafts, contacts, follow-ups.")
answers_app = typer.Typer(
    no_args_is_help=True, help="Your answers to application-form questions (reused)."
)
autopilot_app = typer.Typer(
    no_args_is_help=True, help="Run the whole process: find, prepare, apply, email, follow up."
)
mail_app = typer.Typer(no_args_is_help=True, help="Your mailbox connection (SMTP/IMAP).")
bridge_app = typer.Typer(
    no_args_is_help=True, help="Optional $0 manual AI bridge: export a prompt, import a reply."
)


def _fail(msg: str, code: int = 1) -> typer.Exit:
    typer.secho(msg, fg=typer.colors.RED, err=True)
    return typer.Exit(code)


@contextmanager
def _ctx(config_dir: Path | None) -> Iterator[AppContext]:
    try:
        cfg: AppConfig = load_config(config_dir)
        with open_context(cfg) as ctx:
            yield ctx
    except (CareerOSError, ValueError, OSError) as exc:
        raise _fail(str(exc)) from exc


def _ingest_report(s: IngestSummary) -> str:
    why = ", ".join(f"{k}: {v}" for k, v in (s.reasons or {}).items())
    return (
        f"{s.seen} seen, {s.created} new, {s.duplicates} already known, "
        f"{s.filtered} filtered" + (f" ({why})" if why else "")
    )


# ====================================================================== profile
@profile_app.command("template")
def profile_template(path: Path) -> None:
    """Write a profile template to PATH (keep it outside any git repository)."""
    if find_git_root(path.resolve().parent) is not None:
        raise _fail(f"{path} is inside a git repository; choose a location outside it.", 2)
    if path.exists():
        raise _fail(f"{path} already exists.", 2)
    path.write_text(importer.TEMPLATE, encoding="utf-8")
    typer.echo(f"Template written to {path}. Fill it in, then: careeros profile validate {path}")


@profile_app.command("validate")
def profile_validate(path: Path) -> None:
    """Check a profile file without importing it."""
    try:
        parsed = importer.parse_file(path)
    except (CareerOSError, OSError, yaml.YAMLError) as exc:
        raise _fail(str(exc)) from exc
    v = importer.validate(parsed, source=path.resolve())
    for w in v.warnings:
        typer.secho(f"warning: {w}", fg=typer.colors.YELLOW)
    for e in v.errors:
        typer.secho(f"error: {e}", fg=typer.colors.RED)
    if not v.ok:
        raise typer.Exit(1)
    typer.echo("Profile OK.")


@profile_app.command("import")
def profile_import(path: Path, config_dir: ConfigDirOpt = None) -> None:
    """Import (or re-import) your profile into the database in your data directory."""
    with _ctx(config_dir) as ctx:
        s = importer.import_profile(ctx, path)
        for w in s.warnings:
            typer.secho(f"warning: {w}", fg=typer.colors.YELLOW)
        typer.echo(
            f"Imported profile v{s.profile_version}: {s.facts} facts, {s.skills} skills, "
            f"{s.samples} writing sample(s)."
        )
        auth = ", ".join(f"{k}={v}" for k, v in s.work_authorization.items()) or "none stated"
        typer.echo(f"Work authorization (as you stated it): {auth}")


@profile_app.command("show")
def profile_show(config_dir: ConfigDirOpt = None) -> None:
    """Show your profile facts (with the ids drafts cite) and style profile."""
    with _ctx(config_dir) as ctx:
        p = ctx.personal.get_profile()
        if p is None:
            raise _fail("No profile. Run: careeros profile template <file>, then import it.")
        assert p.id is not None
        typer.echo(f"{p.full_name} <{p.email or 'no email'}>  v{p.version}")
        typer.echo(
            f"Education: {p.education_level or 'unknown'}; graduating "
            f"{p.graduation_date or 'unknown'}"
        )
        for a in ctx.personal.list_work_authorizations(p.id):
            typer.echo(f"Work authorization {a.country}: {a.status.value}")
        for f in ctx.personal.list_facts():
            typer.echo(f"  F{f.id} [{f.category.value}] {f.title}: {f.description}")
        typer.echo("Skills: " + ", ".join(s.name for s in ctx.personal.list_skills()))
        style = importer.latest_style(ctx)
        if style:
            typer.echo(
                f"Style: {style['sentence_len_mean']:.1f} words/sentence, "
                f"{style['words']} words of samples"
            )
        else:
            typer.echo("Style: no writing samples")


# ====================================================================== jobs
@jobs_app.command("add")
def jobs_add(
    company: Annotated[str, typer.Option()],
    title: Annotated[str, typer.Option()],
    description_file: Annotated[
        Path, typer.Option("--description-file", help="Posting text you copied ('-' = stdin).")
    ],
    url: Annotated[str | None, typer.Option()] = None,
    location: Annotated[str | None, typer.Option()] = None,
    deadline: Annotated[str | None, typer.Option(help="YYYY-MM-DD")] = None,
    keep_filtered: Annotated[bool, typer.Option("--keep-filtered")] = False,
    config_dir: ConfigDirOpt = None,
) -> None:
    """Add one posting you found yourself (pasted text; nothing is fetched)."""
    text = sys.stdin.read() if str(description_file) == "-" else description_file.read_text()
    item = {
        "company": company,
        "title": title,
        "description": text,
        "url": url,
        "location": location,
        "deadline": deadline,
    }
    with _ctx(config_dir) as ctx:
        s = ingest(ctx, parse_manual([item]), keep_filtered=keep_filtered)
        typer.echo(_ingest_report(s) + (f"; job id {s.job_ids[0]}" if s.job_ids else ""))


@jobs_app.command("import")
def jobs_import(
    path: Path,
    board: Annotated[
        str | None,
        typer.Option(help="If PATH is a saved board response: greenhouse, lever or ashby."),
    ] = None,
    company: Annotated[str | None, typer.Option(help="Company name (with --board).")] = None,
    keep_filtered: Annotated[bool, typer.Option("--keep-filtered")] = False,
    config_dir: ConfigDirOpt = None,
) -> None:
    """Import postings from a YAML/JSON file (a list of {company, title, description, ...})
    or from a board's JSON you saved yourself (--board, --company)."""
    try:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
        postings: list[RawPosting] = (
            parse_board(board, data, company or "") if board else parse_manual(data)
        )
    except (SourceError, OSError, yaml.YAMLError) as exc:
        raise _fail(str(exc)) from exc
    if board and not company:
        raise _fail("--company is required with --board", 2)
    with _ctx(config_dir) as ctx:
        typer.echo(_ingest_report(ingest(ctx, postings, keep_filtered=keep_filtered)))


@jobs_app.command("fetch")
def jobs_fetch(config_dir: ConfigDirOpt = None) -> None:
    """Fetch the configured public boards (only if live fetching has been enabled)."""
    with _ctx(config_dir) as ctx:
        for s in pipeline.fetch_boards(ctx):
            typer.echo(_ingest_report(s))


@jobs_app.command("list")
def jobs_list(config_dir: ConfigDirOpt = None) -> None:
    """List stored postings."""
    with _ctx(config_dir) as ctx:
        for r in ctx.db.query(
            "SELECT j.id, j.title, j.location_raw, j.role_family, c.name FROM jobs j"
            " JOIN companies c ON c.id=j.company_id ORDER BY j.id"
        ):
            typer.echo(
                f"{r['id']:>4}  {r['name']} — {r['title']}  [{r['role_family']}] "
                f"{r['location_raw'] or ''}"
            )


@jobs_app.command("show")
def jobs_show(job_id: int, config_dir: ConfigDirOpt = None) -> None:
    """Show a posting's analysis and eligibility (with reasons)."""
    with _ctx(config_dir) as ctx:
        job = ctx.jobs.get(job_id)
        a = job_analysis.analyze(ctx, job)
        e = assess_and_save(ctx, job, a)
        typer.echo(f"{job.title} — {ctx.companies.get(job.company_id).name}")
        typer.echo(
            f"  {job.location_raw or 'location?'} {job.countries} {job.remote_type.value}"
            f" term={job.term or '?'} url={job.url or '-'}"
        )
        typer.echo(f"  required: {', '.join(a.required_skills) or '-'}")
        typer.echo(f"  preferred: {', '.join(a.preferred_skills) or '-'}")
        typer.echo(f"  eligibility: {e.verdict.value}")
        for r in e.reasons + e.blocking_criteria:
            typer.echo(f"    - {r}")
        if e.unknown_inputs:
            typer.echo(f"    needs your confirmation: {', '.join(e.unknown_inputs)}")


# ====================================================================== research / shortlist
def research_cmd(
    company: str,
    note: Annotated[str | None, typer.Option(help="A fact you found about the company.")] = None,
    source: Annotated[str | None, typer.Option(help="Where you found it (URL).")] = None,
    refresh: Annotated[bool, typer.Option("--refresh")] = False,
    config_dir: ConfigDirOpt = None,
) -> None:
    """Show (cached) research on a company, or add a note you found (with its source)."""
    with _ctx(config_dir) as ctx:
        row = ctx.db.query_one("SELECT id FROM companies WHERE name=?", (company,))
        if row is None:
            raise _fail(f"Unknown company {company!r}")
        if note:
            research.add_note(ctx, int(row["id"]), note, source or "")
            typer.echo("Note recorded.")
        b = research.research(ctx, int(row["id"]), refresh=refresh)
        typer.echo(
            f"{company}: {len(b.facts)} fact(s){' (cached, $0)' if b.cached else ''}; "
            f"refresh after {b.expires_at[:10]}"
        )
        for f in b.facts:
            typer.echo(f"  - {f['text']}  [{f['source_ref']}]")


def shortlist_cmd(
    top: Annotated[int | None, typer.Option()] = None,
    all_: Annotated[bool, typer.Option("--all", help="Include ineligible jobs.")] = False,
    config_dir: ConfigDirOpt = None,
) -> None:
    """Score every open job against your profile and print the ranked shortlist."""
    with _ctx(config_dir) as ctx:
        if ctx.personal.get_profile() is None:
            raise _fail("Import your profile first: careeros profile import <file>")
        pipeline.score_all(ctx)
        rows = shortlist_rows(
            ctx, limit=top or ctx.config.search.shortlist_size, include_ineligible=all_
        )
        if not rows:
            typer.echo("No matching jobs. Add some: careeros jobs add / jobs import")
        for i, r in enumerate(rows, 1):
            flag = f" — confirm: {', '.join(r.unknown_inputs)}" if r.unknown_inputs else ""
            typer.echo(
                f"{i:>2}. [{r.score:.2f}] job {r.job_id} {r.company} — {r.title} "
                f"({r.verdict}){flag}\n      {r.rationale}"
            )


def prepare_cmd(job_id: int, config_dir: ConfigDirOpt = None) -> None:
    """Prepare a review-ready package (resume, cover letter, answers, outreach drafts)."""
    with _ctx(config_dir) as ctx:
        r = prepare_package(ctx, job_id)
        typer.echo(f"Application {r.application_id}: {r.status} (eligibility {r.eligibility})")
        typer.echo(f"  unsupported statements: {r.unsupported}; markers to fill: {r.placeholders}")
        typer.echo(f"  files: {r.directory}  (start with checklist.md)")


def pipeline_cmd(
    postings: Annotated[Path | None, typer.Option(help="YAML/JSON postings to add first.")] = None,
    fetch: Annotated[
        bool, typer.Option("--fetch", help="Fetch configured boards (if enabled).")
    ] = False,
    top: Annotated[int | None, typer.Option()] = None,
    config_dir: ConfigDirOpt = None,
) -> None:
    """Run everything: add/fetch postings, score, shortlist, prepare packages."""
    raw = None
    if postings is not None:
        try:
            raw = parse_manual(yaml.safe_load(postings.read_text(encoding="utf-8")))
        except (SourceError, OSError, yaml.YAMLError) as exc:
            raise _fail(str(exc)) from exc
    with _ctx(config_dir) as ctx:
        if ctx.personal.get_profile() is None:
            raise _fail("Import your profile first: careeros profile import <file>")
        res = pipeline.run(ctx, postings=raw, fetch=fetch, top=top)
        for s in res.ingested:
            typer.echo("Postings: " + _ingest_report(s))
        typer.echo(f"Scored {res.scored} job(s); shortlist {len(res.shortlist)}.")
        for p in res.packages:
            typer.echo(
                f"  application {p.application_id}: {p.status}, {p.unsupported} "
                f"unsupported, {p.placeholders} to fill -> {p.directory}"
            )
        for e in res.errors:
            typer.secho(f"  {e}", fg=typer.colors.YELLOW)
        typer.echo(
            "Next: review each checklist.md, then `careeros apply <application id>` (fills "
            "the form for you), or run everything with `careeros autopilot run`."
        )


# ====================================================================== apps
@apps_app.command("list")
def apps_list(config_dir: ConfigDirOpt = None) -> None:
    with _ctx(config_dir) as ctx:
        for r in ctx.db.query(
            "SELECT a.id, a.status, a.deadline, j.title, c.name FROM applications a"
            " JOIN jobs j ON j.id=a.job_id JOIN companies c ON c.id=j.company_id ORDER BY a.id"
        ):
            typer.echo(
                f"{r['id']:>4} [{r['status']}] {r['name']} — {r['title']}"
                + (f"  deadline {r['deadline']}" if r["deadline"] else "")
            )


@apps_app.command("show")
def apps_show(app_id: int, config_dir: ConfigDirOpt = None) -> None:
    with _ctx(config_dir) as ctx:
        a = ctx.personal.get_application(app_id)
        job = ctx.jobs.get(a.job_id)
        typer.echo(f"Application {app_id}: {a.status.value} — {job.title} ({job.url or '-'})")
        for e in ctx.personal.list_application_events(app_id):
            typer.echo(
                f"  {e.occurred_at} {e.event_type} "
                f"{(e.from_status.value + ' -> ') if e.from_status else ''}"
                f"{e.to_status.value if e.to_status else ''} {e.details or ''}"
            )
        for o in ctx.db.query(
            "SELECT * FROM outreach WHERE application_id=? ORDER BY id", (app_id,)
        ):
            typer.echo(f"  outreach {o['id']} {o['kind']} [{o['status']}] {o['subject']}")


@apps_app.command("status")
def apps_status(
    app_id: int,
    status: Annotated[str, typer.Argument(help=", ".join(s.value for s in ApplicationStatus))],
    note: Annotated[str | None, typer.Option()] = None,
    force: Annotated[bool, typer.Option("--force")] = False,
    config_dir: ConfigDirOpt = None,
) -> None:
    """Record a status change (e.g. after YOU submit: `apps status 3 submitted`)."""
    try:
        st = ApplicationStatus(status)
    except ValueError as exc:
        raise _fail(f"Unknown status {status!r}") from exc
    with _ctx(config_dir) as ctx:
        tracking.set_status(ctx, app_id, st, note=note, force=force)
        typer.echo(f"Application {app_id}: {st.value}")


@apps_app.command("note")
def apps_note(app_id: int, note: str, config_dir: ConfigDirOpt = None) -> None:
    with _ctx(config_dir) as ctx:
        tracking.add_note(ctx, app_id, note)
        typer.echo("Noted.")


@apps_app.command("deadline")
def apps_deadline(app_id: int, date: str, config_dir: ConfigDirOpt = None) -> None:
    with _ctx(config_dir) as ctx:
        tracking.set_deadline(ctx, app_id, date)
        typer.echo(f"Deadline set: {date}")


@apps_app.command("report")
def apps_report(
    html: Annotated[
        bool, typer.Option("--html", help="Also write a static HTML dashboard.")
    ] = False,
    config_dir: ConfigDirOpt = None,
) -> None:
    """Outcomes, response rates, deadlines and follow-ups due."""
    with _ctx(config_dir) as ctx:
        r = tracking.report(ctx)
        typer.echo(tracking.format_report(r))
        if html:
            typer.echo(f"Dashboard: {tracking.write_dashboard(ctx, r)}")


# ====================================================================== outreach
@outreach_app.command("list")
def outreach_list(
    app_id: Annotated[int | None, typer.Option("--app")] = None, config_dir: ConfigDirOpt = None
) -> None:
    with _ctx(config_dir) as ctx:
        rows = (
            ctx.db.query("SELECT * FROM outreach WHERE application_id=? ORDER BY id", (app_id,))
            if app_id
            else ctx.db.query("SELECT * FROM outreach ORDER BY id")
        )
        for o in rows:
            due = f" follow-up due {o['follow_up_due'][:10]}" if o["follow_up_due"] else ""
            typer.echo(
                f"{o['id']:>4} app {o['application_id']} {o['kind']:14} "
                f"[{o['status']}] {o['subject']}{due}"
            )


@outreach_app.command("show")
def outreach_show(outreach_id: int, config_dir: ConfigDirOpt = None) -> None:
    with _ctx(config_dir) as ctx:
        o = ctx.db.query_one("SELECT * FROM outreach WHERE id=?", (outreach_id,))
        if o is None:
            raise _fail(f"Outreach {outreach_id} not found")
        typer.echo(f"Subject: {o['subject']}\n\n{o['body']}")


@outreach_app.command("sent")
def outreach_sent(
    outreach_id: int,
    contact: Annotated[int | None, typer.Option(help="Contact id")] = None,
    config_dir: ConfigDirOpt = None,
) -> None:
    """Record that YOU sent this message (schedules a follow-up reminder)."""
    with _ctx(config_dir) as ctx:
        due = tracking.mark_sent(ctx, outreach_id, contact_id=contact)
        typer.echo(f"Recorded as sent. Follow-up due {due[:10]} if there is no reply.")


@outreach_app.command("outcome")
def outreach_outcome(outreach_id: int, status: str, config_dir: ConfigDirOpt = None) -> None:
    """replied | no_reply | closed"""
    with _ctx(config_dir) as ctx:
        tracking.mark_outcome(ctx, outreach_id, status)
        typer.echo("Recorded.")


@outreach_app.command("due")
def outreach_due(
    draft: Annotated[bool, typer.Option("--draft", help="Draft the follow-ups.")] = False,
    config_dir: ConfigDirOpt = None,
) -> None:
    """Follow-ups that are due (and optionally draft them)."""
    with _ctx(config_dir) as ctx:
        due = tracking.due_follow_ups(ctx)
        if not due:
            typer.echo("No follow-ups due.")
        for d in due:
            line = f"outreach {d['id']} {d['company']} — {d['title']} (sent {d['sent_at'][:10]})"
            if draft:
                line += f" -> draft {tracking.draft_follow_up(ctx, int(d['id']))}"
            typer.echo(line)


@outreach_app.command("contact")
def outreach_contact(
    name: str,
    company: Annotated[str | None, typer.Option()] = None,
    role: Annotated[str | None, typer.Option()] = None,
    email: Annotated[str | None, typer.Option()] = None,
    profile_url: Annotated[str | None, typer.Option(help="Recorded only; never fetched.")] = None,
    source: Annotated[str | None, typer.Option(help="Where you found this person.")] = None,
    connection: Annotated[
        str | None,
        typer.Option(help="How you know them, e.g. 'we both studied at X' (alumni emails)."),
    ] = None,
    config_dir: ConfigDirOpt = None,
) -> None:
    """Record a contact you found yourself (autopilot emails only contacts with a source)."""
    with _ctx(config_dir) as ctx:
        cid = tracking.add_contact(
            ctx,
            name,
            company=company,
            role=role,
            email=email,
            profile_url=profile_url,
            source=source,
            connection=connection,
        )
        typer.echo(f"Contact {cid} added.")


# ====================================================================== bridge
@bridge_app.command("export")
def bridge_export(
    app_id: int,
    purpose: Annotated[str, typer.Option(help="cover_letter | outreach")] = "cover_letter",
    outreach_id: Annotated[int | None, typer.Option("--outreach")] = None,
    config_dir: ConfigDirOpt = None,
) -> None:
    """Write a prompt file to paste into any AI chat you already use ($0)."""
    with _ctx(config_dir) as ctx:
        ex, path = bridge_mod.export(ctx, app_id, purpose, outreach_id=outreach_id)
        typer.echo(f"Exchange {ex}: prompt written to {path}")
        typer.echo(
            f"Paste it into your assistant, save the reply, then: careeros bridge import "
            f"{ex} <reply-file>"
        )


@bridge_app.command("import")
def bridge_import(exchange_id: int, reply_file: Path, config_dir: ConfigDirOpt = None) -> None:
    """Check a pasted reply; accept it only if it adds nothing unsupported."""
    text = sys.stdin.read() if str(reply_file) == "-" else reply_file.read_text(encoding="utf-8")
    with _ctx(config_dir) as ctx:
        r = bridge_mod.import_reply(ctx, exchange_id, text)
        if r.accepted:
            typer.echo(f"Accepted; updated {r.path}")
        else:
            typer.secho("Rejected (the draft is unchanged):", fg=typer.colors.YELLOW)
            for i in r.issues:
                typer.echo(f"  - {i}")
        if r.style:
            typer.echo(f"Style distance from your samples: {r.style['distance']:.2f}")


@bridge_app.command("list")
def bridge_list(config_dir: ConfigDirOpt = None) -> None:
    with _ctx(config_dir) as ctx:
        for e in bridge_mod.list_exchanges(ctx):
            typer.echo(
                f"{e['id']:>4} app {e['application_id']} {e['purpose']} [{e['status']}] "
                f"{e['prompt_path']}"
            )


# ====================================================================== eval
def eval_cmd(
    runs: Annotated[int, typer.Option(min=1, max=2000)] = 100, config_dir: ConfigDirOpt = None
) -> None:
    """Calibration and cost/quality report over N simulated objectives (throwaway DB)."""
    try:
        r = evaluation.run(load_config(config_dir), runs)
    except CareerOSError as exc:
        raise _fail(str(exc)) from exc
    typer.echo(evaluation.format_report(r))


# ====================================================================== automation (ADR 0010)
def _driver_factory(ctx: AppContext, *, headless: bool | None = None) -> Any:
    from careeros.apply.browser import PlaywrightDriver

    auto = ctx.config.automation
    return lambda: PlaywrightDriver(
        headless=auto.headless if headless is None else headless,
        profile_dir=ctx.data_dir / "browser-profile",
        executable=auto.browser_executable,
    )


def _mailer_factory(ctx: AppContext) -> Any:
    from careeros.mail.mailer import SmtpMailer

    profile = ctx.personal.get_profile()
    return lambda: SmtpMailer.from_env(ctx.config.automation, profile.email if profile else None)


def apply_cmd(
    app_id: int,
    mode: Annotated[
        str,
        typer.Option(help="check (dry run) | fill (you review and submit) | submit (gated)"),
    ] = "fill",
    headless: Annotated[bool | None, typer.Option("--headless/--visible")] = None,
    config_dir: ConfigDirOpt = None,
) -> None:
    """Open the application form in a browser and fill (or, if allowed, submit) it."""
    from careeros.apply import runner

    if mode not in ("check", "fill", "submit"):
        raise _fail("mode must be check, fill or submit")
    with _ctx(config_dir) as ctx:
        out = runner.run(
            ctx,
            app_id,
            mode,  # type: ignore[arg-type]
            _driver_factory(ctx, headless=headless),
            log=typer.echo,
        )
        typer.echo(f"Application {app_id}: {out.result}  {out.url or ''}")
        for f in out.filled:
            typer.echo(f"  filled  {f['field']}  <- {f['source']}")
        for q in out.pending_questions:
            typer.echo(f"  ASK     {q}")
        for r in out.reasons:
            typer.echo(f"  - {r}")
        if out.pending_questions:
            typer.echo("Answer them once with `careeros answers pending` / `answers set`.")
        if out.screenshot:
            typer.echo(f"  screenshot: {out.screenshot}")


@apps_app.command("why")
def apps_why(app_id: int, text: str, config_dir: ConfigDirOpt = None) -> None:
    """Your own words on why you want this company's job (used in letters and emails)."""
    from careeros.apply import answers

    with _ctx(config_dir) as ctx:
        job = ctx.jobs.get(ctx.personal.get_application(app_id).job_id)
        answers.set_answer(
            ctx, answers.MOTIVATION_QUESTION, text, scope=f"company:{job.company_id}"
        )
        typer.echo("Saved. Re-run `careeros prepare` for this job to use it.")


@apps_app.command("attempts")
def apps_attempts(
    app_id: Annotated[int | None, typer.Argument()] = None, config_dir: ConfigDirOpt = None
) -> None:
    """Browser attempts: what was filled, what was asked, and the result."""
    from careeros.apply import runner

    with _ctx(config_dir) as ctx:
        for a in runner.history(ctx, app_id):
            typer.echo(
                f"{a['id']:>4} app {a['application_id']} {a['mode']} -> {a['result']} "
                f"{str(a['finished_at'] or '')[:16]} {a['screenshot_path'] or ''}"
            )


@answers_app.command("pending")
def answers_pending(config_dir: ConfigDirOpt = None) -> None:
    """Questions forms asked that CareerOS cannot answer from your profile."""
    from careeros.apply import answers

    with _ctx(config_dir) as ctx:
        rows = answers.pending(ctx)
        if not rows:
            typer.echo("No open questions.")
        for q in rows:
            opts = f"\n      options: {', '.join(q.options[:12])}" if q.options else ""
            typer.echo(f"{q.id:>4} (seen {q.seen_count}x) {q.question}{opts}")
        if rows:
            typer.echo('Answer with: careeros answers set <id> "your answer"')


@answers_app.command("set")
def answers_set(
    question: Annotated[str, typer.Argument(help="Question id (from pending) or full text.")],
    answer: str,
    company: Annotated[str | None, typer.Option(help="Only for this company.")] = None,
    config_dir: ConfigDirOpt = None,
) -> None:
    """Record your answer; every form asking this question reuses it."""
    from careeros.apply import answers

    with _ctx(config_dir) as ctx:
        if question.isdigit() and not company:
            answers.answer_by_id(ctx, int(question), answer)
        else:
            scope = "*"
            if company:
                row = ctx.db.query_one("SELECT id FROM companies WHERE name=?", (company,))
                if row is None:
                    raise _fail(f"Unknown company {company!r}")
                scope = f"company:{row['id']}"
            text = question
            if question.isdigit():
                r = ctx.db.query_one("SELECT question FROM answer_bank WHERE id=?", (question,))
                if r is None:
                    raise _fail(f"No question {question}")
                text = r["question"]
            answers.set_answer(ctx, text, answer, scope=scope)
        typer.echo("Saved.")


@answers_app.command("list")
def answers_list(config_dir: ConfigDirOpt = None) -> None:
    from careeros.apply import answers

    with _ctx(config_dir) as ctx:
        for q in answers.all_answers(ctx):
            typer.echo(f"{q.id:>4} [{q.scope}] {q.question[:90]}\n      -> {q.answer}")


@autopilot_app.command("run")
def autopilot_run(
    dry_run: Annotated[
        bool, typer.Option("--dry-run", help="Do everything except submit or send.")
    ] = False,
    top: Annotated[int | None, typer.Option()] = None,
    no_browser: Annotated[bool, typer.Option("--no-browser")] = False,
    no_email: Annotated[bool, typer.Option("--no-email")] = False,
    config_dir: ConfigDirOpt = None,
) -> None:
    """Find, prepare, apply, email, follow up; then print what needs you."""
    from careeros import autopilot

    with _ctx(config_dir) as ctx:
        if ctx.personal.get_profile() is None:
            raise _fail("Import your profile first: careeros profile import <file>")
        rep = autopilot.run(
            ctx,
            driver_factory=None if no_browser else _driver_factory(ctx),
            mailer_factory=None if no_email else _mailer_factory(ctx),
            dry_run=dry_run,
            top=top,
            log=typer.echo,
        )
        typer.echo(autopilot.format_report(rep))
        if rep.report_path:
            typer.echo(f"\nSaved: {rep.report_path}")


@autopilot_app.command("pause")
def autopilot_pause(config_dir: ConfigDirOpt = None) -> None:
    """Stop all automatic submitting and sending until you resume."""
    from careeros.apply import runner

    with _ctx(config_dir) as ctx:
        runner.set_paused(ctx, True)
        typer.echo("Autopilot paused: nothing will be submitted or sent.")


@autopilot_app.command("resume")
def autopilot_resume(config_dir: ConfigDirOpt = None) -> None:
    from careeros.apply import runner

    with _ctx(config_dir) as ctx:
        runner.set_paused(ctx, False)
        typer.echo("Autopilot resumed.")


@autopilot_app.command("status")
def autopilot_status(config_dir: ConfigDirOpt = None) -> None:
    from careeros.apply import answers, runner

    with _ctx(config_dir) as ctx:
        a = ctx.config.automation
        typer.echo(
            f"paused: {runner.is_paused(ctx)}; auto_submit: {a.auto_submit}; auto_send_email: "
            f"{a.auto_send_email}; live job fetch: {ctx.config.sources.live_fetch_enabled} "
            f"({len(ctx.config.sources.boards)} board(s))"
        )
        typer.echo(
            f"caps: {a.max_submissions_per_day} submissions/day, {a.max_emails_per_day} "
            f"emails/day, {a.max_applications_per_company} per company per "
            f"{a.company_window_days} days; open questions: {len(answers.pending(ctx))}"
        )


@mail_app.command("test")
def mail_test(
    send_to_self: Annotated[
        bool, typer.Option("--send-to-self", help="Also send yourself a test email.")
    ] = False,
    config_dir: ConfigDirOpt = None,
) -> None:
    """Check the mailbox connection (reads the inbox; optionally emails you)."""
    from datetime import timedelta

    from careeros.core.clock import utc_now
    from careeros.mail.mailer import MailError, build_message

    with _ctx(config_dir) as ctx:
        try:
            m = _mailer_factory(ctx)()
            n = len(m.messages_since(utc_now() - timedelta(days=1)))
            typer.echo(f"Inbox readable: {n} message(s) in the last day.")
            if send_to_self:
                me = m.user
                m.send(
                    build_message(
                        from_addr=me,
                        from_name="CareerOS",
                        to=me,
                        subject="CareerOS test",
                        body="Your mailbox connection works.",
                    )
                )
                typer.echo(f"Test email sent to {me}.")
        except MailError as exc:
            raise _fail(str(exc)) from exc


def register(app: typer.Typer) -> None:
    app.add_typer(profile_app, name="profile")
    app.add_typer(jobs_app, name="jobs")
    app.add_typer(apps_app, name="apps")
    app.add_typer(outreach_app, name="outreach")
    app.add_typer(bridge_app, name="bridge")
    app.command("research")(research_cmd)
    app.command("shortlist")(shortlist_cmd)
    app.command("prepare")(prepare_cmd)
    app.command("pipeline")(pipeline_cmd)
    app.command("eval")(eval_cmd)
    app.add_typer(answers_app, name="answers")
    app.add_typer(autopilot_app, name="autopilot")
    app.add_typer(mail_app, name="mail")
    app.command("apply")(apply_cmd)
