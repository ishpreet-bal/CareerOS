"""C8: failure-injection tests for worker-failure / T2 / recovery / heartbeat paths (audit
L6) and a deterministic version of the heartbeat-halt test (T1).

Time-sensitive decisions (lease expiry, halt-after) are driven by a manual clock the test
advances, so the outcome does not depend on scheduler timing.
"""

from __future__ import annotations

import sqlite3
from typing import Any

import pytest

from careeros.context import AppContext
from careeros.cost.budget import BudgetManager
from careeros.llm.gateway import ModelGateway
from careeros.manager.manager import CareerManager, LeaseState
from careeros.manager.plans import Playbook, PlaybookLibrary
from tests.m2_helpers import calls, decisions, task_by_step
from tests.phase_b_helpers import (
    BlockingAdapter,
    ManualClock,
    done,
    ledger_consistent,
    one_step_book,
    start_manager,
    submit,
    wait_for,
    with_limits,
)


def _held(ctx: AppContext) -> int:
    return int(
        ctx.db.query_one("SELECT COUNT(*) AS n FROM budget_reservations WHERE status='held'")["n"]
    )


def _two_step_book() -> PlaybookLibrary:
    return PlaybookLibrary(
        [
            Playbook.model_validate(
                {
                    "name": "hb",
                    "plan": {
                        "steps": [
                            {
                                "id": "m",
                                "worker": "model_step",
                                "task_type": "research.company",
                                "output": {"required": ["summary"]},
                            },
                            {
                                "id": "after",
                                "worker": "extract_keywords",
                                "mode": "deterministic",
                                "task_type": "job.normalize",
                                "depends_on": ["m"],
                            },
                        ]
                    },
                }
            )
        ]
    )


