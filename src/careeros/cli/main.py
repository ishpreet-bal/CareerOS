"""`careeros` command-line interface (M1: init, status, config)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Annotated

import typer

from careeros import __version__
from careeros.cli.common import ConfigDirOpt, load
from careeros.cli.jobs_cmd import apply_app, jobs_app
from careeros.cli.profile_cmd import profile_app
from careeros.cli.real_cmd import real_app
from careeros.cli.tracking_cmd import app_app, dashboard, snapshot_app
from careeros.context import open_context
from careeros.core.backup import backup_database, restore_database, verify_backup
from careeros.core.clock import utc_now
from careeros.core.config import AppConfig
from careeros.core.db import DB_FILENAME
from careeros.core.errors import CareerOSError
from careeros.cost.report import build_report, format_report
from careeros.manager.manager import CareerManager
from careeros.orchestration.shutdown import graceful_shutdown
from careeros.simulation import SCENARIOS, run_scenario
from careeros.storage.location import find_git_root, resolve_data_dir
from careeros.synthetic import seed_synthetic

app = typer.Typer(no_args_is_help=True, add_completion=False, help="CareerOS (mock mode only).")
config_app = typer.Typer(no_args_is_help=True, help="Inspect configuration.")
app.add_typer(config_app, name="config")

app.add_typer(profile_app, name="profile")
app.add_typer(jobs_app, name="jobs")
app.add_typer(apply_app, name="apply")
app.add_typer(app_app, name="app")
app.add_typer(snapshot_app, name="snapshot")
app.add_typer(real_app, name="real")
app.command("dashboard")(dashboard)


def _load(config_dir: Path | None) -> AppConfig:
    return load(config_dir)


@app.command()
def version() -> None:
    """Print the CareerOS version."""
    typer.echo(__version__)


@app.command()
def init(
    config_dir: ConfigDirOpt = None,
    synthetic: Annotated[
        bool, typer.Option("--synthetic", help="Seed the fictional development dataset.")
    ] = False,
) -> None:
    """Create the data directory and database (applies migrations)."""
    cfg = _load(config_dir)
    try:
        with open_context(cfg) as ctx:
            typer.echo(
                f"Database: {ctx.db.path}  (dataset: {ctx.db.dataset_kind}, "
                f"schema v{ctx.db.schema_version()})"
            )
            if synthetic:
                s = seed_synthetic(ctx)
                typer.echo(
                    f"Seeded synthetic data: {s.facts} facts, {s.skills} skills, "
                    f"{s.companies} companies, {s.jobs} jobs, {s.applications} application."
                )
    except CareerOSError as exc:
        typer.secho(str(exc), fg=typer.colors.RED, err=True)
        raise typer.Exit(1) from exc


@app.command()
def status(config_dir: ConfigDirOpt = None) -> None:
    """Show database state and outstanding (resumable) work."""
    cfg = _load(config_dir)
    try:
        with open_context(cfg) as ctx:
            profile = ctx.personal.get_profile()
            unknown_auth: list[str] = []
            if profile is not None and profile.id is not None:
                for country in cfg.eligibility.target_countries:
                    auth = ctx.personal.get_work_authorization(profile.id, country)
                    if auth.needs_user_confirmation:
                        unknown_auth.append(country)
            outstanding = ctx.orchestration.outstanding_tasks()
            typer.echo(f"Execution mode : {cfg.execution.mode} (real model calls disabled)")
            typer.echo(f"Data directory : {ctx.data_dir}")
            typer.echo(f"Dataset        : {ctx.db.dataset_kind}, schema v{ctx.db.schema_version()}")
            typer.echo(f"Profile        : {'present' if profile else 'none'}")
            if unknown_auth:
                typer.echo(
                    "Work auth      : needs your confirmation for " + ", ".join(unknown_auth)
                )
            typer.echo(f"Companies/jobs : {ctx.companies.count()} / {ctx.jobs.count()}")
            typer.echo(f"Applications   : {len(ctx.personal.list_applications())}")
            typer.echo(f"Objectives     : {len(ctx.orchestration.list_objectives())}")
            typer.echo(f"Outstanding    : {len(outstanding)} task(s)")
            for t in outstanding:
                typer.echo(f"  - task {t.id} [{t.status.value}] {t.task_type}: {t.title or ''}")
    except CareerOSError as exc:
        typer.secho(str(exc), fg=typer.colors.RED, err=True)
        raise typer.Exit(1) from exc


@app.command()
def shortlist(
    top: Annotated[int, typer.Option(help="How many jobs.")] = 20,
    include_ineligible: Annotated[
        bool, typer.Option("--include-ineligible", help="Also list ineligible jobs.")
    ] = False,
    config_dir: ConfigDirOpt = None,
) -> None:
    """Ranked shortlist of open jobs (run `careeros jobs match` first)."""
    from careeros.matching.shortlist import format_shortlist
    from careeros.matching.shortlist import shortlist as build

    cfg = _load(config_dir)
    with open_context(cfg) as ctx:
        typer.echo(format_shortlist(build(ctx, top=top, include_ineligible=include_ineligible)))


@app.command("run")
def run_pipeline(
    top: Annotated[int, typer.Option(help="New packages to prepare this run.")] = 5,
    deterministic: Annotated[
        bool, typer.Option("--deterministic", help="No AI model ($0), even in real mode.")
    ] = False,
    skip_discovery: Annotated[
        bool, typer.Option("--skip-discovery", help="Use the jobs already stored.")
    ] = False,
    config_dir: ConfigDirOpt = None,
) -> None:
    """The whole pipeline: discover -> eligibility -> match -> tailor packages for the top
    matches -> dashboard. Submits nothing by itself: `careeros apply fill`, `approve`
    and `submit` send only batches you approved (ADR 0012)."""
    from careeros.discovery.service import assess_all, discover
    from careeros.discovery.sources import make_fetcher
    from careeros.documents.service import prepare_deterministic, prepare_with_models
    from careeros.llm.real.anthropic_adapter import load_api_key
    from careeros.matching.scorer import match_all
    from careeros.matching.shortlist import shortlist as build_shortlist
    from careeros.tracking.dashboard import write_dashboard

    cfg = _load(config_dir)
    use_model = not deterministic and (cfg.execution.mode != "real" or bool(load_api_key()))
    if not deterministic and not use_model:
        typer.echo("No Anthropic key yet: preparing template packages ($0) instead.")
    with open_context(cfg) as ctx:
        if not skip_discovery and cfg.discovery.boards:
            typer.echo("1/5 Discovering jobs ...")
            summary = discover(ctx, make_fetcher(cfg.discovery))
            typer.echo(f"    {len(summary.new_job_ids)} new job(s)")
        else:
            typer.echo("1/5 Discovery skipped")
        typer.echo("2/5 Eligibility ...")
        results = assess_all(ctx)
        typer.echo(f"    {len(results)} open job(s) assessed")
        typer.echo("3/5 Matching ...")
        match_all(ctx)
        how = (
            "template"
            if not use_model
            else ("Claude" if cfg.execution.mode == "real" else "simulated model")
        )
        typer.echo(f"4/5 Tailoring up to {top} new package(s) ({how}) ...")
        made = 0
        for row in build_shortlist(ctx, top=10_000):
            if made >= top:
                break
            if row.application_status is not None:
                continue
            try:
                pkg = (prepare_with_models if use_model else prepare_deterministic)(ctx, row.job_id)
            except CareerOSError as exc:
                typer.echo(f"    skipped #{row.job_id} {row.title}: {exc}")
                if "budget" in str(exc).lower() or "approval" in str(exc).lower():
                    break
                continue
            made += 1
            s = pkg.letter_style
            typer.echo(
                f"    #{row.job_id} {row.title} - {row.company}: letter "
                f"{s.score if s else '-'}/100, keywords "
                f"{pkg.keywords.ratio if pkg.keywords else 0:.0%}, {pkg.resume_pages} page"
            )
        path = write_dashboard(ctx)
        typer.echo(f"5/5 Dashboard: {path}")
    typer.echo(
        "Review each package (apply kit + report), submit it yourself, then record it "
        "with `careeros app update <id> submitted`."
    )


@app.command("eval")
def eval_cmd(
    objectives: Annotated[int, typer.Option(help="How many simulated objectives.")] = 100,
    seed: Annotated[int, typer.Option(help="Random seed (reproducible).")] = 0,
    explore: Annotated[
        bool, typer.Option("--explore", help="Turn the exploration policy on for this run.")
    ] = False,
    out: Annotated[Path | None, typer.Option("--out", help="Write the Markdown report.")] = None,
    config_dir: ConfigDirOpt = None,
) -> None:
    """Simulation harness + routing calibration (throwaway database; mock models only)."""
    from careeros.evaluation.harness import run_evaluation

    cfg = _load(config_dir)
    report = run_evaluation(cfg, objectives=objectives, seed=seed, exploration=explore)
    text = report.markdown()
    if out:
        out.write_text(text, encoding="utf-8")
        typer.echo(f"Report written: {out}")
    else:
        typer.echo(text)


@app.command()
def demo(
    scenario: Annotated[str, typer.Option(help=f"One of: {', '.join(SCENARIOS)}")] = "standard",
    config_dir: ConfigDirOpt = None,
) -> None:
    """Run an offline demonstration objective (synthetic data, mock models only)."""
    cfg = _load(config_dir)
    try:
        with open_context(cfg) as ctx:
            result = run_scenario(ctx, scenario)
            typer.echo(f"Scenario '{scenario}' (all model calls simulated)\n")
            typer.echo("\n".join(result.events))
            typer.echo("")
            typer.echo(format_report(build_report(ctx.db, result.objective_id)))
    except CareerOSError as exc:
        typer.secho(str(exc), fg=typer.colors.RED, err=True)
        raise typer.Exit(1) from exc


@app.command()
def resume(
    objective_id: int,
    force_recover: Annotated[
        bool,
        typer.Option(
            "--force-recover",
            help="Treat all other sessions as dead (only if no other CareerOS process runs).",
        ),
    ] = False,
    config_dir: ConfigDirOpt = None,
) -> None:
    """Resume an interrupted or approved objective from its persisted state."""
    cfg = _load(config_dir)
    try:
        with open_context(cfg) as ctx:
            manager = CareerManager(ctx)
            with graceful_shutdown(manager):  # SIGINT/SIGTERM: stop safely; twice: exit
                summary = manager.run(objective_id, force_recover=force_recover)
            typer.echo("\n".join(summary.events))
            typer.echo(f"Objective {objective_id}: {summary.status.value} ({summary.stop_reason})")
    except CareerOSError as exc:
        typer.secho(str(exc), fg=typer.colors.RED, err=True)
        raise typer.Exit(1) from exc


@app.command()
def report(objective_id: int, config_dir: ConfigDirOpt = None) -> None:
    """Show the simulated cost and quality report for an objective."""
    cfg = _load(config_dir)
    try:
        with open_context(cfg) as ctx:
            typer.echo(format_report(build_report(ctx.db, objective_id)))
    except CareerOSError as exc:
        typer.secho(str(exc), fg=typer.colors.RED, err=True)
        raise typer.Exit(1) from exc


@app.command()
def approvals(config_dir: ConfigDirOpt = None) -> None:
    """List requests waiting for your decision."""
    cfg = _load(config_dir)
    with open_context(cfg) as ctx:
        pending = CareerManager(ctx).pending_requests()
        if not pending:
            typer.echo("No pending requests.")
        for r in pending:
            expiry = "EXPIRED" if r["expired"] else f"expires {r['expires_at']}"
            typer.echo(
                f"#{r['id']} objective {r['objective_id']} task {r['task_id']} "
                f"[{r['kind']}] ({expiry}): {r['details'].get('reason') or r['details']}"
            )


@app.command()
def approve(
    request_id: int,
    usd: Annotated[float, typer.Option(help="Extra SIMULATED budget to allow.")] = 0.0,
    accept_downgrade: Annotated[
        bool,
        typer.Option(
            "--accept-downgrade",
            help="Instead of more budget, accept the lower-quality option the request offers.",
        ),
    ] = False,
    answer: Annotated[
        str | None,
        typer.Option("--answer", help="Your answer to a planning clarification request."),
    ] = None,
    config_dir: ConfigDirOpt = None,
) -> None:
    """Approve a pending request (budget amounts are simulated; nothing is charged)."""
    cfg = _load(config_dir)
    try:
        with open_context(cfg) as ctx:
            CareerManager(ctx).approve(
                request_id, extra_usd=usd, accept_downgrade=accept_downgrade, answer=answer
            )
            typer.echo(f"Request {request_id} approved. Run `careeros resume <objective>`.")
    except CareerOSError as exc:
        typer.secho(str(exc), fg=typer.colors.RED, err=True)
        raise typer.Exit(1) from exc


def _outside_git(path: Path) -> Path:
    """Backups contain everything in the database (including any personal data): like the
    data directory, they may never be written inside a git working tree (ADR 0001)."""
    root = find_git_root(path.parent if not path.exists() else path)
    if root is not None:
        typer.secho(
            f"Refusing {path}: it is inside the git repository at {root}.",
            fg=typer.colors.RED,
            err=True,
        )
        raise typer.Exit(2)
    return path


@app.command()
def backup(
    to: Annotated[
        Path | None, typer.Option("--to", help="Backup file (default: <data dir>/backups/).")
    ] = None,
    config_dir: ConfigDirOpt = None,
) -> None:
    """Write a verified online backup of the database (safe while CareerOS is running)."""
    cfg = _load(config_dir)
    try:
        data_dir = resolve_data_dir(cfg.storage)
        stamp = utc_now().strftime("%Y%m%dT%H%M%SZ")
        dest = _outside_git(to or data_dir / "backups" / f"careeros-{stamp}.db")
        result = backup_database(data_dir / DB_FILENAME, dest)
    except (CareerOSError, OSError) as exc:
        typer.secho(f"Backup failed: {exc}", fg=typer.colors.RED, err=True)
        raise typer.Exit(1) from exc
    typer.echo(f"Backup written and verified: {result.summary()}")


@app.command("verify-backup")
def verify_backup_cmd(path: Path) -> None:
    """Check a backup file (integrity_check, foreign keys, CareerOS schema)."""
    result = verify_backup(path)
    if not result.ok:
        typer.secho(result.summary(), fg=typer.colors.RED, err=True)
        raise typer.Exit(1)
    typer.echo(result.summary())


@app.command()
def restore(
    path: Path,
    force: Annotated[
        bool,
        typer.Option("--force", help="Restore even if a CareerOS session appears to be running."),
    ] = False,
    config_dir: ConfigDirOpt = None,
) -> None:
    """Replace the database with a verified backup (the current one is saved first)."""
    cfg = _load(config_dir)
    try:
        data_dir = resolve_data_dir(cfg.storage)
        restored, saved = restore_database(
            path,
            data_dir / DB_FILENAME,
            expected_dataset_kind=cfg.storage.dataset_kind,
            force=force,
        )
    except (CareerOSError, OSError) as exc:
        typer.secho(f"Restore failed: {exc}", fg=typer.colors.RED, err=True)
        raise typer.Exit(1) from exc
    if saved is not None:
        typer.echo(f"Previous database saved to {saved}")
    typer.echo(f"Restored: {restored.summary()}")


@config_app.command("validate")
def config_validate(config_dir: ConfigDirOpt = None) -> None:
    """Validate configuration files and safety rules."""
    cfg = _load(config_dir)
    try:
        data_dir = resolve_data_dir(cfg.storage)
    except CareerOSError as exc:
        typer.secho(str(exc), fg=typer.colors.RED, err=True)
        raise typer.Exit(2) from exc
    enabled = ", ".join(m.id for m in cfg.enabled_models()) or "none"
    typer.echo("Configuration OK")
    typer.echo(f"  mode={cfg.execution.mode} real_budget=${cfg.budgets.real_monthly_usd:.2f}")
    typer.echo(f"  enabled models: {enabled}")
    typer.echo(f"  data dir: {data_dir}")


@config_app.command("show")
def config_show(config_dir: ConfigDirOpt = None) -> None:
    """Print the effective configuration as JSON."""
    cfg = _load(config_dir)
    typer.echo(json.dumps(cfg.model_dump(mode="json"), indent=2))


if __name__ == "__main__":  # pragma: no cover
    app()
