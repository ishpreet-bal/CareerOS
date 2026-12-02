"""Ranked shortlist of open jobs (M7)."""

from __future__ import annotations

from dataclasses import dataclass

from careeros.context import AppContext
from careeros.core.db import from_json
from careeros.domain.models import EligibilityVerdict


@dataclass
class ShortlistRow:
    job_id: int
    title: str
    company: str
    location: str | None
    url: str | None
    score: float
    verdict: str
    rationale: str
    closes_at: str | None
    top_fact_ids: list[int]
    application_status: str | None


def shortlist(
    ctx: AppContext, *, top: int = 20, include_ineligible: bool = False, min_score: float = 0.0
) -> list[ShortlistRow]:
    profile = ctx.personal.get_profile()
    if profile is None:
        return []
    rows = ctx.db.query(
        "SELECT j.id, j.title, j.location_raw, j.url, j.closes_at, c.name AS company,"
        " m.score, m.rationale, m.top_fact_ids, e.verdict, a.status AS app_status"
        " FROM match_scores m JOIN jobs j ON j.id = m.job_id"
        " JOIN companies c ON c.id = j.company_id"
        " LEFT JOIN eligibility_assessments e ON e.job_id = j.id AND e.profile_version = ?"
        " LEFT JOIN applications a ON a.job_id = j.id"
        " WHERE m.profile_version = ? AND j.status = 'open' AND m.score >= ?"
        " ORDER BY m.score DESC, j.id",
        (profile.version, profile.version, min_score),
    )
    out: list[ShortlistRow] = []
    for r in rows:
        verdict = r["verdict"] or "not_assessed"
        if verdict == EligibilityVerdict.INELIGIBLE.value and not include_ineligible:
            continue
        out.append(
            ShortlistRow(
                job_id=r["id"],
                title=r["title"],
                company=r["company"],
                location=r["location_raw"],
                url=r["url"],
                score=float(r["score"]),
                verdict=verdict,
                rationale=r["rationale"] or "",
                closes_at=r["closes_at"],
                top_fact_ids=from_json(r["top_fact_ids"], []),
                application_status=r["app_status"],
            )
        )
        if len(out) >= top:
            break
    return out


def format_shortlist(rows: list[ShortlistRow]) -> str:
    if not rows:
        return "Shortlist is empty (run `careeros jobs match` after adding jobs)."
    lines = []
    for i, r in enumerate(rows, start=1):
        flag = "" if r.verdict == "eligible" else f" [{r.verdict}]"
        app = f" (application: {r.application_status})" if r.application_status else ""
        lines.append(f"{i:2}. {r.score:.2f}  #{r.job_id} {r.title} - {r.company}{flag}{app}")
        lines.append(f"      {r.rationale}")
        if r.url:
            lines.append(f"      {r.url}")
    return "\n".join(lines)
