"""Golden-set simulation harness and routing-prior calibration (M4).

``run_evaluation`` runs many seeded synthetic objectives through the real Career Manager
(mock models, simulated costs) in a **throwaway data directory** - it never touches your
database - and reports outcome, cost and quality per playbook, plus a calibration of the
routing priors in ``config/routing.yaml`` against what the simulated models actually did.

Calibration: for each (task type, complexity bucket, model, effort) with history, the
router's *prior* acceptance probability (at the bucket's typical complexity) is compared
with the observed acceptance rate. The report gives the Brier score, the weighted
calibration error, and for each tier the ``tier_skill`` value that would best fit the
observations (grid search). Priors are starting guesses (architecture section 14); this
is how to tune them - by editing ``routing.yaml`` yourself.
"""

from __future__ import annotations

import random
import statistics
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, cast

from careeros.context import open_context_at
from careeros.core.config import AppConfig, Effort
from careeros.llm.adapters.mock import MockAdapter
from careeros.manager.manager import CareerManager, ObjectiveRequest
from careeros.routing.router import Router
from careeros.routing.stats import RoutingStatsRepository

BUCKET_COMPLEXITY = {"low": 0.17, "mid": 0.5, "high": 0.83}
PLAYBOOK_MIX = ("job_triage", "company_research", "demo_application_package")
_COMPANIES = ["Northwind", "Contoso", "Fabrikam", "Tailspin", "Litware", "Adatum", "Proseware"]
_ROLES = ["Machine Learning", "Software Engineering", "Embedded Firmware", "Data Science"]
_SKILLS = ["Python", "PyTorch", "C", "C++", "SQL", "Docker", "Rust", "FreeRTOS", "React"]


@dataclass
class ObjectiveOutcome:
    playbook: str
    objective_id: int
    status: str
    cost_usd: float
    calls: int
    retries: int
    escalations: int
    approvals: int
    quality: float | None


@dataclass
class PlaybookStats:
    playbook: str
    runs: int
    done: int
    success_rate: float
    mean_cost: float
    p95_cost: float
    cost_per_success: float | None
    mean_calls: float
    retries: int
    escalations: int
    approvals: int
    mean_quality: float | None


@dataclass
class CalibrationRow:
    task_type: str
    bucket: str
    model_id: str
    effort: str
    attempts: int
    observed: float
    predicted: float


@dataclass
class EvaluationReport:
    objectives: int
    seed: int
    exploration: bool
    outcomes: list[ObjectiveOutcome] = field(default_factory=list)
    playbooks: list[PlaybookStats] = field(default_factory=list)
    calibration: list[CalibrationRow] = field(default_factory=list)
    brier: float | None = None
    calibration_error: float | None = None
    suggested_tier_skill: dict[int, float] = field(default_factory=dict)
    current_tier_skill: dict[int, float] = field(default_factory=dict)

    def markdown(self) -> str:
        lines = [
            f"# CareerOS evaluation: {self.objectives} simulated objectives (seed {self.seed}"
            f"{', exploration on' if self.exploration else ''})",
            "",
            "All model calls simulated (mock adapter); costs are simulated.",
            "",
            "| Playbook | Runs | Done | Success | Mean $ | p95 $ | $/success | Calls | "
            "Retries | Escalations | Approvals | Quality |",
            "|---|---|---|---|---|---|---|---|---|---|---|---|",
        ]
        for p in self.playbooks:
            cps = f"{p.cost_per_success:.4f}" if p.cost_per_success is not None else "n/a"
            q = f"{p.mean_quality:.2f}" if p.mean_quality is not None else "n/a"
            lines.append(
                f"| {p.playbook} | {p.runs} | {p.done} | {p.success_rate:.0%} | "
                f"{p.mean_cost:.4f} | {p.p95_cost:.4f} | {cps} | {p.mean_calls:.1f} | "
                f"{p.retries} | {p.escalations} | {p.approvals} | {q} |"
            )
        lines += ["", "## Routing-prior calibration", ""]
        if self.brier is not None:
            lines.append(
                f"Brier score {self.brier:.4f}; weighted calibration error "
                f"{self.calibration_error:.4f} over {len(self.calibration)} cells."
            )
        lines += [
            "",
            "| Task type | Bucket | Model | Effort | Attempts | Observed | Prior |",
            "|---|---|---|---|---|---|---|",
        ]
        for r in sorted(self.calibration, key=lambda r: -r.attempts):
            lines.append(
                f"| {r.task_type} | {r.bucket} | {r.model_id} | {r.effort} | {r.attempts} | "
                f"{r.observed:.2f} | {r.predicted:.2f} |"
            )
        if self.suggested_tier_skill:
            lines += ["", "Suggested `tier_skill` (best fit; current in brackets):", ""]
            for tier, v in sorted(self.suggested_tier_skill.items()):
                lines.append(f"- tier {tier}: {v:.2f} [{self.current_tier_skill.get(tier)}]")
            lines += [
                "",
                "Edit `config/routing.yaml` to adopt them; nothing is changed automatically.",
            ]
        return "\n".join(lines) + "\n"


