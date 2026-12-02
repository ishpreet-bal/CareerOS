"""M4: simulation harness over >= 100 objectives, calibration report, exploration policy."""

from __future__ import annotations

from pathlib import Path

from typer.testing import CliRunner

from careeros.cli.main import app
from careeros.core.config import AppConfig
from careeros.evaluation.harness import run_evaluation
from careeros.routing.complexity import ComplexityEstimate
from careeros.routing.router import Router
from careeros.routing.stats import RoutingStatsRepository


def test_harness_over_100_objectives_is_reproducible(cfg: AppConfig) -> None:
    a = run_evaluation(cfg, objectives=102, seed=7)
    b = run_evaluation(cfg, objectives=102, seed=7)
    assert len(a.outcomes) == 102
    assert {p.playbook for p in a.playbooks} == {
        "job_triage", "company_research", "demo_application_package"
    }  # fmt: skip
    assert [o.status for o in a.outcomes] == [o.status for o in b.outcomes]
    assert [round(o.cost_usd, 8) for o in a.outcomes] == [round(o.cost_usd, 8) for o in b.outcomes]
    assert all(p.success_rate >= 0.7 for p in a.playbooks)
    assert a.brier is not None and 0 <= a.brier <= 1 and a.calibration
    assert set(a.suggested_tier_skill) <= {1, 2, 3}
    md = a.markdown()
    assert "Routing-prior calibration" in md and "102 simulated objectives" in md


def test_harness_never_touches_the_users_database(cfg: AppConfig, data_dir: Path) -> None:
    run_evaluation(cfg, objectives=3, seed=1)
    assert not data_dir.exists()  # the configured data dir was never created


def _route(cfg: AppConfig, ctx_db: object, key: str | None, priority: str = "normal") -> str:
    router = Router(cfg, RoutingStatsRepository(ctx_db))  # type: ignore[arg-type]
    d = router.route(
        "research.company",
        priority,
        ComplexityEstimate(0.2, "low", {}),
        10.0,
        explore_key=key,
    )
    assert d.choice is not None
    return f"{d.choice.model_id}/{d.choice.effort}"


def test_exploration_is_opt_in_bounded_and_safe(cfg: AppConfig, ctx: object) -> None:
    db = ctx.db  # type: ignore[attr-defined]
    keys = [f"task:{i}:a1" for i in range(400)]
    base = {_route(cfg, db, k) for k in keys}
    assert len(base) == 1  # off by default: always the cheapest feasible option
    on = cfg.model_copy(
        update={"routing": cfg.routing.model_copy(update={"exploration_enabled": True})}
    )
    choices = [_route(on, db, k) for k in keys]
    explored = [c for c in choices if c not in base]
    assert 0 < len(explored) / len(keys) < 0.12  # ~5% rate
    assert choices == [_route(on, db, k) for k in keys]  # deterministic per key
    assert {_route(on, db, k, "high") for k in keys} == base  # never for high/critical
    router = Router(on, RoutingStatsRepository(db))
    d = router.route("research.company", "normal", ComplexityEstimate(0.2, "low", {}), 10.0,
                     explore_key=next(k for k, c in zip(keys, choices, strict=True)
                                      if c not in base))  # fmt: skip
    assert d.choice is not None and d.choice.meets_floor and d.choice.within_budget
    assert d.extra.get("explored") is True


def test_eval_cli(cfg: AppConfig, tmp_path: Path) -> None:
    out = tmp_path / "report.md"
    res = CliRunner().invoke(app, ["eval", "--objectives", "6", "--out", str(out)])
    assert res.exit_code == 0, res.output
    assert "Routing-prior calibration" in out.read_text()
