"""Candidate-job matching and the ranked shortlist (M7). Deterministic, $0.

score = 0.45 * TF-IDF similarity (job text vs. the profile's facts)
      + 0.35 * required-skill coverage + 0.10 * preferred-skill coverage
      + 0.10 * role-family preference
Each component is stored, with the facts most similar to the posting.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from careeros.context import AppContext
from careeros.core.clock import utc_now_iso
from careeros.core.db import from_json, to_json
from careeros.domain.models import EligibilityVerdict, Job, ProfileFact
from careeros.jobs.analysis import JobAnalysis
from careeros.text import TfIdf, find_skills

WEIGHTS = {"similarity": 0.45, "required": 0.35, "preferred": 0.10, "family": 0.10}


@dataclass
class Match:
    job_id: int
    score: float
    components: dict[str, Any]
    top_fact_ids: list[int]


def fact_text(f: ProfileFact) -> str:
    return f"{f.title} {f.organization or ''} {f.description} {' '.join(f.technologies)}"


def candidate_skills(ctx: AppContext, facts: list[ProfileFact]) -> set[str]:
    names = {s.name.lower() for s in ctx.personal.list_skills()}
    for f in facts:
        names |= {t.lower() for t in f.technologies}
        names |= {s.lower() for s in find_skills(f.description)}
    return names


def score(
    ctx: AppContext, job: Job, a: JobAnalysis, facts: list[ProfileFact], tfidf: TfIdf
) -> Match:
    assert job.id is not None
    jtext = f"{job.title} {job.title} {job.description_raw or ''}"
    jvec = tfidf.vector(jtext)
    per_fact = sorted(
        ((tfidf.cosine(jvec, tfidf.vector(fact_text(f))), f.id) for f in facts if f.id),
        key=lambda x: -x[0],
    )
    profile_vec = tfidf.vector(" ".join(fact_text(f) for f in facts))
    sim = tfidf.cosine(jvec, profile_vec)
    sim_scaled = min(1.0, sim / 0.35)  # cosine of short texts rarely exceeds ~0.35
    have = candidate_skills(ctx, facts)
    req = [s for s in a.required_skills]
    pref = [s for s in a.preferred_skills]
    req_hit = [s for s in req if s.lower() in have]
    pref_hit = [s for s in pref if s.lower() in have]
    req_cov = len(req_hit) / len(req) if req else 0.5
    pref_cov = len(pref_hit) / len(pref) if pref else 0.5
    profile = ctx.personal.get_profile()
    wanted = (profile.preferences.get("role_families") if profile else None) or list(
        ctx.config.search.role_families
    )
    fam = job.role_family.value if job.role_family else "other"
    fam_score = 1.0 if fam in wanted else 0.0
    total = (
        WEIGHTS["similarity"] * sim_scaled
        + WEIGHTS["required"] * req_cov
        + WEIGHTS["preferred"] * pref_cov
        + WEIGHTS["family"] * fam_score
    )
    comps = {
        "similarity": round(sim_scaled, 3),
        "required_coverage": round(req_cov, 3),
        "preferred_coverage": round(pref_cov, 3),
        "role_family": fam_score,
        "matched_skills": req_hit + pref_hit,
        "missing_skills": [s for s in req if s not in req_hit],
    }
    return Match(
        job.id,
        round(min(1.0, total), 4),
        comps,
        [fid for _, fid in per_fact[:6] if fid is not None],
    )


def save(ctx: AppContext, m: Match, profile_version: int) -> None:
    with ctx.db.transaction() as c:
        c.execute(
            "INSERT INTO match_scores (job_id, profile_version, score, components, rationale,"
            " top_fact_ids, scored_at) VALUES (?,?,?,?,?,?,?) ON CONFLICT(job_id,"
            " profile_version) DO UPDATE SET score=excluded.score,"
            " components=excluded.components, rationale=excluded.rationale,"
            " top_fact_ids=excluded.top_fact_ids, scored_at=excluded.scored_at",
            (
                m.job_id,
                profile_version,
                m.score,
                to_json(m.components),
                _rationale(m),
                to_json(m.top_fact_ids),
                utc_now_iso(),
            ),
        )


def _rationale(m: Match) -> str:
    c = m.components
    parts = [f"similarity {c['similarity']:.2f}", f"required skills {c['required_coverage']:.0%}"]
    if c["matched_skills"]:
        parts.append("matches " + ", ".join(c["matched_skills"][:6]))
    if c["missing_skills"]:
        parts.append("missing " + ", ".join(c["missing_skills"][:4]))
    return "; ".join(parts)


@dataclass
class ShortlistRow:
    job_id: int
    company: str
    title: str
    score: float
    verdict: str
    rationale: str
    unknown_inputs: list[str]
    url: str | None
    application_id: int | None


def shortlist(
    ctx: AppContext, *, limit: int | None = None, include_ineligible: bool = False
) -> list[ShortlistRow]:
    profile = ctx.personal.get_profile()
    version = profile.version if profile else 0
    rows = ctx.db.query(
        "SELECT j.id, j.title, j.url, c.name AS company, m.score, m.rationale,"
        " e.verdict, e.unknown_inputs, a.id AS app_id FROM jobs j"
        " JOIN companies c ON c.id = j.company_id"
        " JOIN match_scores m ON m.job_id = j.id AND m.profile_version = ?"
        " LEFT JOIN eligibility_assessments e ON e.job_id = j.id AND e.profile_version = ?"
        " LEFT JOIN applications a ON a.job_id = j.id"
        " WHERE j.status = 'open' ORDER BY m.score DESC, j.id",
        (version, version),
    )
    out = []
    for r in rows:
        verdict = r["verdict"] or "not_assessed"
        if verdict == EligibilityVerdict.INELIGIBLE.value and not include_ineligible:
            continue
        out.append(
            ShortlistRow(
                r["id"],
                r["company"],
                r["title"],
                float(r["score"]),
                verdict,
                r["rationale"] or "",
                from_json(r["unknown_inputs"], []) if r["unknown_inputs"] else [],
                r["url"],
                r["app_id"],
            )
        )
    return out[:limit] if limit else out
