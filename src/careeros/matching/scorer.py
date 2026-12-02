"""Deterministic job/profile matching (M7): TF-IDF similarity plus explainable rules.

    score = 0.30 * required-skill coverage
          + 0.08 * preferred-skill coverage
          + 0.20 * TF-IDF cosine(job, profile), rescaled
          + 0.12 * role-family preference
          + 0.10 * term match
          + 0.20 * target role (preferences.target_roles named in the title: 1.0; only in
                   the description: 0.5; none: 0; no targets set: 0.5)
    then multiplied by an eligibility factor: eligible 1.0, needs confirmation 0.85,
    not assessed 0.85, ineligible 0.0.

Every component is stored (``match_scores.components``) so a ranking can be explained.
No model is used; cost is $0.
"""

from __future__ import annotations

import math
import re
from collections import Counter
from dataclasses import dataclass, field
from typing import Any

from careeros.context import AppContext
from careeros.core.clock import utc_now_iso
from careeros.core.db import to_json
from careeros.domain.models import (
    CandidateProfile,
    EligibilityVerdict,
    Job,
    JobStatus,
    ProfileFact,
    Skill,
)

WEIGHTS = {
    "required": 0.30,
    "preferred": 0.08,
    "similarity": 0.20,
    "role": 0.12,
    "term": 0.10,
    "target": 0.20,
}


def target_score(job: Job, targets: list[str]) -> float:
    if not targets:
        return 0.5

    def hit(text: str) -> bool:
        low = text.lower()
        return any(re.search(r"(?<![a-z])" + re.escape(t.lower()) + r"(?![a-z])", low)
                   for t in targets)  # fmt: skip

    if hit(job.title):
        return 1.0
    return 0.5 if hit((job.description_raw or "")[:2000]) else 0.0


ELIGIBILITY_FACTOR = {
    EligibilityVerdict.ELIGIBLE: 1.0,
    EligibilityVerdict.NEEDS_USER_CONFIRMATION: 0.85,
    EligibilityVerdict.UNCERTAIN: 0.85,
    EligibilityVerdict.INELIGIBLE: 0.0,
    None: 0.85,
}
_TOKEN = re.compile(r"[a-z][a-z0-9+#]{1,}")
_STOP = frozenset(
    {
        "the",
        "and",
        "for",
        "with",
        "you",
        "our",
        "are",
        "will",
        "this",
        "that",
        "from",
        "have",
        "your",
        "who",
        "what",
        "about",
        "into",
        "their",
        "been",
        "can",
        "all",
        "any",
        "work",
        "team",
        "experience",
        "role",
        "intern",
        "internship",
        "company",
        "years",
        "using",
    }
)


def tokens(text: str) -> list[str]:
    return [t for t in _TOKEN.findall(text.lower()) if t not in _STOP]


class TfIdf:
    """Plain TF-IDF over a small corpus (stored jobs + the profile)."""

    def __init__(self, docs: list[str]) -> None:
        self.n = max(1, len(docs))
        df: Counter[str] = Counter()
        for d in docs:
            df.update(set(tokens(d)))
        self.idf = {t: math.log((1 + self.n) / (1 + c)) + 1 for t, c in df.items()}

    def vector(self, text: str) -> dict[str, float]:
        tf = Counter(tokens(text))
        default = math.log(1 + self.n) + 1
        vec = {t: (1 + math.log(c)) * self.idf.get(t, default) for t, c in tf.items()}
        norm = math.sqrt(sum(v * v for v in vec.values())) or 1.0
        return {t: v / norm for t, v in vec.items()}

    @staticmethod
    def cosine(a: dict[str, float], b: dict[str, float]) -> float:
        if len(a) > len(b):
            a, b = b, a
        return sum(v * b.get(t, 0.0) for t, v in a.items())


def fact_text(f: ProfileFact) -> str:
    return " ".join([f.title, f.organization or "", f.description, *f.technologies, *f.tags])


def candidate_skills(facts: list[ProfileFact], skills: list[Skill]) -> set[str]:
    have = {s.name.lower() for s in skills}
    for f in facts:
        have.update(t.lower() for t in f.technologies)
    return have


@dataclass
class Match:
    job_id: int
    score: float
    components: dict[str, Any]
    rationale: str
    top_fact_ids: list[int] = field(default_factory=list)


