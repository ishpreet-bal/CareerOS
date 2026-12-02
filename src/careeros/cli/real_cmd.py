"""`careeros real ...` (M10 scaffold): readiness check and the written approval record.
Neither command enables real execution."""

from __future__ import annotations

from typing import Annotated

import typer

from careeros.cli.common import ConfigDirOpt, fail, load
from careeros.core.errors import CareerOSError
from careeros.storage.location import resolve_data_dir

real_app = typer.Typer(no_args_is_help=True, help="Real model providers (M10): check, approve.")


@real_app.command("check")
def check(provider: str = "anthropic", config_dir: ConfigDirOpt = None) -> None:
    """List every precondition for real model calls and whether it is met."""
    from careeros.llm.real.approval import readiness

    cfg = load(config_dir)
    for c in readiness(cfg, resolve_data_dir(cfg.storage), provider):
        typer.echo(f"[{'x' if c.ok else ' '}] {c.name}: {c.detail}")
    typer.echo(
        "Real model calls run only when every box is checked; each call re-checks the "
        "approval, the kill switch and the cap."
    )


@real_app.command("approve")
def approve(
    model: Annotated[list[str], typer.Option("--model", help="Model profile id (repeatable).")],
    cap: Annotated[float, typer.Option(help="Monthly real-money cap in USD.")],
    days: Annotated[int, typer.Option(help="Approval lifetime in days (1-90).")] = 30,
    by: Annotated[str, typer.Option(help="Who approves (your name or initials).")] = "",
    provider: str = "anthropic",
    understood: Annotated[
        bool, typer.Option("--i-understand-this-costs-money", help="Required.")
    ] = False,
    config_dir: ConfigDirOpt = None,
) -> None:
    """Write the M10 approval record (provider, models, cap, expiry) to the data dir."""
    from careeros.llm.real.approval import write_approval

    if not understood or not by:
        typer.secho("Pass --by <you> and --i-understand-this-costs-money.", err=True)
        raise typer.Exit(2)
    cfg = load(config_dir)
    try:
        rec = write_approval(
            resolve_data_dir(cfg.storage),
            provider=provider,
            models=model,
            monthly_cap_usd=cap,
            days=days,
            approved_by=by,
        )
    except (CareerOSError, ValueError) as exc:
        fail(exc)
    typer.echo(
        f"Approval recorded: {rec.provider} {rec.models}, ${rec.monthly_cap_usd:.2f}/month,"
        f" expires {rec.expires_at:%Y-%m-%d}. This alone enables nothing."
    )


@real_app.command("set-key")
def set_key() -> None:
    """Store your Anthropic API key on THIS computer (hidden prompt; file mode 0600,
    outside any git repository). In a cloud session use the environment settings."""
    import os

    from careeros.llm.real.anthropic_adapter import KEY_FILE

    key = str(typer.prompt("Anthropic API key", hide_input=True)).strip()
    if not key.startswith("sk-ant-"):
        typer.secho("That does not look like an Anthropic key (sk-ant-...).", err=True)
        raise typer.Exit(2)
    KEY_FILE.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(KEY_FILE, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write(key + "\n")
    typer.echo(f"Saved to {KEY_FILE} (readable only by you). Run `careeros real check`.")