# ====================================================================== T1 complement
def test_a_reply_after_lease_expiry_is_late_on_the_lease_clock(
    ctx: AppContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The complementary case the old wall-clock test could only hit by accident: the
    reply arrives after the lease has expired, so it is recorded as late, never used."""
    ctx.config = with_limits(
        ctx.config, lease_seconds=4, heartbeat_seconds=0.02, lease_safety_margin_seconds=1.5
    )
    monkeypatch.setattr(CareerManager, "_renew_leases", lambda self, db, s, st: False)
    clock = ManualClock()
    lib = _two_step_book()
    slow = BlockingAdapter({"m"}, timeout=30)
    oid = submit(CareerManager(ctx, playbooks=lib), "hb")
    t, box, lost = start_manager(ctx, oid, adapter=slow, playbooks=lib, clock=clock)
    assert slow.entered.wait(10)
    clock.advance(4.0)  # past halt_after and past lease expiry
    assert wait_for(lost)
    slow.release.set()
    t.join(30)
    assert "error" not in box
    [row] = calls(ctx, purpose="task")
    assert row["status"] == "late"
    assert _held(ctx) == 0


# ====================================================================== L6: T2 failure
def test_a_database_error_at_t2_abandons_the_call_and_retries_the_task(
    ctx: AppContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = BudgetManager.settle_in
    fired: list[bool] = []

    def failing(c: Any, rid: int, cost: float) -> None:
        if not fired:
            fired.append(True)
            raise sqlite3.OperationalError("disk I/O error (injected)")
        real(c, rid, cost)

    monkeypatch.setattr(BudgetManager, "settle_in", staticmethod(failing))
    lib = one_step_book()
    m = CareerManager(ctx, playbooks=lib)
    oid = submit(m)
    summary = m.run(oid)
    assert fired and summary.status.value == "done"
    tid = task_by_step(ctx, oid, "m")["id"]
    assert "worker_error" in decisions(ctx, tid)
    statuses = [r["status"] for r in calls(ctx, purpose="task")]
    assert statuses[0] == "abandoned" and statuses[-1] == "ok"  # T2 rolled back as a unit
    assert "in_flight" not in statuses
    assert _held(ctx) == 0
    spent, total = ledger_consistent(ctx, oid)
    assert spent == pytest.approx(total)  # the abandoned call is charged its reservation


# ====================================================================== L6: _worker_failed
def test_a_worker_failure_that_cannot_be_recorded_halts_and_recovery_finishes(
    ctx: AppContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    ctx.config = with_limits(ctx.config, lease_seconds=4, heartbeat_seconds=0.02)
    clock = ManualClock()
    lib = one_step_book()

    def boom(self: CareerManager, objective_id: int, fence: Any) -> str:
        raise RuntimeError("worker bug (injected)")

    def no_db(self: ModelGateway, c: Any, rows: Any, reason: str) -> int:
        raise sqlite3.OperationalError("database is locked (injected)")

    monkeypatch.setattr(CareerManager, "_execute_claimed", boom)
    monkeypatch.setattr(ModelGateway, "abandon_calls_in", no_db)
    m = CareerManager(ctx, playbooks=lib, clock=clock)
    oid = submit(m)
    summary = m.run(oid)  # does not raise
    assert summary.stop_reason is not None
    assert summary.stop_reason.startswith("halted: database error while recording a worker failure")
    task = task_by_step(ctx, oid, "m")
    assert task["status"] == "running"  # nothing was half-recorded
    assert "worker_error" not in decisions(ctx, task["id"])
    sess = ctx.db.query_one("SELECT * FROM execution_sessions ORDER BY rowid DESC LIMIT 1")
    assert sess["ended_at"] is None  # its leases must expire before anyone takes over
    monkeypatch.undo()
    early = CareerManager(ctx, playbooks=lib, clock=clock)
    early._recover(oid, "probe")
    assert task_by_step(ctx, oid, "m")["status"] == "running"  # lease still valid: untouched
    clock.advance(5)  # past the lease
    resumed = CareerManager(ctx, playbooks=lib, clock=clock)
    assert resumed.run(oid).status.value == "done"
    assert decisions(ctx, task["id"]).count("recover") == 1
    assert _held(ctx) == 0


# ====================================================================== L6: recovery
def test_a_database_error_during_takeover_leaves_the_task_untouched(
    ctx: AppContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    ctx.config = with_limits(ctx.config, lease_seconds=2, heartbeat_seconds=0.02)
    lib = one_step_book()
    m = CareerManager(ctx, playbooks=lib)
    oid = submit(m)
    task = ctx.orchestration.list_tasks(oid)[0]
    dead = ctx.orchestration.start_session()
    fence = m._claim(task, dead)
    assert fence is not None
    ctx.orchestration.end_session(dead, "killed (simulated)")
    before = task_by_step(ctx, oid, "m")
    real = ModelGateway.abandon_calls_in
    fired: list[bool] = []

    def failing(self: ModelGateway, c: Any, rows: Any, reason: str) -> int:
        if not fired:
            fired.append(True)
            raise sqlite3.OperationalError("disk I/O error (injected)")
        return real(self, c, rows, reason)

    monkeypatch.setattr(ModelGateway, "abandon_calls_in", failing)
    with pytest.raises(sqlite3.OperationalError):
        CareerManager(ctx, playbooks=lib)._recover(oid, "rescuer")
    after = task_by_step(ctx, oid, "m")
    for k in ("status", "lease_owner", "attempt", "owner_generation"):
        assert after[k] == before[k]  # the takeover transaction rolled back as a unit
    assert "recover" not in decisions(ctx, after["id"])
    assert CareerManager(ctx, playbooks=lib).run(oid).status.value == "done"
    assert decisions(ctx, after["id"]).count("recover") == 1


# ====================================================================== L6: heartbeat
@pytest.mark.filterwarnings("ignore::pytest.PytestUnhandledThreadExceptionWarning")
def test_a_heartbeat_thread_that_dies_halts_the_session(
    ctx: AppContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    ctx.config = with_limits(ctx.config, lease_seconds=4, heartbeat_seconds=0.02)

    def dies(self: CareerManager, db: Any, s: str, st: LeaseState) -> bool:
        raise RuntimeError("heartbeat bug (injected)")

    monkeypatch.setattr(CareerManager, "_renew_leases", dies)
    lib = _two_step_book()
    slow = BlockingAdapter({"m"}, timeout=30)
    oid = submit(CareerManager(ctx, playbooks=lib), "hb")
    t, box, lost = start_manager(ctx, oid, adapter=slow, playbooks=lib)
    assert slow.entered.wait(10)
    assert wait_for(lost)  # never fails silently
    slow.release.set()
    t.join(30)
    assert "error" not in box
    assert box["summary"].stop_reason == "halted: lease renewal failed"
    assert task_by_step(ctx, oid, "after")["status"] == "pending"
    monkeypatch.undo()
    assert CareerManager(ctx, playbooks=lib).run(oid).status.value == "done"
    assert done(ctx, oid)
