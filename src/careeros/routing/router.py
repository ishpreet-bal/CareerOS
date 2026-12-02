"""Model and reasoning-effort selection for one subtask.

For each enabled (model, effort) pair that is capable of the task, the router estimates

* ``p``   — probability the result is accepted, from a Beta posterior: a prior based on
            the tier's configured skill vs. task complexity, updated by historical outcomes;
* ``c``   — estimated cost of one call;
* ``E``   — expected cost *to reach an accepted result*, including retries and escalation:
            ``E_i = c_i + (1 - p_i) * E_next(i)``, where ``next(i)`` is the cheapest-to-success
            option with a higher ``p`` (the escalation target). The strongest option repeats
            until success: ``E_top = c_top / p_top``.

It chooses the minimum ``E`` among candidates with ``p >= quality_floor(priority)`` and
``c <= remaining budget``. If no candidate meeting the floor fits the budget, a critical
task (configurable) returns ``needs_approval`` instead of being downgraded; other tasks may
be explicitly *degraded* and the degradation is recorded.

The router is pure code: it never calls a model to choose a model, and it knows nothing
about specific providers or model names.
"""

from __future__ import annotations

import hashlib
from dataclasses import asdict, dataclass, field
from typing import Any, Literal, cast

from careeros.core.config import EFFORT_ORDER, AppConfig, Effort, ModelProfile, Priority
from careeros.cost.pricing import (
    call_cost_usd,
    expected_output_tokens,
    output_cap_tokens,
    reservation_usd,
)
from careeros.routing.complexity import ComplexityEstimate
from careeros.routing.stats import RoutingStatsRepository

RouteStatus = Literal["routed", "degraded", "approved_downgrade", "needs_approval", "no_candidate"]
Escalation = Literal["effort", "tier"]


@dataclass(frozen=True)
class Candidate:
    model_id: str
    tier: int
    effort: Effort
    p_accept: float
    est_cost_usd: float  # expected cost of one call (drives the choice)
    expected_cost_usd: float = 0.0
    #: Worst-case cost at the output cap: what the gateway reserves (drives affordability).
    reserve_usd: float = 0.0
    history_attempts: int = 0
    meets_floor: bool = False
    within_budget: bool = False


@dataclass(frozen=True)
class RouteDecision:
    status: RouteStatus
    choice: Candidate | None
    candidates: list[Candidate]
    task_type: str
    priority: str
    complexity: float
    bucket: str
    quality_floor: float
    budget_available_usd: float
    reason: str
    escalation: Escalation | None = None
    extra: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["candidates"] = [_round(asdict(c)) for c in self.candidates]
        d["choice"] = _round(asdict(self.choice)) if self.choice else None
        return d


def _round(d: dict[str, Any]) -> dict[str, Any]:
    return {k: round(v, 6) if isinstance(v, float) else v for k, v in d.items()}


