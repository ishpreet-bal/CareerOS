"""M9: lifecycle, deadlines, analytics, dashboard, encrypted snapshots, and the end-to-end
mock run from discovery to a tracked application."""

from __future__ import annotations

from datetime import date
from pathlib import Path

import pytest
from typer.testing import CliRunner

from careeros.cli.main import app
from careeros.context import AppContext
from careeros.discovery.service import assess_all, discover
from careeros.discovery.sources import DirectoryFetcher
from careeros.documents.service import prepare_with_models
from careeros.domain.models import ApplicationStatus as S
from careeros.matching.scorer import match_all
from careeros.matching.shortlist import shortlist
from careeros.profile.importer import import_profile
from careeros.tracking.dashboard import build_dashboard, write_dashboard
from careeros.tracking.lifecycle import (
    TransitionError,
    analytics,
    deadlines,
    set_deadline,
    track,
    transition,
)
from careeros.tracking.snapshot import SnapshotError, create_snapshot, restore_snapshot
from tests.conftest import REPO_ROOT
from tests.test_discovery_m6 import ALL, BOARDS

PASS = "correct horse battery staple"


@pytest.fixture
def world(ctx: AppContext) -> AppContext:
    import_profile(ctx, REPO_ROOT / "examples" / "profile" / "profile.example.yaml")
    discover(ctx, DirectoryFetcher(BOARDS), ALL)
    return ctx


def test_end_to_end_mock_run(world: AppContext) -> None:
    """Discovery -> eligibility -> matching -> shortlist -> package -> tracked application."""
    ctx = world
    assess_all(ctx)
    match_all(ctx)
    top = shortlist(ctx)[0]
    pkg = prepare_with_models(ctx, top.job_id)
    assert pkg.unsupported_claims == 0
    a = ctx.personal.get_application(pkg.application_id)
    assert a.status is S.READY_FOR_REVIEW and a.objective_id == pkg.objective_id
    transition(ctx, pkg.application_id, S.SUBMITTED, note="submitted by me on the site")
    transition(ctx, pkg.application_id, S.INTERVIEW)
    stats = analytics(ctx)
    assert stats.submitted == 1 and stats.interviews == 1 and stats.response_rate == 1.0
    assert shortlist(ctx)[0].application_status == "interview"
    html = build_dashboard(ctx)
    assert top.title in html and "interview" in html


def test_transitions_are_validated(world: AppContext) -> None:
    a = track(world, 1)
    assert a.id is not None and track(world, 1).id == a.id  # idempotent
    with pytest.raises(TransitionError, match="can move to"):
        transition(world, a.id, S.OFFER)
    transition(world, a.id, S.SUBMITTED)
    done = transition(world, a.id, S.REJECTED)
    assert done.outcome_at is not None and done.submitted_at is not None
    with pytest.raises(TransitionError, match="none"):
        transition(world, a.id, S.INTERVIEW)


def test_deadlines(world: AppContext) -> None:
    a1, a2, a3 = (track(world, j) for j in (1, 2, 3))
    set_deadline(world, a1.id or 0, "2026-12-10")
    set_deadline(world, a2.id or 0, "2027-03-01")
    set_deadline(world, a3.id or 0, "2026-12-01")
    rows = deadlines(world, within_days=14, today=date(2026, 12, 2))
    assert [(r.application_id, r.days_left) for r in rows] == [(a3.id, -1), (a1.id, 8)]
    transition(world, a1.id or 0, S.SUBMITTED)
    rows = deadlines(world, within_days=14, today=date(2026, 12, 2))
    assert [r.application_id for r in rows] == [a3.id]
    with pytest.raises(Exception, match="YYYY-MM-DD"):
        set_deadline(world, a1.id or 0, "next friday")


def test_dashboard_escapes_and_stays_local(world: AppContext) -> None:
    from careeros.discovery.service import add_manual

    job, _ = add_manual(world, company="<script>x</script>", title="Intern <b>", text="Python.")
    track(world, job.id or 0)
    path = write_dashboard(world)
    html = path.read_text()
    assert path.parent == world.data_dir
    assert "<script>x" not in html and "&lt;script&gt;" in html
    assert html.lower().count("<script") == 1  # only the dashboard's own sort/filter script


def test_snapshot_round_trip(world: AppContext, tmp_path: Path) -> None:
    from careeros.documents.service import prepare_deterministic

    prepare_deterministic(world, 1)
    snap = tmp_path / "vault" / "careeros.snap"
    info = create_snapshot(world.data_dir, snap, PASS)
    assert info.files > 1 and b"Alex" not in snap.read_bytes()  # encrypted
    with pytest.raises(SnapshotError, match="already exists"):
        create_snapshot(world.data_dir, snap, PASS)
    with pytest.raises(SnapshotError, match="wrong passphrase"):
        restore_snapshot(
            snap, tmp_path / "x", "not the passphrase", expected_dataset_kind="synthetic"
        )
    tampered = tmp_path / "tampered.snap"
    raw = bytearray(snap.read_bytes())
    raw[-5] ^= 0xFF
    tampered.write_bytes(bytes(raw))
    with pytest.raises(SnapshotError):
        restore_snapshot(tampered, tmp_path / "x", PASS, expected_dataset_kind="synthetic")

    target = tmp_path / "restored"
    notes = restore_snapshot(snap, target, PASS, expected_dataset_kind="synthetic")
    assert any("document file(s) added" in n for n in notes)
    from careeros.context import open_context_at

    with open_context_at(world.config, target) as restored:
        assert restored.jobs.count() == world.jobs.count()
        app_ = restored.personal.list_applications()[0]
        doc = restored.personal.read_document_content(app_.resume_document_id or 0)
        assert b"Alex Example" in doc


def test_snapshot_refuses_weak_passphrase_and_git(world: AppContext, tmp_path: Path) -> None:
    with pytest.raises(SnapshotError, match="at least"):
        create_snapshot(world.data_dir, tmp_path / "a.snap", "short")
    with pytest.raises(SnapshotError, match="git repository"):
        create_snapshot(world.data_dir, REPO_ROOT / "leak.snap", PASS)
    assert not (REPO_ROOT / "leak.snap").exists()


def test_cli(world: AppContext, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    r = CliRunner()
    assert "Application 1" in r.invoke(app, ["app", "track", "1"]).output
    assert r.invoke(app, ["app", "update", "1", "offer"]).exit_code == 1
    assert "submitted" in r.invoke(app, ["app", "update", "1", "submitted"]).output
    assert "status_changed" in r.invoke(app, ["app", "events", "1"]).output
    assert "Submitted: 1" in r.invoke(app, ["app", "stats"]).output
    assert "Dashboard written" in r.invoke(app, ["dashboard"]).output
    monkeypatch.setenv("CAREEROS_SNAPSHOT_PASSPHRASE", PASS)
    out = r.invoke(app, ["snapshot", "create", "--to", str(tmp_path / "s.snap")])
    assert out.exit_code == 0 and "Encrypted snapshot written" in out.output
