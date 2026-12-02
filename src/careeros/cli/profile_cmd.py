"""`careeros profile ...` (M5)."""

from __future__ import annotations

from pathlib import Path
from typing import Annotated

import typer

from careeros.cli.common import ConfigDirOpt, fail, load
from careeros.context import open_context
from careeros.core.errors import CareerOSError
from careeros.domain.models import WorkAuthorization, WorkAuthStatus
from careeros.profile.importer import import_profile, validate_profile
from careeros.profile.style import distance, explain

profile_app = typer.Typer(no_args_is_help=True, help="Your profile: import, show, validate.")


@profile_app.command("import")
def import_cmd(path: Path, config_dir: ConfigDirOpt = None) -> None:
    """Import (or re-import) a profile YAML/Markdown file kept OUTSIDE the repository."""
    cfg = load(config_dir)
    try:
        with open_context(cfg) as ctx:
            summary = import_profile(ctx, path)
    except CareerOSError as exc:
        fail(exc)
    typer.echo("\n".join(summary.lines()))


@profile_app.command("show")
def show(config_dir: ConfigDirOpt = None) -> None:
    """Show the profile, its citable facts (with ids) and skills."""
    cfg = load(config_dir)
    with open_context(cfg) as ctx:
        p = ctx.personal.get_profile()
        if p is None:
            typer.echo("No profile. Run `careeros profile import <file>`.")
            return
        assert p.id is not None
        typer.echo(f"{p.full_name or '(no name)'}  (profile v{p.version})")
        typer.echo(
            f"  education: {p.education_level or 'unknown'}; graduation: "
            f"{p.graduation_date or 'unknown'}"
        )
        typer.echo(f"  preferences: {p.preferences}")
        for country in sorted(
            {*ctx.config.eligibility.target_countries}
            | {a.country for a in ctx.personal.list_work_authorizations(p.id)}
        ):
            a = ctx.personal.get_work_authorization(p.id, country)
            typer.echo(f"  work authorization {country}: {a.status.value}")
        typer.echo("Facts:")
        for f in ctx.personal.list_facts():
            when = " - ".join(x for x in (f.start_date, f.end_date) if x)
            typer.echo(
                f"  [{f.id}] {f.category.value}: {f.title}"
                + (f" @ {f.organization}" if f.organization else "")
                + (f" ({when})" if when else "")
            )
        skills = ctx.personal.list_skills()
        if skills:
            typer.echo(
                "Skills: "
                + ", ".join(
                    s.name + (f" [facts {s.evidence_fact_ids}]" if s.evidence_fact_ids else "")
                    for s in skills
                )
            )
        style = ctx.personal.latest_style_profile()
        samples = f"from {len(style.sample_document_ids)} sample(s)" if style else "none"
        typer.echo(f"Style profile: {samples}")


@profile_app.command("validate")
def validate(config_dir: ConfigDirOpt = None) -> None:
    """List gaps that weaken matching, eligibility or documents."""
    cfg = load(config_dir)
    with open_context(cfg) as ctx:
        problems = validate_profile(ctx)
    if not problems:
        typer.echo("Profile OK")
        return
    for p in problems:
        typer.echo(f"- {p}")


@profile_app.command("set-auth")
def set_auth(
    country: str,
    status: Annotated[WorkAuthStatus, typer.Argument(case_sensitive=False)],
    confirm: Annotated[
        bool, typer.Option("--confirm", help="Required: you confirm this is accurate.")
    ] = False,
    details: Annotated[str | None, typer.Option(help="Optional note.")] = None,
    config_dir: ConfigDirOpt = None,
) -> None:
    """Record YOUR work authorization for one country (never inferred, amendment A3)."""
    if status is not WorkAuthStatus.UNKNOWN and not confirm:
        typer.secho("Pass --confirm to record a status other than 'unknown'.", err=True)
        raise typer.Exit(2)
    cfg = load(config_dir)
    try:
        with open_context(cfg) as ctx:
            p = ctx.personal.get_profile()
            if p is None or p.id is None:
                raise CareerOSError("No profile. Import one first.")
            a = ctx.personal.set_work_authorization(
                WorkAuthorization(
                    profile_id=p.id,
                    country=country,
                    status=status,
                    details=details,
                    confirmed_by_user=status is not WorkAuthStatus.UNKNOWN,
                )
            )
    except (CareerOSError, ValueError) as exc:
        fail(exc)
    typer.echo(f"Work authorization {a.country}: {a.status.value}")


@profile_app.command("style")
def style(text_file: Path, config_dir: ConfigDirOpt = None) -> None:
    """Measure how close a text's style is to your writing samples."""
    cfg = load(config_dir)
    with open_context(cfg) as ctx:
        sp = ctx.personal.latest_style_profile()
    if sp is None:
        typer.echo("No style profile (add writing_samples to your profile).")
        raise typer.Exit(1)
    text = text_file.read_text(encoding="utf-8")
    typer.echo(f"Style distance: {distance(sp.features, text)} (lower is closer)")
    for note in explain(sp.features, text):
        typer.echo(f"- {note}")