def score_job(
    job: Job,
    analysis: dict[str, Any],
    profile: CandidateProfile,
    facts: list[ProfileFact],
    skills: list[Skill],
    verdict: EligibilityVerdict | None,
    tfidf: TfIdf,
) -> Match:
    assert job.id is not None
    have = candidate_skills(facts, skills)
    required = [s for s in analysis.get("required_skills", [])]
    preferred = [s for s in analysis.get("preferred_skills", [])]
    req_hit = [s for s in required if s.lower() in have]
    pref_hit = [s for s in preferred if s.lower() in have]
    req_cov = len(req_hit) / len(required) if required else 0.5
    pref_cov = len(pref_hit) / len(preferred) if preferred else 0.5

    job_text = " ".join([job.title, job.description_raw or "", *required, *preferred])
    jv = tfidf.vector(job_text)
    profile_vec = tfidf.vector(" ".join(fact_text(f) for f in facts) + " " + " ".join(have))
    raw_sim = TfIdf.cosine(jv, profile_vec)
    sim = min(1.0, raw_sim / 0.35)  # cosine of ~0.35 is a strong match for short texts

    families = [str(x) for x in profile.preferences.get("role_families") or []]
    if not families:
        role = 0.5
    else:
        role = 1.0 if job.role_family and job.role_family.value in families else 0.0
    from careeros.discovery.normalize import terms_in

    terms = {str(t).lower() for t in profile.preferences.get("terms") or []}
    offered = terms_in(job.term, job.title, job.description_raw)
    term = (
        0.5
        if not offered or not terms
        else (1.0 if any(t.lower() in terms for t in offered) else 0.0)
    )
    target = target_score(job, [str(t) for t in profile.preferences.get("target_roles") or []])

    base = (
        WEIGHTS["required"] * req_cov
        + WEIGHTS["preferred"] * pref_cov
        + WEIGHTS["similarity"] * sim
        + WEIGHTS["role"] * role
        + WEIGHTS["term"] * term
        + WEIGHTS["target"] * target
    )
    factor = ELIGIBILITY_FACTOR[verdict]
    score = round(max(0.0, min(1.0, base * factor)), 4)

    ranked = sorted(
        ((TfIdf.cosine(jv, tfidf.vector(fact_text(f))), f.id or 0) for f in facts),
        reverse=True,
    )
    top = [fid for s, fid in ranked[:3] if s > 0]
    missing = [s for s in required if s not in req_hit]
    parts = [
        f"required skills {len(req_hit)}/{len(required)}"
        + (f" ({', '.join(req_hit)})" if req_hit else ""),
    ]
    if missing:
        parts.append("missing " + ", ".join(missing))
    if pref_hit:
        parts.append("bonus " + ", ".join(pref_hit))
    parts.append(f"text similarity {raw_sim:.2f}")
    if target == 1.0:
        parts.insert(0, "target role")
    if role == 1.0:
        parts.append(f"preferred role family ({job.role_family.value if job.role_family else ''})")
    if verdict is not None and verdict is not EligibilityVerdict.ELIGIBLE:
        parts.append(f"eligibility: {verdict.value}")
    return Match(
        job_id=job.id,
        score=score,
        components={
            "required_coverage": round(req_cov, 4),
            "preferred_coverage": round(pref_cov, 4),
            "similarity": round(raw_sim, 4),
            "role_family": role,
            "term": term,
            "target_role": target,
            "eligibility_factor": factor,
            "missing_required": missing,
            "weights": WEIGHTS,
        },
        rationale="; ".join(parts),
        top_fact_ids=top,
    )


def match_all(ctx: AppContext) -> list[Match]:
    """Score every open job against the current profile and store the scores."""
    from careeros.discovery.service import analyze_job

    profile = ctx.personal.get_profile()
    if profile is None:
        from careeros.core.errors import CareerOSError

        raise CareerOSError("No profile: run `careeros profile import <file>` first.")
    facts = ctx.personal.list_facts()
    skills = ctx.personal.list_skills()
    jobs = ctx.jobs.list_jobs(status=JobStatus.OPEN)
    tfidf = TfIdf(
        [" ".join([j.title, j.description_raw or ""]) for j in jobs]
        + [" ".join(fact_text(f) for f in facts)]
    )
    out = []
    for job in jobs:
        assert job.id is not None
        analysis = ctx.jobs.get_analysis(job.id) or analyze_job(ctx, job.id)
        elig = ctx.jobs.get_eligibility(job.id, profile.version)
        m = score_job(job, analysis, profile, facts, skills, elig.verdict if elig else None, tfidf)
        with ctx.db.transaction() as c:
            c.execute(
                "INSERT INTO match_scores (job_id, profile_version, score, components,"
                " rationale, top_fact_ids, scored_at) VALUES (?,?,?,?,?,?,?)"
                " ON CONFLICT(job_id, profile_version) DO UPDATE SET score=excluded.score,"
                " components=excluded.components, rationale=excluded.rationale,"
                " top_fact_ids=excluded.top_fact_ids, scored_at=excluded.scored_at",
                (
                    job.id,
                    profile.version,
                    m.score,
                    to_json(m.components),
                    m.rationale,
                    to_json(m.top_fact_ids),
                    utc_now_iso(),
                ),
            )
        out.append(m)
    return sorted(out, key=lambda m: m.score, reverse=True)
