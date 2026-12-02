"""Configurable eligibility rules (M6, amendment A3).

Each enabled rule from ``eligibility.rules`` returns ``pass``, ``fail`` or ``unknown``
with a reason. Verdict: any ``fail`` -> ineligible; else any ``unknown`` ->
``needs_user_confirmation`` (never a guess); else eligible. A rule is ``unknown`` whenever
a candidate input it needs is unknown - in particular every work-authorization status
defaults to unknown and only the user can change it.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal

from careeros.core.config import AppConfig
from careeros.discovery.normalize import terms_in
from careeros.domain.models import (
    CandidateProfile,
    EligibilityAssessment,
    EligibilityVerdict,
    Job,
    RemoteType,
    WorkAuthorization,
    WorkAuthStatus,
)

Outcome = Literal["pass", "fail", "unknown"]
DEGREE_RANK = {"bachelor": 1, "master": 2, "phd": 3}


@dataclass(frozen=True)
class RuleResult:
    rule: str
    outcome: Outcome
    reason: str


@dataclass(frozen=True)
class Candidate:
    profile: CandidateProfile
    #: Country code -> the user's recorded authorization (missing = unknown).
    auth: dict[str, WorkAuthorization]

    def status(self, country: str) -> WorkAuthStatus:
        a = self.auth.get(country)
        return a.status if a else WorkAuthStatus.UNKNOWN


def _degree_level(education_level: str | None) -> int | None:
    if not education_level:
        return None
    low = education_level.lower()
    for name, rank in sorted(DEGREE_RANK.items(), key=lambda kv: -kv[1]):
        if name in low or (name == "phd" and "doctor" in low):
            return rank
    if any(k in low for k in ("b.eng", "bsc", "b.sc", "undergrad", "bachelor")):
        return 1
    return None


def _work_auth(job: Job, analysis: dict[str, Any], c: Candidate) -> RuleResult:
    req = analysis.get("work_auth_requirements") or {}
    countries = sorted(set(job.countries) | set(req.get("requires_authorization_in", [])))
    if not countries:
        if job.remote_type is RemoteType.REMOTE:
            return RuleResult("work_authorization", "unknown", "remote role; country not stated")
        return RuleResult("work_authorization", "unknown", "job country unknown")
    unknown, failed, ok = [], [], []
    for country in countries:
        st = c.status(country)
        if st is WorkAuthStatus.UNKNOWN:
            unknown.append(country)
        elif st is WorkAuthStatus.NOT_AUTHORIZED:
            failed.append(f"{country}: not authorized")
        elif req.get("citizenship_required") and st is not WorkAuthStatus.CITIZEN:
            failed.append(f"{country}: posting requires citizenship/clearance")
        elif st is WorkAuthStatus.REQUIRES_SPONSORSHIP:
            sponsorship = req.get("sponsorship", "unknown")
            if sponsorship == "not_available":
                failed.append(f"{country}: needs sponsorship; posting offers none")
            elif sponsorship == "available":
                ok.append(f"{country}: sponsorship available")
            else:
                unknown.append(f"{country} (sponsorship not stated)")
        else:
            ok.append(f"{country}: {st.value}")
    # A job in several countries is fine if the candidate can work in any one of them.
    if ok:
        return RuleResult("work_authorization", "pass", "; ".join(ok))
    if unknown:
        return RuleResult(
            "work_authorization",
            "unknown",
            "your work authorization is unknown for " + ", ".join(unknown),
        )
    return RuleResult("work_authorization", "fail", "; ".join(failed))


def _graduation(analysis: dict[str, Any], c: Candidate) -> RuleResult:
    window = analysis.get("graduation_window")
    if not window:
        return RuleResult("graduation_window", "pass", "posting states no graduation window")
    grad = c.profile.graduation_date
    if not grad:
        return RuleResult("graduation_window", "unknown", "your graduation date is unknown")
    start, _, end = str(window).partition("..")
    g = grad[:7]
    if start <= g <= (end or start):
        return RuleResult("graduation_window", "pass", f"graduation {g} within {window}")
    return RuleResult("graduation_window", "fail", f"graduation {g} outside {window}")


def _degree(analysis: dict[str, Any], c: Candidate) -> RuleResult:
    need = analysis.get("degree_requirements")
    if not need:
        return RuleResult("degree_level", "pass", "no degree level stated")
    have = _degree_level(c.profile.education_level)
    if have is None:
        return RuleResult("degree_level", "unknown", "your degree level is unknown")
    if have >= DEGREE_RANK.get(str(need), 1):
        return RuleResult("degree_level", "pass", f"posting asks for {need}")
    return RuleResult("degree_level", "fail", f"posting asks for {need}")


def _location(job: Job, c: Candidate, cfg: AppConfig) -> RuleResult:
    prefs = c.profile.preferences
    wanted = set(prefs.get("countries") or cfg.eligibility.target_countries)
    remote_ok = prefs.get("remote_ok")
    if job.remote_type is RemoteType.REMOTE:
        if remote_ok is False:
            return RuleResult("location", "fail", "remote role; you prefer not remote")
        if not job.countries or set(job.countries) & wanted:
            return RuleResult("location", "pass", "remote role")
        if cfg.eligibility.include_remote_international:
            return RuleResult("location", "pass", "remote role (international)")
        return RuleResult("location", "fail", f"remote within {job.countries} only")
    if not job.countries:
        return RuleResult("location", "unknown", "job location not recognized")
    if set(job.countries) & wanted:
        return RuleResult("location", "pass", f"in {', '.join(job.countries)}")
    return RuleResult(
        "location", "fail", f"in {', '.join(job.countries)}; you target {sorted(wanted)}"
    )


def _term(job: Job, c: Candidate) -> RuleResult:
    """Pass when ANY term the posting offers is one you can take (postings often list
    several, e.g. "Summer 2027, Fall 2027")."""
    wanted = {str(t).lower() for t in c.profile.preferences.get("terms") or []}
    offered = terms_in(job.term, job.title, job.description_raw)
    if not offered:
        return RuleResult("term", "pass", "posting states no term")
    if not wanted:
        return RuleResult("term", "unknown", "your available terms are unknown")
    ok = [t for t in offered if t.lower() in wanted]
    if ok:
        return RuleResult("term", "pass", ", ".join(ok))
    return RuleResult("term", "fail", f"{', '.join(offered)} not in your terms")


def assess(
    job: Job,
    analysis: dict[str, Any],
    candidate: Candidate,
    cfg: AppConfig,
) -> tuple[EligibilityAssessment, list[RuleResult]]:
    results: list[RuleResult] = []
    for rule in cfg.eligibility.rules:
        if not rule.enabled:
            continue
        if rule.requirement == "work_authorization":
            r = _work_auth(job, analysis, candidate)
        elif rule.requirement == "graduation_window":
            r = _graduation(analysis, candidate)
        elif rule.requirement == "degree_level":
            r = _degree(analysis, candidate)
        elif rule.requirement == "location":
            r = _location(job, candidate, cfg)
        elif rule.requirement == "term":
            r = _term(job, candidate)
        else:  # pragma: no cover - config validation limits requirements
            r = RuleResult(rule.id, "unknown", f"unsupported requirement {rule.requirement}")
        results.append(RuleResult(rule.id, r.outcome, r.reason))
    failed = [r for r in results if r.outcome == "fail"]
    unknown = [r for r in results if r.outcome == "unknown"]
    if failed:
        verdict, confidence = EligibilityVerdict.INELIGIBLE, 0.9
    elif unknown:
        verdict, confidence = EligibilityVerdict.NEEDS_USER_CONFIRMATION, 0.5
    else:
        verdict, confidence = EligibilityVerdict.ELIGIBLE, 0.9
    assert job.id is not None
    assessment = EligibilityAssessment(
        job_id=job.id,
        profile_version=candidate.profile.version,
        verdict=verdict,
        reasons=[f"{r.rule}: {r.outcome} - {r.reason}" for r in results],
        blocking_criteria=[r.rule for r in failed],
        unknown_inputs=[r.rule for r in unknown],
        confidence=confidence,
    )
    return assessment, results
