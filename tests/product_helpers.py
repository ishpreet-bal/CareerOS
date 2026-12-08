"""Shared setup for the M4-M9 product tests (synthetic fixtures only)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

from careeros.context import AppContext
from careeros.jobs.sources import parse_manual
from careeros.pipeline import PipelineResult, run
from careeros.profile.importer import ImportSummary, import_profile

FIXTURES = Path(__file__).resolve().parent / "fixtures"
PROFILE = FIXTURES / "synthetic_profile.yaml"
POSTINGS = FIXTURES / "synthetic_postings.yaml"


def postings_data() -> list[dict[str, Any]]:
    data = yaml.safe_load(POSTINGS.read_text(encoding="utf-8"))
    assert isinstance(data, list)
    return data


def load_profile(ctx: AppContext, path: Path = PROFILE) -> ImportSummary:
    return import_profile(ctx, path)


def full_run(ctx: AppContext) -> PipelineResult:
    load_profile(ctx)
    return run(ctx, postings=parse_manual(postings_data()))


def model_calls(ctx: AppContext) -> int:
    return int(ctx.db.query_one("SELECT COUNT(*) AS n FROM model_calls")["n"])


def write_profile(tmp: Path, data: dict[str, Any], name: str = "profile.yaml") -> Path:
    p = tmp / name
    p.write_text(yaml.safe_dump(data), encoding="utf-8")
    return p


def base_profile() -> dict[str, Any]:
    data = yaml.safe_load(PROFILE.read_text(encoding="utf-8"))
    data["writing_samples"] = []
    assert isinstance(data, dict)
    return data