class Router:
    def __init__(self, config: AppConfig, stats: RoutingStatsRepository) -> None:
        self.config = config
        self.stats = stats

    # ---------------------------------------------------------------- estimates
    def prior_p(self, profile: ModelProfile, effort: Effort, complexity: float) -> float:
        rc = self.config.routing
        skill = rc.tier_skill.get(profile.tier, 0.5) + rc.effort_bonus.get(effort, 0.0)
        return min(0.97, max(0.05, 0.97 - 1.5 * max(0.0, complexity - skill)))

    def posterior_p(
        self, task_type: str, bucket: str, profile: ModelProfile, effort: Effort, complexity: float
    ) -> tuple[float, int, float, float]:
        prior = self.prior_p(profile, effort, complexity)
        k = self.config.routing.prior_strength
        alpha, beta = k * prior, k * (1 - prior)
        row = self.stats.get(task_type, bucket, profile.id, effort)
        attempts = row.attempts if row else 0
        accepts = row.accepts if row else 0
        p = (alpha + accepts) / (alpha + beta + attempts)
        return p, attempts, alpha, beta

    def est_cost(
        self, profile: ModelProfile, task_type: str, effort: Effort, input_tokens: int | None
    ) -> float:
        policy = self.config.routing.policy(task_type)
        in_tok = input_tokens if input_tokens is not None else policy.expected_input_tokens
        return call_cost_usd(
            profile, in_tok, expected_output_tokens(self.config, task_type, effort)
        )

    def reserve_cost(
        self, profile: ModelProfile, task_type: str, effort: Effort, input_tokens: int | None
    ) -> float:
        """Must match what the gateway will reserve for this call."""
        policy = self.config.routing.policy(task_type)
        in_tok = input_tokens if input_tokens is not None else policy.expected_input_tokens
        cap = output_cap_tokens(self.config, task_type, effort)
        return reservation_usd(self.config, profile, in_tok, cap)

    # ---------------------------------------------------------------- candidates
    def _efforts(self, profile: ModelProfile, default: Effort) -> list[Effort]:
        floor = EFFORT_ORDER.index(default)
        effs = [e for e in profile.effort_levels if EFFORT_ORDER.index(e) >= floor]
        return effs or [profile.max_effort()]

    def candidates(
        self,
        task_type: str,
        complexity: ComplexityEstimate,
        *,
        input_tokens: int | None = None,
        exclude_models: frozenset[str] = frozenset(),
        current: tuple[str, Effort] | None = None,
        escalation: Escalation | None = None,
    ) -> list[Candidate]:
        policy = self.config.routing.policy(task_type)
        profiles = [
            m
            for m in self.config.enabled_models()
            if m.tier <= policy.min_tier
            and all(cap in m.capabilities for cap in policy.required_capabilities)
        ]
        if exclude_models and any(m.id not in exclude_models for m in profiles):
            profiles = [m for m in profiles if m.id not in exclude_models]
        cur_profile = next((m for m in profiles if current and m.id == current[0]), None)
        if current and cur_profile is None:
            cur_profile = next((m for m in self.config.models if m.id == current[0]), None)

        out: list[Candidate] = []
        for m in profiles:
            if escalation == "tier" and cur_profile is not None and m.tier >= cur_profile.tier:
                continue
            if escalation == "effort" and current is not None and m.id != current[0]:
                continue
            for e in self._efforts(m, policy.default_effort):
                if (
                    escalation == "effort"
                    and current is not None
                    and EFFORT_ORDER.index(e) <= EFFORT_ORDER.index(current[1])
                ):
                    continue
                p, n, _, _ = self.posterior_p(task_type, complexity.bucket, m, e, complexity.value)
                out.append(
                    Candidate(
                        m.id,
                        m.tier,
                        e,
                        p,
                        self.est_cost(m, task_type, e, input_tokens),
                        history_attempts=n,
                        reserve_usd=self.reserve_cost(m, task_type, e, input_tokens),
                    )
                )
        return _with_expected_costs(out)

    # ---------------------------------------------------------------- selection
    def _explore(
        self, feasible: list[Candidate], chosen: Candidate, priority: str, key: str | None
    ) -> Candidate | None:
        """Exploration policy (M4): off unless ``routing.exploration_enabled``. Only for
        priorities that may be downgraded (never critical/high), only among options that
        already meet the floor and the budget, so quality and spending limits still hold;
        it prefers the least-tried option, to sharpen routing history. Deterministic per
        ``key`` (task and attempt), so a replay makes the same choice."""
        rc = self.config.routing
        if (
            not rc.exploration_enabled
            or key is None
            or priority in rc.no_degrade_priorities
            or len(feasible) < 2
            or _unit(key) >= rc.exploration_rate
        ):
            return None
        others = [c for c in feasible if c is not chosen]
        return min(others, key=lambda c: (c.history_attempts, c.est_cost_usd, c.model_id))

    def floors(self, task_type: str, priority: str) -> tuple[float, float | None]:
        """(quality floor, lowest automatic-downgrade floor or None if not allowed)."""
        rc = self.config.routing
        policy = rc.policy(task_type)
        hard_min = max(rc.absolute_min_quality, policy.min_quality)
        floor = max(rc.quality_floors.get(cast(Priority, priority), 0.75), policy.min_quality)
        if priority in rc.no_degrade_priorities or priority not in rc.degrade_limits:
            return floor, None
        return floor, max(hard_min, floor - rc.degrade_limits[priority])

    def route(
        self,
        task_type: str,
        priority: str,
        complexity: ComplexityEstimate,
        budget_available_usd: float,
        *,
        input_tokens: int | None = None,
        exclude_models: frozenset[str] = frozenset(),
        current: tuple[str, Effort] | None = None,
        escalation: Escalation | None = None,
        approved_floor: float | None = None,
        explore_key: str | None = None,
    ) -> RouteDecision:
        """Select a model and effort.

        Priority policy:

        * critical / high: never downgraded automatically -> ``needs_approval``;
        * normal / low: downgraded at most ``degrade_limits[priority]`` below the floor and
          never below ``max(absolute_min_quality, policy.min_quality)``; recorded;
        * ``approved_floor``: a lower floor the user explicitly accepted for this task.
        """
        rc = self.config.routing
        floor, degrade_floor = self.floors(task_type, priority)
        cands = self.candidates(
            task_type,
            complexity,
            input_tokens=input_tokens,
            exclude_models=exclude_models,
            current=current,
            escalation=escalation,
        )
        cands = [
            Candidate(
                **{
                    **asdict(c),
                    "meets_floor": c.p_accept >= floor,
                    "within_budget": c.reserve_usd <= budget_available_usd + 1e-12,
                }
            )
            for c in cands
        ]

        def decision(
            status: RouteStatus, choice: Candidate | None, reason: str, **extra: Any
        ) -> RouteDecision:
            return RouteDecision(
                status,
                choice,
                cands,
                task_type,
                priority,
                complexity.value,
                complexity.bucket,
                floor,
                budget_available_usd,
                reason,
                escalation,
                extra,
            )

        if not cands:
            what = f"{escalation} escalation" if escalation else "this task"
            return decision("no_candidate", None, f"No enabled model can serve {what}.")

        def best(pool: list[Candidate]) -> Candidate:
            return min(
                pool, key=lambda c: (c.expected_cost_usd, c.est_cost_usd, -c.tier, c.model_id)
            )

        def strongest(pool: list[Candidate]) -> Candidate:
            return max(pool, key=lambda c: (c.p_accept, -c.est_cost_usd))

        # Audit H1: the hard minimum applies to every choice, whatever routing history says.
        hard_min = max(rc.absolute_min_quality, rc.policy(task_type).min_quality)
        eligible = [c for c in cands if c.p_accept >= hard_min - 1e-12]
        feasible = [c for c in eligible if c.meets_floor and c.within_budget]
        if feasible:
            explored = self._explore(feasible, best(feasible), priority, explore_key)
            if explored is not None:
                return decision(
                    "routed",
                    explored,
                    f"Exploration ({rc.exploration_rate:.0%} of {priority}-priority routes): "
                    f"a less-tried option that also meets the floor (p={explored.p_accept:.2f}).",
                    hard_min=hard_min,
                    explored=True,
                )
            return decision(
                "routed",
                best(feasible),
                "Lowest expected cost to an accepted result that meets the floor.",
                hard_min=hard_min,
            )

        if not eligible:
            # Not even the strongest option is expected to reach the hard minimum: there is
            # nothing acceptable to run. Never route below the minimum; ask the user.
            top = strongest(cands)
            return decision(
                "no_candidate",
                None,
                f"No option reaches the hard minimum quality {hard_min:.2f} for {task_type} "
                f"(best p={top.p_accept:.2f}). Needs your decision.",
                hard_min=hard_min,
                best_p=top.p_accept,
            )

        # The floor cannot be met within budget. What would meeting it (or, if no option can
        # meet it at all, getting the best possible quality) cost?
        meeting = [c for c in eligible if c.meets_floor]
        target = min(meeting, key=lambda c: c.reserve_usd) if meeting else strongest(eligible)
        needed = target.reserve_usd
        affordable = [c for c in eligible if c.within_budget]
        # Every option below the floor is a downgrade; it is only allowed (a) with the
        # user's explicit approval or (b) automatically for priorities with a degrade limit.
        if approved_floor is not None:
            approved = [c for c in affordable if c.p_accept >= max(approved_floor, hard_min)]
            if approved:
                choice = strongest(approved)
                return decision(
                    "approved_downgrade",
                    choice,
                    f"User-approved downgrade: floor {floor:.2f} -> {approved_floor:.2f} "
                    f"(chosen p={choice.p_accept:.2f}).",
                    needed_usd=needed,
                    approved_floor=approved_floor,
                    hard_min=hard_min,
                )
        if degrade_floor is not None:
            within = [c for c in affordable if c.p_accept >= degrade_floor]
            if within:
                choice = strongest(within)
                return decision(
                    "degraded",
                    choice,
                    f"Automatic {priority}-priority downgrade within limits: floor "
                    f"{floor:.2f}, chosen p={choice.p_accept:.2f} (limit {degrade_floor:.2f}).",
                    needed_usd=needed,
                    degrade_floor=degrade_floor,
                    hard_min=hard_min,
                )
        down = strongest(affordable) if affordable else None
        why = (
            "never downgraded automatically"
            if degrade_floor is None
            else f"no affordable option within the downgrade limit ({degrade_floor:.2f})"
        )
        what = (
            f"Meeting the {priority} quality floor ({floor:.2f}) needs ~${needed:.4f}"
            if meeting
            else f"No option meets the {priority} floor ({floor:.2f}); the best option "
            f"(p={target.p_accept:.2f}) needs ~${needed:.4f}"
        )
        return decision(
            "needs_approval",
            None,
            f"{what}; only ${budget_available_usd:.4f} is available ({priority} priority: "
            f"{why}). Approve a budget increase"
            + (f" or a downgrade to p={down.p_accept:.2f}." if down else "."),
            needed_usd=needed,
            downgrade_option=asdict(down) if down else None,
            hard_min=hard_min,
        )