def _inputs(rng: random.Random, i: int) -> tuple[str, dict[str, Any]]:
    company = rng.choice(_COMPANIES)
    role = rng.choice(_ROLES)
    skills = rng.sample(_SKILLS, 3)
    text = (
        f"{company} (synthetic) is hiring a {role} intern (case {i}). Requirements: "
        f"{', '.join(skills)}. You will build and test production systems and write "
        f"clear documentation. Mentorship from senior engineers."
    )
    return company, {"company": company, "job_title": f"{role} Intern", "text": text}


def _config_for_eval(cfg: AppConfig, exploration: bool) -> AppConfig:
    budgets = cfg.budgets.model_copy(
        update={"simulated_monthly_usd": 1_000.0, "session_simulated_usd": 1_000.0}
    )
    routing = cfg.routing.model_copy(update={"exploration_enabled": exploration})
    storage = cfg.storage.model_copy(update={"dataset_kind": "synthetic"})
    return cfg.model_copy(update={"budgets": budgets, "routing": routing, "storage": storage})


def run_evaluation(
    cfg: AppConfig,
    *,
    objectives: int = 100,
    seed: int = 0,
    exploration: bool = False,
    mix: tuple[str, ...] = PLAYBOOK_MIX,
    workdir: Path | None = None,
) -> EvaluationReport:
    rng = random.Random(seed)  # noqa: S311 - simulation
    ecfg = _config_for_eval(cfg, exploration)
    report = EvaluationReport(objectives=objectives, seed=seed, exploration=exploration)
    with tempfile.TemporaryDirectory(dir=workdir) as tmp, open_context_at(ecfg, Path(tmp)) as ctx:
        manager = CareerManager(ctx, adapter=MockAdapter())
        for i in range(objectives):
            kind = mix[i % len(mix)]
            company, inputs = _inputs(rng, i)
            oid = manager.submit(
                ObjectiveRequest(title=f"{kind} {company} #{i}", kind=kind, inputs=inputs)
            )
            summary = manager.run(oid)
            row = ctx.db.query_one(
                "SELECT COUNT(*) AS n, COALESCE(SUM(cost_usd),0) AS usd FROM model_calls"
                " WHERE objective_id=?",
                (oid,),
            )
            decisions = [
                r["decision"]
                for r in ctx.db.query(
                    "SELECT decision FROM manager_decisions WHERE objective_id=?", (oid,)
                )
            ]
            quality = _accepted_quality(ctx, oid)
            report.outcomes.append(
                ObjectiveOutcome(
                    playbook=kind,
                    objective_id=oid,
                    status=summary.status.value,
                    cost_usd=float(row["usd"]) if row else 0.0,
                    calls=int(row["n"]) if row else 0,
                    retries=sum(d in ("retry_same", "retry_with_feedback") for d in decisions),
                    escalations=sum(d in ("escalate_effort", "escalate_tier") for d in decisions),
                    approvals=sum(d == "request_user" for d in decisions)
                    + len(manager.pending_requests(oid)),
                    quality=quality,
                )
            )
        report.playbooks = _aggregate(report.outcomes)
        _calibrate(ctx, ecfg, report)
    return report


