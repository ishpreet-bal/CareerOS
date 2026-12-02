"""`careeros app ...`, `careeros dashboard`, `careeros snapshot ...` (M9)."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Annotated

import typer

from careeros.cli.common import ConfigDirOpt, fail, load
from careeros.context import open_context
from careeros.core.errors import CareerOSError
from careeros.domain.models import ApplicationStatus, Priority
from careeros.storage.location import resolve_data_dir
from careeros.tracking.lifecycle import (
    analytics,
    application_rows,
    deadlines,
    set_deadline,
    track,
    transition,
)

app_app = typer.Typer(
    no_args_is_help=True, help="Track applications (you submit; CareerOS records)."
)
snapshot_app = typer.Typer(no_args_is_help=True, help="Encrypted local snapshots.")
PASSPHRASE_ENV = "CAREEROS_SNAPSHOT_PASSPHRASE"  # noqa: S105 - a variable name


@app_app.command("track")
def track_cmd(
    job_id: int,
    priority: Annotated[Priority, typer.Option(case_sensitive=False)] = Priority.NORMAL,
    config_dir: ConfigDirOpt = None,
) -> None:
    """Start tracking a job as an application (status: shortlisted)."""
    cfg = load(config_dir)
    try:
        with open_context(cfg) as ctx:
            a = track(ctx, job_id, priority=priority)
    except CareerOSError as exc:
        fail(exc)
    typer.echo(f"Application {a.id} for job {a.job_id}: {a.status.value}")


@app_app.command("list")
def list_cmd(config_dir: ConfigDirOpt = None) -> None:
    """All applications."""
    cfg = load(config_dir)
    with open_context(cfg) as ctx:
        rows = application_rows(ctx)
    if not rows:
        typer.echo("No applications yet.")
    for r in rows:
        typer.echo(
            f"#{r['id']} [{r['status']}] {r['title']} - {r['company']}"
            + (f" | due {r['deadline']}" if r["deadline"] else "")
            + (" | documents ready" if r["has_documents"] else "")
        )


@app_app.command("update")
def update_cmd(
    app_id: int,
    status: Annotated[ApplicationStatus, typer.Argument(case_sensitive=False)],
    note: Annotated[str | None, typer.Option(help="Optional note for the event log.")] = None,
    config_dir: ConfigDirOpt = None,
) -> None:
    """Record a status change (e.g. after YOU submitted, or heard back)."""
    cfg = load(config_dir)
    try:
        with open_context(cfg) as ctx:
            a = transition(ctx, app_id, status, note=note)
    except CareerOSError as exc:
        fail(exc)
    typer.echo(f"Application {a.id}: {a.status.value}")


@app_app.command("deadline")
def deadline_cmd(app_id: int, date: str, config_dir: ConfigDirOpt = None) -> None:
    """Set an application deadline (YYYY-MM-DD)."""
    cfg = load(config_dir)
    try:
        with open_context(cfg) as ctx:
            a = set_deadline(ctx, app_id, date)
    except CareerOSError as exc:
        fail(exc)
    typer.echo(f"Application {a.id}: deadline {a.deadline}")


@app_app.command("events")
def events_cmd(app_id: int, config_dir: ConfigDirOpt = None) -> None:
    """The event history of one application."""
    cfg = load(config_dir)
    with open_context(cfg) as ctx:
        for e in ctx.personal.list_application_events(app_id):
            move = (
                f" {e.from_status.value if e.from_status else ''} -> {e.to_status.value}"
                if e.to_status
                else ""
            )
            typer.echo(f"{e.occurred_at} {e.event_type}{move} {e.details or ''}")


@app_app.command("deadlines")
def deadlines_cmd(
    days: Annotated[int, typer.Option(help="Look-ahead window in days.")] = 14,
    config_dir: ConfigDirOpt = None,
) -> None:
    """Upcoming (and overdue) deadlines of applications not yet submitted."""
    cfg = load(config_dir)
    with open_context(cfg) as ctx:
        rows = deadlines(ctx, within_days=days)
    if not rows:
        typer.echo(f"No deadlines in the next {days} days.")
    for r in rows:
        when = "OVERDUE" if r.days_left < 0 else f"in {r.days_left} day(s)"
        typer.echo(f"{r.deadline} ({when}) #{r.application_id} {r.job.title} - {r.company}")


@app_app.command("stats")
def stats_cmd(config_dir: ConfigDirOpt = None) -> None:
    """Outcome analytics: funnel, response/interview/offer rates."""
    cfg = load(config_dir)
    with open_context(cfg) as ctx:
        typer.echo("\n".join(analytics(ctx).lines()))


def dashboard(
    out: Annotated[Path | None, typer.Option("--out", help="Output file.")] = None,
    config_dir: ConfigDirOpt = None,
) -> None:
    """Write a static HTML dashboard to the data directory (contains personal data)."""
    from careeros.tracking.dashboard import write_dashboard

    cfg = load(config_dir)
    with open_context(cfg) as ctx:
        path = write_dashboard(ctx, out)
    typer.echo(f"Dashboard written: {path}")


def _passphrase(confirm: bool) -> str:
    env = os.environ.get(PASSPHRASE_ENV)
    if env:
        return env
    return str(typer.prompt("Snapshot passphrase", hide_input=True, confirmation_prompt=confirm))


@snapshot_app.command("create")
def snapshot_create(
    to: Annotated[Path, typer.Option("--to", help="Snapshot file (outside any git repo).")],
    config_dir: ConfigDirOpt = None,
) -> None:
    """Write an encrypted snapshot (database + documents). Passphrase: prompt or
    $CAREEROS_SNAPSHOT_PASSPHRASE. Lose the passphrase and the snapshot is unreadable."""
    from careeros.tracking.snapshot import create_snapshot

    cfg = load(config_dir)
    try:
        info = create_snapshot(resolve_data_dir(cfg.storage), to, _passphrase(True))
    except (CareerOSError, OSError) as exc:
        fail(exc)
    typer.echo(f"Encrypted snapshot written: {info.path} ({info.size} bytes, {info.files} files)")


@snapshot_app.command("restore")
def snapshot_restore(
    path: Path,
    force: Annotated[bool, typer.Option("--force", help="Restore even if a session runs.")] = False,
    config_dir: ConfigDirOpt = None,
) -> None:
    """Decrypt, verify and restore a snapshot (the current database is saved first)."""
    from careeros.tracking.snapshot import restore_snapshot

    cfg = load(config_dir)
    try:
        notes = restore_snapshot(
            path,
            resolve_data_dir(cfg.storage),
            _passphrase(False),
            expected_dataset_kind=cfg.storage.dataset_kind,
            force=force,
        )
    except (CareerOSError, OSError) as exc:
        fail(exc)
    typer.echo("\n".join(notes))
