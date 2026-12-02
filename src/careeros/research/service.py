"""Employer research with a freshness-bounded cache (M7).

``research_company`` returns cached research when a fresh entry exists (cost $0, no
objective). Otherwise it runs the ``company_research`` playbook through the Career
Manager - routing, budgets, factual-evidence policy and independent review all apply -
and stores the accepted result in ``company_research`` with an expiry.

Only *verified* claims (quoted from a source CareerOS holds) are stored as facts; the
rest are kept as labelled, unverified notes.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any

from careeros.context import AppContext
from careeros.core.clock import utc_now
from careeros.core.db import from_json, to_json
from careeros.core.errors import CareerOSError
from careeros.domain.models import ObjectiveStatus
from careeros.llm.base import ModelAdapter
from careeros.manager.manager import CareerManager, ObjectiveRequest

TOPIC = "overview"


@dataclass
class Research:
    company_id: int
    summary: str
    talking_points: list[str]
    verified_facts: list[dict[str, Any]] = field(default_factory=list)
    unverified: list[str] = field(default_factory=list)
    sources: list[str] = field(default_factory=list)
    cached: bool = False
    objective_id: int | None = None
    status: str = "done"
    researched_at: str | None = None
    expires_at: str | None = None


def cached_research(ctx: AppContext, company_id: int, topic: str = TOPIC) -> Research | None:
    r = ctx.db.query_one(
        "SELECT * FROM company_research WHERE company_id=? AND topic=? AND expires_at > ?",
        (company_id, topic, utc_now().isoformat(timespec="seconds")),
    )
    if r is None:
        return None
    facts = from_json(r["facts"], {})
    return Research(
        company_id=company_id,
        summary=r["summary"] or "",
        talking_points=facts.get("talking_points", []),
        verified_facts=facts.get("verified", []),
        unverified=facts.get("unverified", []),
        sources=from_json(r["sources"], []),
        cached=True,
        researched_at=r["researched_at"],
        expires_at=r["expires_at"],
    )


def _accepted(ctx: AppContext, objective_id: int) -> tuple[dict[str, Any], list[Any], int]:
    row = ctx.db.query_one(
        "SELECT r.output, r.claims, r.evidence, t.id AS task_id FROM tasks t"
        " JOIN task_results r ON r.id = t.accepted_result_id"
        " WHERE t.objective_id=? AND t.step='research_company'",
        (objective_id,),
    )
    if row is None:
        raise CareerOSError(f"objective {objective_id} has no accepted research result")
    evidence = {e.get("id"): e for e in from_json(row["evidence"], []) if isinstance(e, dict)}
    claims = from_json(row["claims"], [])
    for c in claims:
        c["quotes"] = [evidence[i].get("quote") for i in c.get("evidence", []) if i in evidence]
    return from_json(row["output"], {}), claims, int(row["task_id"])


def research_company(
    ctx: AppContext,
    company_id: int,
    *,
    job_id: int | None = None,
    notes: str | None = None,
    adapter: ModelAdapter | None = None,
    force: bool = False,
) -> Research:
    company = ctx.companies.get(company_id)
    if not force:
        hit = cached_research(ctx, company_id)
        if hit is not None:
            return hit
    inputs: dict[str, Any] = {"company": company.name}
    if job_id is not None:
        job = ctx.jobs.get(job_id)
        if job.company_id != company_id:
            raise CareerOSError(f"job {job_id} is not at {company.name}")
        inputs["text"] = job.description_raw or job.title
    if notes:
        inputs["notes"] = notes
    if company.notes:
        inputs["company_notes"] = company.notes
    if "text" not in inputs and "notes" not in inputs:
        raise CareerOSError(
            "Nothing to research from: give a job of this company (--job) or --notes. "
            "CareerOS does not browse the web."
        )
    manager = CareerManager(ctx, adapter=adapter)
    oid = manager.submit(
        ObjectiveRequest(title=f"Research {company.name}", kind="company_research", inputs=inputs)
    )
    summary = manager.run(oid)
    if summary.status is not ObjectiveStatus.DONE:
        return Research(
            company_id=company_id,
            summary="",
            talking_points=[],
            objective_id=oid,
            status=f"{summary.status.value}: {summary.stop_reason}",
        )
    output, claims, task_id = _accepted(ctx, oid)
    verified = [
        {"text": c.get("text"), "quotes": c.get("quotes", [])}
        for c in claims
        if c.get("status") == "verified"
    ]
    unverified = [str(c.get("text")) for c in claims if c.get("status") != "verified"]
    now = utc_now()
    expires = now + timedelta(days=ctx.config.limits.research.freshness_days)
    sources = sorted({"job_posting" if k == "text" else f"input:{k}" for k in inputs})
    with ctx.db.transaction() as c:
        c.execute(
            "INSERT INTO company_research (company_id, topic, summary, facts, sources,"
            " confidence, depth, task_id, researched_at, expires_at)"
            " VALUES (?,?,?,?,?,?,?,?,?,?) ON CONFLICT(company_id, topic) DO UPDATE SET"
            " summary=excluded.summary, facts=excluded.facts, sources=excluded.sources,"
            " confidence=excluded.confidence, depth=excluded.depth, task_id=excluded.task_id,"
            " researched_at=excluded.researched_at, expires_at=excluded.expires_at",
            (
                company_id,
                TOPIC,
                str(output.get("summary", "")),
                to_json(
                    {
                        "talking_points": output.get("talking_points", []),
                        "verified": verified,
                        "unverified": unverified,
                    }
                ),
                to_json(sources),
                None,
                1,
                task_id,
                now.isoformat(timespec="seconds"),
                expires.isoformat(timespec="seconds"),
            ),
        )
    return Research(
        company_id=company_id,
        summary=str(output.get("summary", "")),
        talking_points=[str(t) for t in output.get("talking_points", [])],
        verified_facts=verified,
        unverified=unverified,
        sources=sources,
        objective_id=oid,
        researched_at=now.isoformat(timespec="seconds"),
        expires_at=expires.isoformat(timespec="seconds"),
    )