def _accepted_quality(ctx: Any, oid: int) -> float | None:
    """Mean reviewer score of accepted results (the simulation's quality signal)."""
    rows = ctx.db.query(
        "SELECT r.score FROM reviews r JOIN tasks t ON t.id = r.task_id"
        " WHERE t.objective_id=? AND r.verdict='accept' AND r.score IS NOT NULL",
        (oid,),
    )
    scores = [float(r["score"]) for r in rows]
    return statistics.fmean(scores) if scores else None


def _aggregate(outcomes: list[ObjectiveOutcome]) -> list[PlaybookStats]:
    out = []
    for name in sorted({o.playbook for o in outcomes}):
        group = [o for o in outcomes if o.playbook == name]
        costs = sorted(o.cost_usd for o in group)
        done = [o for o in group if o.status == "done"]
        qualities = [o.quality for o in group if o.quality is not None]
        out.append(
            PlaybookStats(
                playbook=name,
                runs=len(group),
                done=len(done),
                success_rate=len(done) / len(group),
                mean_cost=statistics.fmean(costs),
                p95_cost=costs[min(len(costs) - 1, int(0.95 * len(costs)))],
                cost_per_success=(sum(costs) / len(done)) if done else None,
                mean_calls=statistics.fmean(o.calls for o in group),
                retries=sum(o.retries for o in group),
                escalations=sum(o.escalations for o in group),
                approvals=sum(o.approvals for o in group),
                mean_quality=statistics.fmean(qualities) if qualities else None,
            )
        )
    return out


def _calibrate(ctx: Any, cfg: AppConfig, report: EvaluationReport) -> None:
    router = Router(cfg, RoutingStatsRepository(ctx.db))
    profiles = {m.id: m for m in cfg.models}
    rows = ctx.db.query("SELECT * FROM routing_stats WHERE attempts > 0")
    cells: list[tuple[CalibrationRow, int]] = []
    for r in rows:
        prof = profiles.get(r["model_id"])
        if prof is None:
            continue
        cx = BUCKET_COMPLEXITY.get(r["complexity_bucket"], 0.5)
        pred = router.prior_p(prof, r["effort"], cx)
        cell = CalibrationRow(
            task_type=r["task_type"],
            bucket=r["complexity_bucket"],
            model_id=r["model_id"],
            effort=r["effort"],
            attempts=int(r["attempts"]),
            observed=int(r["accepts"]) / int(r["attempts"]),
            predicted=round(pred, 4),
        )
        cells.append((cell, prof.tier))
    report.calibration = [c for c, _ in cells]
    total = sum(c.attempts for c in report.calibration)
    if not total:
        return
    report.brier = (
        sum(
            c.attempts * (c.observed * (1 - c.predicted) ** 2 + (1 - c.observed) * c.predicted**2)
            for c in report.calibration
        )
        / total
    )
    report.calibration_error = (
        sum(c.attempts * abs(c.observed - c.predicted) for c in report.calibration) / total
    )
    rc = cfg.routing
    report.current_tier_skill = dict(rc.tier_skill)
    for tier in sorted({t for _, t in cells}):
        mine = [c for c, t in cells if t == tier]
        best_s, best_err = rc.tier_skill.get(tier, 0.5), float("inf")
        for step in range(30, 101):
            s = step / 100
            err = 0.0
            for cell in mine:
                skill = s + rc.effort_bonus.get(cast(Effort, cell.effort), 0.0)
                gap = max(0.0, BUCKET_COMPLEXITY[cell.bucket] - skill)
                p = min(0.97, max(0.05, 0.97 - 1.5 * gap))
                err += cell.attempts * (p - cell.observed) ** 2
            if err < best_err - 1e-12:
                best_s, best_err = s, err
        report.suggested_tier_skill[tier] = best_s