def _unit(key: str) -> float:
    """A deterministic number in [0, 1) from ``key`` (reproducible exploration)."""
    return int(hashlib.sha256(key.encode()).hexdigest()[:12], 16) / float(16**12)


def _with_expected_costs(cands: list[Candidate]) -> list[Candidate]:
    """Attach E (expected cost to an accepted result, counting retries and escalation)."""
    order = sorted(cands, key=lambda c: (-c.p_accept, c.est_cost_usd))
    expected: dict[int, float] = {}
    best_higher: float | None = None
    i = 0
    while i < len(order):
        # Candidates with equal p are peers: none escalates to another.
        j = i
        while j < len(order) and abs(order[j].p_accept - order[i].p_accept) < 1e-9:
            j += 1
        group_best: float | None = None
        for c in order[i:j]:
            if best_higher is None:
                e = c.est_cost_usd / max(c.p_accept, 1e-6)
            else:
                e = c.est_cost_usd + (1 - c.p_accept) * best_higher
            expected[id(c)] = e
            group_best = e if group_best is None else min(group_best, e)
        assert group_best is not None
        best_higher = group_best if best_higher is None else min(best_higher, group_best)
        i = j
    return [
        Candidate(**{**asdict(c), "expected_cost_usd": expected[id(c)]})
        for c in sorted(cands, key=lambda c: (c.tier, EFFORT_ORDER.index(c.effort)))
    ]
