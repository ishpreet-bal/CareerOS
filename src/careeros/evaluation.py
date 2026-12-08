"""Evaluation harness (M4): many seeded simulated objectives -> calibration and
cost/quality report. Runs in a throwaway synthetic database; all model calls are mock.

The numbers describe the *mock* models' simulated behaviour. They exercise the
measurement, not real model quality: any routing prior or threshold tuned from them stays
UNCALIBRATED until real (approved) providers are measured the same way.
"""

from __future__ import annotations

import statistics
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from careeros.context import AppContext, open_context_at
from careeros.core.config import AppConfig
from careeros.llm.adapters.mock import MockAdapter
from careeros.manager.manager import CareerManager, ObjectiveRequest
from careeros.synthetic import seed_synthetic

POSTINGS = [
    "Machine learning intern. Build Python data pipelines, train PyTorch models, evaluate "
    "accuracy and deploy embedded inference on microcontrollers.",
    "Embedded software intern. Write C firmware for sensors on an RTOS; test drivers on "
    "hardware; Python tooling a plus.",
    "Software engineering intern. Build REST APIs in Go and TypeScript, write tests, and "
    "improve CI pipelines on Linux.",
    "Data science co-op. Analyse product data with SQL and pandas; build dashboards; "
    "present findings to the team.",
    "Computer vision intern. Train detection models with PyTorch and OpenCV; label data; "
    "measure precision and recall.",
]
_BUCKETS = [(0.0, 0.5), (0.5, 0.7), (0.7, 0.8), (0.8, 0.9), (0.9, 1.01)]


@dataclass
class EvalReport:
    runs: int
    statuses: dict[str, int]
    cost_per_objective: dict[str, float]
    calls_per_objective: float
    groups: list[dict[str, Any]] = field(default_factory=list)
    buckets: list[dict[str, Any]] = field(default_factory=list)
    brier: float | None = None
    ece: float | None = None


def _collect(
    ctx: AppContext, runs: int, statuses: dict[str, int], costs: list[float]
) -> EvalReport:
    calls = ctx.db.query_one("SELECT COUNT(*) AS n FROM model_calls WHERE cache_hit=0")
    # One observation per model-produced result: (self-reported confidence, accepted?),
    # where accepted means it became the task's accepted result (after review).
    rows = ctx.db.query(
        "SELECT t.task_type, COALESCE(json_extract(r.metrics,'$.model_id'),'deterministic')"
        " AS model_id, COALESCE(json_extract(r.metrics,'$.effort'),'-') AS effort,"
        " r.confidence, (t.accepted_result_id = r.id) AS accepted"
        " FROM task_results r JOIN tasks t ON t.id = r.task_id"
    )
    groups: dict[tuple[str, str, str], list[tuple[float, int]]] = {}
    obs: list[tuple[float, int]] = []
    for r in rows:
        if r["model_id"] == "deterministic":
            continue
        key = (r["task_type"], r["model_id"], r["effort"])
        o = (float(r["confidence"]), int(bool(r["accepted"])))
        groups.setdefault(key, []).append(o)
        obs.append(o)
    out_groups = []
    for (tt, model, effort), xs in sorted(groups.items()):
        conf = statistics.fmean(c for c, _ in xs)
        acc = statistics.fmean(a for _, a in xs)
        out_groups.append(
            {
                "task_type": tt,
                "model": model,
                "effort": effort,
                "results": len(xs),
                "mean_confidence": round(conf, 3),
                "accept_rate": round(acc, 3),
                "overconfidence": round(conf - acc, 3),
            }
        )
    buckets = []
    ece = 0.0
    for lo, hi in _BUCKETS:
        xs = [o for o in obs if lo <= o[0] < hi]
        if not xs:
            continue
        conf = statistics.fmean(c for c, _ in xs)
        acc = statistics.fmean(a for _, a in xs)
        ece += len(xs) / len(obs) * abs(conf - acc)
        buckets.append(
            {
                "range": f"{lo:.1f}-{min(hi, 1.0):.1f}",
                "n": len(xs),
                "mean_confidence": round(conf, 3),
                "accept_rate": round(acc, 3),
            }
        )
    brier = statistics.fmean((c - a) ** 2 for c, a in obs) if obs else None
    return EvalReport(
        runs=runs,
        statuses=statuses,
        cost_per_objective={
            "mean": round(statistics.fmean(costs), 5) if costs else 0.0,
            "p50": round(statistics.median(costs), 5) if costs else 0.0,
            "max": round(max(costs), 5) if costs else 0.0,
        },
        calls_per_objective=round(int(calls["n"] if calls else 0) / max(1, runs), 2),
        groups=out_groups,
        buckets=buckets,
        brier=round(brier, 4) if brier is not None else None,
        ece=round(ece, 4) if obs else None,
    )


