"""Eligibility assessment (M6, amendment A3).

Rules compare what the posting states with what the user has *explicitly* confirmed.
Nothing about the candidate is ever inferred: any input the rule needs that is unknown
yields ``needs_user_confirmation`` and is listed in ``unknown_inputs``. A verdict of
``eligible`` is only possible when no input is unknown (also enforced by the schema).
"""

from __future__ import annotations

from dataclasses import dataclass, field

from careeros.context import AppContext
from careeros.domain.models import (
    CandidateProfile,
    EligibilityAssessment,
    EligibilityVerdict,
    Job,
    RemoteType,
    WorkAuthStatus,
)
from careeros.jobs.analysis import JobAnalysis

_DEGREE_RANK = {"bachelor": 1, "master": 2, "phd": 3}


@dataclass
class _Acc:
    reasons: list[str] = field(default_factory=list)
    blocking: list[str] = field(default_factory=list)
    unknown: list[str] = field(default_factory=list)
    uncertain: list[str] = field(default_factory=list)


def _level(education_level: str | None) -> int | None:
    if not education_level:
        return None
    e = education_level.lower()
    for k, v in sorted(_DEGREE_RANK.items(), key=lambda kv: -kv[1]):
        if k in e or (k == "phd" and "doctor" in e):
            return v
    return None


def _check_auth(
    ctx: AppContext, profile: CandidateProfile, job: Job, a: JobAnalysis, acc: _Acc
) -> None:
    assert profile.id is not None
    targets = ctx.config.eligibility.target_countries
    countries = list(job.countries)
    if not countries:
        if job.remote_type is RemoteType.REMOTE:
            acc.uncertain.append("remote role: the country you would work from is not stated")
            return
        acc.unknown.append("job_country")
        acc.reasons.append("the posting's country could not be determined")
        return
    wa = a.work_auth
    for country in countries:
        if country not in targets:
            continue
        auth = ctx.personal.get_work_authorization(profile.id, country)
        status = auth.status
        if status is WorkAuthStatus.UNKNOWN:
            acc.unknown.append(f"work_authorization:{country}")
            acc.reasons.append(
                f"your work authorization for {country} is not confirmed"
                + (" (the posting requires it)" if wa.get("authorization_required") else "")
            )
            continue
        if wa.get("citizenship_required"):
            if status is WorkAuthStatus.CITIZEN:
                acc.reasons.append(
                    f"{country}: posting mentions citizenship/clearance; you are a citizen"
                )
            else:
                acc.blocking.append(f"{country}: posting requires citizenship or clearance")
            continue
        if status in (
            WorkAuthStatus.CITIZEN,
            WorkAuthStatus.PERMANENT_RESIDENT,
            WorkAuthStatus.AUTHORIZED,
        ):
            acc.reasons.append(f"{country}: you confirmed you can work there ({status.value})")
        elif status is WorkAuthStatus.REQUIRES_SPONSORSHIP:
            if wa.get("no_sponsorship"):
                acc.blocking.append(f"{country}: posting offers no sponsorship")
            else:
                acc.uncertain.append(f"{country}: you need sponsorship; the posting does not say")
        elif status is WorkAuthStatus.NOT_AUTHORIZED:
            acc.blocking.append(f"{country}: you confirmed you are not authorized to work there")


def assess(
    ctx: AppContext, job: Job, a: JobAnalysis, profile: CandidateProfile | None
) -> EligibilityAssessment:
    assert job.id is not None
    acc = _Acc()
    if profile is None or profile.id is None:
        return EligibilityAssessment(
            job_id=job.id,
            profile_version=0,
            verdict=EligibilityVerdict.NEEDS_USER_CONFIRMATION,
            reasons=["no profile imported"],
            unknown_inputs=["profile"],
            confidence=0.0,
        )
    _check_auth(ctx, profile, job, a, acc)
    # Graduation window
    if a.graduation_window:
        grad = profile.graduation_date
        if not grad:
            acc.unknown.append("graduation_date")
            acc.reasons.append(f"posting has a graduation window ({a.graduation_window['text']})")
        else:
            lo, hi = a.graduation_window.get("earliest"), a.graduation_window.get("latest")
            if (lo and grad < lo[: len(grad)]) or (hi and grad[: len(hi)] > hi):
                acc.blocking.append(
                    f"graduation {grad} is outside the window ({a.graduation_window['text']})"
                )
            else:
                acc.reasons.append(f"graduation {grad} fits the window")
    # Enrollment
    if a.enrollment_required:
        enrolled = profile.preferences.get("enrolled_student")
        if enrolled is None:
            acc.unknown.append("enrolled_student")
            acc.reasons.append("posting requires current enrollment")
        elif not enrolled:
            acc.blocking.append("posting requires current enrollment")
        else:
            acc.reasons.append("you are an enrolled student")
    # Degree level (only a clear graduate-only requirement can block)
    if a.degree_requirements:
        reqs = a.degree_requirements
        mine = _level(profile.education_level)
        grad_only = (
            ("phd" in reqs or "doctoral" in reqs)
            and "bachelor" not in reqs
            and "master" not in reqs
            and "undergraduate" not in reqs
        )
        if grad_only:
            if mine is None:
                acc.unknown.append("education_level")
            elif mine < 3:
                acc.uncertain.append("posting mentions PhD studies only")
    if acc.blocking:
        verdict = EligibilityVerdict.INELIGIBLE
    elif acc.unknown:
        verdict = EligibilityVerdict.NEEDS_USER_CONFIRMATION
    elif acc.uncertain:
        verdict = EligibilityVerdict.UNCERTAIN
    else:
        verdict = EligibilityVerdict.ELIGIBLE
    confidence = {
        EligibilityVerdict.ELIGIBLE: 0.9,
        EligibilityVerdict.INELIGIBLE: 0.85,
        EligibilityVerdict.UNCERTAIN: 0.5,
        EligibilityVerdict.NEEDS_USER_CONFIRMATION: 0.3,
    }[verdict]
    return EligibilityAssessment(
        job_id=job.id,
        profile_version=profile.version,
        verdict=verdict,
        reasons=acc.reasons + acc.uncertain,
        blocking_criteria=acc.blocking,
        unknown_inputs=sorted(set(acc.unknown)),
        confidence=confidence,
    )


def assess_and_save(ctx: AppContext, job: Job, a: JobAnalysis) -> EligibilityAssessment:
    result = assess(ctx, job, a, ctx.personal.get_profile())
    return ctx.jobs.save_eligibility(result)
