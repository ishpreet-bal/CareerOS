"""Deterministic job analysis (M6): skills, requirements, eligibility signals."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from careeros.context import AppContext
from careeros.core.clock import utc_now_iso
from careeros.core.db import from_json, to_json
from careeros.domain.models import Job
from careeros.text import find_skills, sentences, top_terms

ANALYSIS_VERSION = 2

_PREFERRED_HDR = re.compile(
    r"(?i)^\W*(nice to have|preferred|bonus|pluses?|plus if|asset|assets|good to have"
    r"|preferred qualifications|desired)"
)
_REQUIRED_HDR = re.compile(
    r"(?i)^\W*(requirements|required|qualifications|minimum qualifications|what you.ll need"
    r"|you have|who you are|must have|basic qualifications|what we.re looking for)"
)
_OTHER_HDR = re.compile(
    r"(?i)^\W*(about (us|the (team|company|role))|responsibilities|what you.ll do|benefits"
    r"|perks|compensation|our (mission|values)|why join)"
)

# Work-authorization signals in the posting (statements about the JOB, not the candidate).
_NO_SPONSOR = re.compile(
    r"(?i)(no|not|unable to|cannot|can ?not|will not|won.t|without)\s+(provide\s+|offer\s+)?"
    r"(visa\s+)?sponsor"
    r"|sponsorship (is )?not (available|provided|offered)"
)
_AUTH_REQ = re.compile(
    r"(?i)(legally )?(authori[sz]ed|eligible|able) to work in (the )?"
    r"(united states|u\.s\.|us|usa|canada)"
)
_CITIZEN = re.compile(
    r"(?i)(u\.?s\.? citizen(ship)?( is)? required|must be a (u\.?s\.?|us|canadian) citizen"
    r"|citizenship (is )?required|security clearance|\bitar\b|export control"
    r"|u\.?s\.? person)"
)
_ENROLLED = re.compile(
    r"(?i)(currently enrolled|returning to (school|university|studies)|must be (a )?"
    r"(current )?student|enrolled (full[- ]time )?in an? (accredited )?"
    r"(degree|university|college|program))"
)
_GRAD_YEARS = re.compile(
    r"(?i)graduat\w*\s+(date\s+)?(between|from|in|by|before|after)?\s*"
    r"((?:(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)\w*\.?\s+)?20\d\d)"
    r"(\s*(?:and|-|\u2013|to)\s*((?:(?:jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)\w*\.?\s+)?20\d\d))?"
)
_DEGREE = re.compile(
    r"(?i)\b(ph\.?d|doctoral|master'?s|m\.?sc|m\.?s\.|bachelor'?s|b\.?sc|b\.?eng|b\.?s\.|"
    r"undergraduate|graduate student)\b"
)


@dataclass
class JobAnalysis:
    job_id: int
    required_skills: list[str] = field(default_factory=list)
    preferred_skills: list[str] = field(default_factory=list)
    keywords: list[str] = field(default_factory=list)
    degree_requirements: str | None = None
    graduation_window: dict[str, Any] | None = None
    work_auth: dict[str, Any] = field(default_factory=dict)
    responsibilities: list[str] = field(default_factory=list)
    enrollment_required: bool = False
    seniority: str | None = None


def _sections(text: str) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {"required": [], "preferred": [], "other": [], "body": []}
    cur = "body"
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        short = len(stripped) < 80
        if short and _PREFERRED_HDR.match(stripped):
            cur = "preferred"
            continue
        if short and _REQUIRED_HDR.match(stripped):
            cur = "required"
            continue
        if short and _OTHER_HDR.match(stripped):
            cur = "other"
            continue
        out[cur].append(stripped)
    return out


def _year_month(s: str) -> str:
    months = ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"]
    y = re.search(r"20\d\d", s)
    m = next((i + 1 for i, name in enumerate(months) if name in s.lower()), None)
    return f"{y.group(0) if y else ''}-{m:02d}" if m else (y.group(0) if y else "")


def analyze_text(job_id: int, title: str, description: str) -> JobAnalysis:
    text = description or ""
    secs = _sections(text)
    req_text = "\n".join(secs["required"])
    pref_text = "\n".join(secs["preferred"])
    required = find_skills(req_text) if req_text else []
    preferred = [s for s in find_skills(pref_text) if s not in required]
    if not required:
        required = [s for s in find_skills(f"{title}\n{text}") if s not in preferred]
    a = JobAnalysis(job_id, required, preferred)
    a.keywords = top_terms(f"{title} {title} {text}", 20)
    degrees = sorted({m.group(1).lower().replace(".", "") for m in _DEGREE.finditer(text)})
    a.degree_requirements = ", ".join(degrees) or None
    g = _GRAD_YEARS.search(text)
    if g:
        rel = (g.group(2) or "in").lower()
        lo = _year_month(g.group(3))
        hi = _year_month(g.group(5)) if g.group(5) else None
        window: dict[str, Any] = {"text": g.group(0).strip()}
        if rel in ("between", "from") and hi:
            window.update(earliest=lo, latest=hi)
        elif rel in ("by", "before"):
            window.update(latest=lo)
        elif rel == "after":
            window.update(earliest=lo)
        else:
            window.update(earliest=lo, latest=hi or lo)
        a.graduation_window = window
    a.work_auth = {
        "no_sponsorship": bool(_NO_SPONSOR.search(text)),
        "authorization_required": bool(_AUTH_REQ.search(text)),
        "citizenship_required": bool(_CITIZEN.search(text)),
        "evidence": [
            s
            for s in sentences(text)
            if _NO_SPONSOR.search(s) or _AUTH_REQ.search(s) or _CITIZEN.search(s)
        ][:4],
    }
    a.enrollment_required = bool(_ENROLLED.search(text))
    a.responsibilities = [
        s for s in sentences("\n".join(secs["other"] + secs["body"])) if 20 < len(s) < 220
    ][:8]
    t = title.lower()
    a.seniority = (
        "intern"
        if re.search(r"intern|co-?op|student", t)
        else ("senior" if "senior" in t or "staff" in t else None)
    )
    return a


def analyze(ctx: AppContext, job: Job, *, force: bool = False) -> JobAnalysis:
    assert job.id is not None
    if not force:
        cached = load(ctx, job.id)
        if cached is not None:
            return cached
    a = analyze_text(job.id, job.title, job.description_raw or "")
    with ctx.db.transaction() as c:
        c.execute(
            "INSERT INTO job_analysis (job_id, required_skills, preferred_skills, keywords,"
            " degree_requirements, graduation_window, work_auth_requirements, responsibilities,"
            " seniority, method, analysis_version, analyzed_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)"
            " ON CONFLICT(job_id) DO UPDATE SET required_skills=excluded.required_skills,"
            " preferred_skills=excluded.preferred_skills, keywords=excluded.keywords,"
            " degree_requirements=excluded.degree_requirements,"
            " graduation_window=excluded.graduation_window,"
            " work_auth_requirements=excluded.work_auth_requirements,"
            " responsibilities=excluded.responsibilities, seniority=excluded.seniority,"
            " method=excluded.method, analysis_version=excluded.analysis_version,"
            " analyzed_at=excluded.analyzed_at",
            (
                job.id,
                to_json(a.required_skills),
                to_json(a.preferred_skills),
                to_json(a.keywords),
                a.degree_requirements,
                to_json(a.graduation_window) if a.graduation_window else None,
                to_json({**a.work_auth, "enrollment_required": a.enrollment_required}),
                to_json(a.responsibilities),
                a.seniority,
                "deterministic",
                ANALYSIS_VERSION,
                utc_now_iso(),
            ),
        )
    return a


def load(ctx: AppContext, job_id: int) -> JobAnalysis | None:
    r = ctx.db.query_one(
        "SELECT * FROM job_analysis WHERE job_id=? AND analysis_version=?",
        (job_id, ANALYSIS_VERSION),
    )
    if r is None:
        return None
    wa = from_json(r["work_auth_requirements"], {}) if r["work_auth_requirements"] else {}
    return JobAnalysis(
        job_id=job_id,
        required_skills=from_json(r["required_skills"], []),
        preferred_skills=from_json(r["preferred_skills"], []),
        keywords=from_json(r["keywords"], []),
        degree_requirements=r["degree_requirements"],
        graduation_window=from_json(r["graduation_window"], None)
        if r["graduation_window"]
        else None,
        work_auth={k: v for k, v in wa.items() if k != "enrollment_required"},
        responsibilities=from_json(r["responsibilities"], []),
        enrollment_required=bool(wa.get("enrollment_required")),
        seniority=r["seniority"],
    )