def run(config: AppConfig, runs: int = 100, *, data_dir: Path | None = None) -> EvalReport:
    if runs < 1:
        raise ValueError("runs must be >= 1")
    cfg = config.model_copy(
        update={
            "storage": config.storage.model_copy(update={"dataset_kind": "synthetic"}),
            "budgets": config.budgets.model_copy(
                update={
                    "simulated_monthly_usd": max(config.budgets.simulated_monthly_usd, runs * 2.0)
                }
            ),
        }
    )
    with tempfile.TemporaryDirectory(prefix="careeros-eval-") as tmp:
        base = data_dir or Path(tmp)
        with open_context_at(cfg, base) as ctx:
            seed_synthetic(ctx)
            statuses: dict[str, int] = {}
            costs: list[float] = []
            for i in range(runs):
                m = CareerManager(ctx, adapter=MockAdapter())
                text = POSTINGS[i % len(POSTINGS)] + f" (posting {i})"
                oid = m.submit(
                    ObjectiveRequest(
                        title=f"eval {i}",
                        kind="demo_application_package",
                        inputs={
                            "company": f"Synthetic Co {i % 7}",
                            "job_title": "Intern",
                            "text": text,
                        },
                    )
                )
                s = m.run(oid)
                statuses[s.status.value] = statuses.get(s.status.value, 0) + 1
                row = ctx.db.query_one(
                    "SELECT COALESCE(SUM(cost_usd),0) AS c FROM model_calls WHERE objective_id=?",
                    (oid,),
                )
                costs.append(float(row["c"]) if row else 0.0)
            return _collect(ctx, runs, statuses, costs)


def format_report(r: EvalReport) -> str:
    lines = [
        f"Evaluation over {r.runs} simulated objectives (mock models; numbers are UNCALIBRATED",
        "for real providers).",
        "",
        "Outcomes: " + ", ".join(f"{k}={v}" for k, v in sorted(r.statuses.items())),
        f"Simulated cost per objective: mean ${r.cost_per_objective['mean']:.5f}, "
        f"median ${r.cost_per_objective['p50']:.5f}, max ${r.cost_per_objective['max']:.5f}",
        f"Model calls per objective (excluding cache hits): {r.calls_per_objective}",
        f"Calibration: Brier {r.brier}, expected calibration error {r.ece}",
        "",
        "Confidence bucket  n     mean conf  accept rate",
    ]
    for b in r.buckets:
        lines.append(f"{b['range']:17}  {b['n']:<5} {b['mean_confidence']:<10} {b['accept_rate']}")
    lines += ["", "task_type / model / effort                       n    conf   accept  over"]
    for g in r.groups:
        name = f"{g['task_type']} / {g['model']} / {g['effort']}"
        lines.append(
            f"{name[:46]:46} {g['results']:<4} {g['mean_confidence']:<6} "
            f"{g['accept_rate']:<7} {g['overconfidence']:+.3f}"
        )
    return "\n".join(lines)
