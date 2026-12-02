"""M5: profile import (YAML/Markdown), re-import semantics, A3 rules, style profile."""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest
import yaml
from typer.testing import CliRunner

from careeros.cli.main import app
from careeros.context import AppContext
from careeros.domain.models import WorkAuthStatus
from careeros.profile.importer import (
    ProfileImportError,
    import_profile,
    parse_markdown,
    validate_profile,
)
from careeros.profile.style import distance, features, profile_from
from tests.conftest import REPO_ROOT

EXAMPLE = REPO_ROOT / "examples" / "profile"


@pytest.fixture
def profile_dir(tmp_path: Path) -> Path:
    d = tmp_path / "private"
    shutil.copytree(EXAMPLE, d)
    return d


def _edit(path: Path, fn: object) -> None:
    data = yaml.safe_load(path.read_text())
    fn(data)  # type: ignore[operator]
    path.write_text(yaml.safe_dump(data))


def test_import_creates_citable_facts_skills_and_style(ctx: AppContext, profile_dir: Path) -> None:
    s = import_profile(ctx, profile_dir / "profile.example.yaml")
    assert (s.facts_added, s.skills, s.samples) == (3, 3, 1)
    facts = {f.fact_key: f for f in ctx.personal.list_facts()}
    assert set(facts) == {"edu-beng", "proj-anomaly", "proj-motor"}
    py = next(sk for sk in ctx.personal.list_skills() if sk.name == "Python")
    assert py.evidence_fact_ids == [facts["proj-anomaly"].id]
    style = ctx.personal.latest_style_profile()
    assert style is not None and style.features["avg_sentence_words"] > 0


def test_reimport_keeps_ids_updates_in_place_and_retires(
    ctx: AppContext, profile_dir: Path
) -> None:
    path = profile_dir / "profile.example.yaml"
    import_profile(ctx, path)
    ids = {f.fact_key: f.id for f in ctx.personal.list_facts()}

    def change(d: dict) -> None:  # type: ignore[type-arg]
        d["facts"][1]["description"] = "Built a better anomaly detector with an F1 of 0.91."
        d["facts"] = [f for f in d["facts"] if f["key"] != "proj-motor"]
        d["skills"] = [s for s in d["skills"] if s["name"] != "C"]

    _edit(path, change)
    s = import_profile(ctx, path)
    assert (s.facts_added, s.facts_updated, s.facts_unchanged, s.facts_retired) == (0, 1, 1, 1)
    assert s.skills_removed == 1
    active = {f.fact_key: f for f in ctx.personal.list_facts()}
    assert set(active) == {"edu-beng", "proj-anomaly"}
    assert active["proj-anomaly"].id == ids["proj-anomaly"]  # citations stay valid
    assert "0.91" in active["proj-anomaly"].description
    retired = [f for f in ctx.personal.list_facts(active_only=False) if not f.active]
    assert [f.fact_key for f in retired] == ["proj-motor"]  # retired, not deleted


def test_unconfirmed_work_authorization_is_ignored(ctx: AppContext, profile_dir: Path) -> None:
    path = profile_dir / "profile.example.yaml"

    def claim(d: dict) -> None:  # type: ignore[type-arg]
        d["work_authorization"] = [
            {"country": "CA", "status": "citizen"},
            {"country": "US", "status": "requires_sponsorship", "confirmed_by_user": True},
        ]

    _edit(path, claim)
    s = import_profile(ctx, path)
    p = ctx.personal.get_profile()
    assert p is not None and p.id is not None
    assert ctx.personal.get_work_authorization(p.id, "CA").status is WorkAuthStatus.UNKNOWN
    us = ctx.personal.get_work_authorization(p.id, "US")
    assert us.status is WorkAuthStatus.REQUIRES_SPONSORSHIP and us.confirmed_by_user
    assert s.auth_confirmed == ["US"]
    assert any("CA ignored" in w for w in s.warnings)


def test_bad_files_are_rejected(ctx: AppContext, profile_dir: Path) -> None:
    path = profile_dir / "profile.example.yaml"
    _edit(path, lambda d: d["skills"].append({"name": "Rust", "evidence": ["nope"]}))
    with pytest.raises(ProfileImportError, match="unknown fact keys"):
        import_profile(ctx, path)
    path.write_text("facts:\n  - {category: wizardry, title: x, description: y}\n")
    with pytest.raises(ProfileImportError, match="Invalid profile"):
        import_profile(ctx, path)


def test_personal_profile_inside_a_git_repo_is_refused(
    ctx: AppContext, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = tmp_path / "repo"
    shutil.copytree(EXAMPLE, repo)
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    monkeypatch.setattr(type(ctx.db), "dataset_kind", property(lambda self: "personal"))
    with pytest.raises(ProfileImportError, match="outside any git"):
        import_profile(ctx, repo / "profile.example.yaml")


def test_markdown_layout() -> None:
    data = parse_markdown((EXAMPLE / "profile.example.md").read_text())
    assert data["profile"]["full_name"] == "Alex Example"
    proj = next(f for f in data["facts"] if f.get("key") == "proj-anomaly")
    assert proj["category"] == "project" and proj["technologies"] == ["Python", "PyTorch"]
    assert proj["start_date"] == "2025-05" and proj["end_date"] == "2025-08"
    assert "F1 score of 0.87" in proj["description"]
    edu = next(f for f in data["facts"] if f["category"] == "education")
    assert "end_date" not in edu  # "present"
    assert data["skills"] == [
        {
            "name": "Python",
            "category": "language",
            "proficiency": "intermediate",
            "evidence": ["proj-anomaly"],
        }
    ]


def test_validation_reports_gaps(ctx: AppContext, profile_dir: Path) -> None:
    assert validate_profile(ctx) == ["no profile: run `careeros profile import <file>`"]
    import_profile(ctx, profile_dir / "profile.example.yaml")
    problems = validate_profile(ctx)
    assert any("work authorization for CA is unknown" in p for p in problems)
    assert not any("graduation_date" in p for p in problems)


def test_style_distance_separates_voices() -> None:
    mine = (EXAMPLE / "sample-essay.md").read_text()
    prof = profile_from([mine])
    assert distance(prof, mine) == 0.0
    formal = (
        "The undersigned hereby expresses considerable enthusiasm regarding the aforementioned "
        "opportunity; furthermore, comprehensive qualifications, encompassing multidisciplinary "
        "competencies, substantiate this application, notwithstanding organizational "
        "considerations."
    )
    assert distance(prof, formal) > distance(prof, mine + " I like it.") + 0.2
    assert features("")["avg_sentence_words"] == 0


def test_profile_cli(ctx: AppContext, profile_dir: Path, cfg: object) -> None:
    runner = CliRunner()
    res = runner.invoke(app, ["profile", "import", str(profile_dir / "profile.example.yaml")])
    assert res.exit_code == 0, res.output
    assert "3 added" in res.output
    res = runner.invoke(app, ["profile", "show"])
    assert "Sensor anomaly detector" in res.output
    assert runner.invoke(app, ["profile", "set-auth", "CA", "citizen"]).exit_code == 2
    res = runner.invoke(app, ["profile", "set-auth", "CA", "citizen", "--confirm"])
    assert res.exit_code == 0 and "citizen" in res.output
    res = runner.invoke(app, ["profile", "style", str(profile_dir / "sample-essay.md")])
    assert "Style distance: 0.0" in res.output
