"""Helpers shared by the CLI command modules."""

from __future__ import annotations

from pathlib import Path
from typing import Annotated, NoReturn

import typer

from careeros.core.config import AppConfig, load_config
from careeros.core.errors import CareerOSError

ConfigDirOpt = Annotated[
    Path | None, typer.Option("--config-dir", help="Directory containing careeros YAML files.")
]


def load(config_dir: Path | None) -> AppConfig:
    try:
        return load_config(config_dir)
    except CareerOSError as exc:
        typer.secho(str(exc), fg=typer.colors.RED, err=True)
        raise typer.Exit(2) from exc


def fail(exc: Exception, code: int = 1) -> NoReturn:
    typer.secho(str(exc), fg=typer.colors.RED, err=True)
    raise typer.Exit(code) from exc
