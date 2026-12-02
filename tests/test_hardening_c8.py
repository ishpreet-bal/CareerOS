"""C8 (audit L6): failure injection on every worker-failure path.

Each test injects an unexpected exception at a different point of a task attempt and
checks the same invariants: the run is not crashed, the other workers are not disturbed,
no budget reservation stays held, no model call stays in flight, the failure is recorded
as a ``worker_error`` decision, and the task is retried (bounded) to completion.
"""

from __future__ import annotations

import sqlite3
from typing import Any

import pytest

from careeros.context import AppContext
from careeros.domain.models import ObjectiveStatus, Task
from careeros.llm.adapters.mock import MockAdapter
from careeros.manager.manager import CareerManager, ObjectiveRequest
from careeros.manager.plans import PlaybookLibrary
from careeros.simulation import later
from careeros.workers.generic import ModelStepWorker, default_registry
from tests.m2_helpers import calls, decisions, task_by_step
from tests.m3_helpers import Probe, book, model_step, probe_manager, probe_step


def _invariants(ctx: AppContext) -> None:
    held = ctx.db.query("SELECT id FROM budget_reservations WHERE status='held'")
    assert held == [], "a reservation was leaked"
    assert calls(ctx, status="in_flight") == [], "a model call was left in flight"


def _submit(m: CareerManager, kind: str) -> int:
    return m.submit(ObjectiveRequest(title=kind, kind=kind, inputs={"text": "Synthetic text."}))


class _ExplodingAdapter(MockAdapter):
    """Raises a non-model exception (an adapter bug) on the first call for ``step``."""

    def __init__(self, step: str) -> None:
        self.step, self.fired = step, False

    def call(self, profile: Any, request: Any) -> Any:
        if request.simulation.get("step") == self.step and not self.fired:
            self.fired = True
            raise KeyError("adapter bug")
        return super().call(profile, request)


def test_adapter_bug_inside_the_call_releases_everything_and_retries(ctx: AppContext) -> None:
    pb = book(
        "adapter_bug",
        [
            model_step("m", review=False, max_attempts=8, params={"true_complexity": 0.05}),
            probe_step("other"),
        ],
    )
    m = probe_manager(ctx, pb, Probe(), adapter=_ExplodingAdapter("m"))
    oid = _submit(m, "adapter_bug")
    assert m.run(oid).status is ObjectiveStatus.DONE
    _invariants(ctx)
    task = task_by_step(ctx, oid, "m")
    assert task["status"] == "succeeded"
    assert task_by_step(ctx, oid, "other")["status"] == "succeeded"


def test_exception_after_the_model_reply_is_recorded_and_retried(ctx: AppContext) -> None:
    fired: list[int] = []

    def hook(point: str, task: Task) -> None:
        if point == "after_model_response" and task.step == "m" and not fired:
            fired.append(1)
            raise RuntimeError("bug after the reply")

    pb = book(
        "after_reply",
        [
            model_step("m", review=False, max_attempts=8, params={"true_complexity": 0.05}),
            probe_step("other"),
        ],
    )
    m = probe_manager(ctx, pb, Probe(), fault_hook=hook)
    oid = _submit(m, "after_reply")
    assert m.run(oid).status is ObjectiveStatus.DONE
    _invariants(ctx)
    task = task_by_step(ctx, oid, "m")
    assert task["status"] == "succeeded" and task["attempt"] >= 2
    assert decisions(ctx, task["id"]).count("worker_error") == 1
    # The first reply was settled (paid for) before the bug; the retry is a new call.
    statuses = [r["status"] for r in calls(ctx, task_id=task["id"], purpose="task")]
    assert statuses[0] == "ok" and len(statuses) >= 2


class _BrokenRequestWorker(ModelStepWorker):
    def __init__(self, times: int) -> None:
        self.left = times

    def build_request(self, step: Any) -> Any:
        if self.left > 0:
            self.left -= 1
            raise ValueError("cannot build the prompt")
        return super().build_request(step)


@pytest.mark.parametrize("times", [1, 99])
def test_exception_before_any_call_is_bounded(ctx: AppContext, times: int) -> None:
    reg = default_registry()
    reg.add_model(_BrokenRequestWorker(times))
    pb = book(
        "prompt_bug",
        [
            model_step("m", review=False, max_attempts=8, params={"true_complexity": 0.05}),
            probe_step("p"),
        ],
    )
    from tests.m3_helpers import ProbeWorker

    reg.add_deterministic(ProbeWorker(Probe()))
    m = CareerManager(ctx, workers=reg, playbooks=PlaybookLibrary([pb]), adapter=MockAdapter())
    oid = _submit(m, "prompt_bug")
    m.run(oid)
    _invariants(ctx)
    task = task_by_step(ctx, oid, "m")
    assert task_by_step(ctx, oid, "p")["status"] == "succeeded"
    if times == 1:
        assert task["status"] == "succeeded"
    else:
        assert task["status"] == "failed"
        assert task["attempt"] == 8
        assert calls(ctx, task_id=task["id"]) == []  # never reached the gateway


def test_failure_to_record_a_worker_error_leaves_the_task_for_recovery(
    ctx: AppContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    probe = Probe()
    pb = book("double_fault", [probe_step("bad", raise_times=1), probe_step("good")])
    m = probe_manager(ctx, pb, probe)

    def fail(*_: Any, **__: Any) -> None:
        raise sqlite3.OperationalError("disk I/O error")

    monkeypatch.setattr(CareerManager, "_worker_failed", fail)
    oid = _submit(m, "double_fault")
    summary = m.run(oid)  # must not raise
    assert summary.status is not ObjectiveStatus.FAILED
    assert task_by_step(ctx, oid, "good")["status"] == "succeeded"
    bad = task_by_step(ctx, oid, "bad")
    assert bad["status"] == "running"  # still leased: nothing half-written
    assert any("left for lease recovery" in e for e in m.events)

    monkeypatch.undo()
    resumed = probe_manager(ctx, pb, probe, clock=later(10))  # after the lease expired
    assert resumed.run(oid).status is ObjectiveStatus.DONE
    bad = task_by_step(ctx, oid, "bad")
    assert bad["status"] == "succeeded"
    assert "recover" in decisions(ctx, bad["id"])
    _invariants(ctx)
