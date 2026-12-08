"""Deterministic document drafts (M8): resume, cover letter, answers, outreach emails.

Every sentence about the candidate is assembled from profile facts (verbatim bullets, or
the bullet prefixed with "I" when it starts with a past-tense verb). Anything CareerOS
cannot know - why the user wants this job, a contact's name - is left as a ``[[...]]``
marker for the user to write. Drafts are checked by ``documents.truth`` before they can be
marked ready for review; the user reviews and sends everything themselves.
"""

from __future__ import annotations

import re
from collections import defaultdict
from dataclasses import dataclass, field
from typing import Any

from careeros.context import AppContext
from careeros.documents.truth import Corpus
from careeros.domain.models import (
    CandidateProfile,
    Company,
    FactCategory,
    Job,
    ProfileFact,
    WorkAuthStatus,
)
from careeros.jobs.analysis import JobAnalysis
from careeros.matching import fact_text
from careeros.research import Brief
from careeros.text import TfIdf, find_skills

_PAST = re.compile(
    r"^(built|led|wrote|ran|made|won|taught|drew|gave|took|began|set|grew|cut|sold|held|"
    r"kept|met|brought|found|spent|[a-z]+ed)\b",
    re.I,
)
MAX_RESUME_BULLETS = 16


@dataclass
class AppInputs:
    profile: CandidateProfile
    job: Job
    company: Company
    analysis: JobAnalysis
    facts: list[ProfileFact]
    skills: list[str]
    brief: Brief
    relevance: dict[int, float] = field(default_factory=dict)
    auth: dict[str, WorkAuthStatus] = field(default_factory=dict)
    #: The user's own words on why they want this job (company-specific first, then the
    #: general ``application.motivation``); None leaves a [[PERSONALIZE]] marker.
    motivation: str | None = None


def gather(ctx: AppContext, job: Job, analysis: JobAnalysis, brief: Brief) -> AppInputs:
    profile = ctx.personal.get_profile()
    if profile is None or profile.id is None:
        raise ValueError("Import your profile first: careeros profile import <file>")
    facts = ctx.personal.list_facts()
    company = ctx.companies.get(job.company_id)
    jtext = f"{job.title} {job.title} {job.description_raw or ''}"
    tfidf = TfIdf([jtext, *(fact_text(f) for f in facts)])
    jvec = tfidf.vector(jtext)
    wanted = {s.lower() for s in analysis.required_skills + analysis.preferred_skills}
    rel = {
        f.id: tfidf.cosine(jvec, tfidf.vector(fact_text(f)))
        # A bullet that itself names a skill the posting asks for is more relevant.
        + 0.1 * len({s.lower() for s in find_skills(f.description)} & wanted)
        for f in facts
        if f.id
    }
    auth = {a.country: a.status for a in ctx.personal.list_work_authorizations(profile.id)}
    from careeros.apply.answers import MOTIVATION_QUESTION, lookup

    specific = lookup(ctx, MOTIVATION_QUESTION, company_id=job.company_id)
    motivation = (specific.answer if specific else None) or (
        (profile.preferences.get("application") or {}).get("motivation")
    )
    return AppInputs(
        profile,
        job,
        company,
        analysis,
        facts,
        [s.name for s in ctx.personal.list_skills()],
        brief,
        rel,
        auth,
        str(motivation).strip() if motivation else None,
    )


def corpus(inp: AppInputs) -> Corpus:
    p = inp.profile
    profile_texts = [
        p.full_name or "",
        p.email or "",
        p.phone or "",
        p.location or "",
        " ".join(p.links),
        p.graduation_date or "",
        p.education_level or "",
        " ".join(str(t) for t in p.preferences.get("terms", []) or []),
        " ".join(inp.skills),
        inp.motivation or "",
    ]
    other = [
        inp.company.name,
        inp.job.title,
        inp.job.description_raw or "",
        inp.job.location_raw or "",
        inp.job.term or "",
        " ".join(f["text"] for f in inp.brief.facts),
    ]
    other.append(" ".join(inp.job.countries))
    facts = {
        f.id: f"{fact_text(f)} {f.start_date or ''} {f.end_date or ''}"
        for f in inp.facts
        if f.id is not None
    }
    names = [
        inp.job.title,
        inp.company.name,
        *(f.title for f in inp.facts),
        *(f.organization or "" for f in inp.facts),
    ]
    return Corpus(facts, profile_texts, other, names)


def _group(f: ProfileFact) -> str:
    return next((t for t in f.tags if t.startswith("group:")), f"group:{f.id}")


def _dates(f: ProfileFact) -> str:
    if not f.start_date and not f.end_date:
        return ""
    return f"{f.start_date or ''} to {f.end_date or 'present'}".strip()


def first_person(bullet: str) -> str:
    """'Built a tool.' -> 'I built a tool.'; other bullets are returned unchanged."""
    b = bullet.strip().rstrip(".")
    if _PAST.match(b):
        return f"I {b[0].lower()}{b[1:]}."
    return f"{b}."


def education(inp: AppInputs) -> ProfileFact | None:
    edu = [f for f in inp.facts if f.category is FactCategory.EDUCATION]
    heads = [f for f in edu if f.description == f"{f.title}, {f.organization}"]
    pool = heads or edu
    return pool[0] if pool else None


def relevant_skills(inp: AppInputs) -> list[str]:
    have = {s.lower(): s for s in inp.skills}
    wanted = inp.analysis.required_skills + inp.analysis.preferred_skills
    return [have[s.lower()] for s in wanted if s.lower() in have]


# ------------------------------------------------------------------ resume
def resume(inp: AppInputs) -> tuple[str, list[int]]:
    p = inp.profile
    contact = " · ".join(x for x in [p.location, p.email, p.phone, *p.links] if x)
    lines = [f"# {p.full_name}", "", contact, ""]
    used: list[int] = []
    groups: dict[str, list[ProfileFact]] = defaultdict(list)
    for f in inp.facts:
        groups[_group(f)].append(f)
    cats = [
        (FactCategory.EDUCATION, "Education"),
        (FactCategory.EXPERIENCE, "Experience"),
        (FactCategory.PROJECT, "Projects"),
        (FactCategory.AWARD, "Awards"),
        (FactCategory.PUBLICATION, "Publications"),
        (FactCategory.ACTIVITY, "Activities"),
    ]
    budget = MAX_RESUME_BULLETS
    for cat, header in cats:
        gs = [g for g in groups.values() if g[0].category is cat]
        if not gs:
            continue
        if cat is FactCategory.EXPERIENCE:
            gs.sort(key=lambda g: g[0].start_date or "", reverse=True)
        elif cat is not FactCategory.EDUCATION:
            gs.sort(key=lambda g: -max(inp.relevance.get(f.id or 0, 0.0) for f in g))
            gs = gs[:3] if cat is FactCategory.PROJECT else gs[:4]
        lines += [f"## {header}", ""]
        for g in gs:
            head = g[0]
            if cat is FactCategory.EDUCATION:
                title = f"**{head.title}** — {head.organization}"
                body = [f for f in g if f.description != f"{f.title}, {f.organization}"]
                used.append(head.id or 0)
            else:
                org = f", {head.organization}" if head.organization else ""
                title = f"**{head.title}**{org}"
                body = g
            d = _dates(head)
            tech = (
                f" · {', '.join(head.technologies)}"
                if head.technologies and cat is FactCategory.PROJECT
                else ""
            )
            lines.append(f"{title}{f' ({d})' if d else ''}{tech}")
            keep = sorted(body, key=lambda f: -inp.relevance.get(f.id or 0, 0.0))
            n = 1 if cat in (FactCategory.AWARD, FactCategory.ACTIVITY) else 4
            keep = [f for f in body if f in keep[: max(1, min(n, budget))]]
            if cat is FactCategory.EDUCATION:
                keep = body[:2]
            for f in keep:
                lines.append(f"- {f.description.rstrip('.')}")
                used.append(f.id or 0)
                budget -= 1
            lines.append("")
    skills = relevant_skills(inp)
    rest = [s for s in inp.skills if s not in skills]
    if skills or rest:
        lines += ["## Skills", "", ", ".join(skills + rest), ""]
    return "\n".join(lines).rstrip() + "\n", [u for u in used if u]


# ------------------------------------------------------------------ cover letter
def top_facts(inp: AppInputs, n: int = 3) -> list[ProfileFact]:
    work = [f for f in inp.facts if f.category in (FactCategory.EXPERIENCE, FactCategory.PROJECT)]
    work.sort(key=lambda f: -inp.relevance.get(f.id or 0, 0.0))
    picked: list[ProfileFact] = []
    groups: set[str] = set()
    for f in work:
        if _group(f) in groups and len(work) > n:
            continue
        picked.append(f)
        groups.add(_group(f))
        if len(picked) == n:
            break
    return picked


def _fact_sentence(f: ProfileFact) -> str:
    where = f.organization or f.title
    if f.category is FactCategory.PROJECT:
        where = f"my {f.title} project"
    s = first_person(f.description)
    if s.startswith("I "):
        if f.category is FactCategory.EXPERIENCE:
            return f"At {where}, {s}"
        return f"In {where}, {s}"
    return f"{where}: {s}"


def cover_letter(inp: AppInputs) -> tuple[str, list[int]]:
    p, job, co = inp.profile, inp.job, inp.company
    edu = education(inp)
    term = f" for {job.term}" if job.term and job.term.lower() not in job.title.lower() else ""
    intro = f"I am applying for the {job.title} position at {co.name}{term}."
    if edu:
        intro += f" I am studying {edu.title} at {edu.organization}"
        intro += f", graduating in {p.graduation_date}." if p.graduation_date else "."
    facts = top_facts(inp)
    middle = " ".join(_fact_sentence(f) for f in facts)
    skills = relevant_skills(inp)
    skill_line = ""
    if skills:
        listed = ", ".join(skills[:-1]) + (" and " if len(skills) > 1 else "") + skills[-1]
        skill_line = f"\n\nThe role's focus on {listed} matches my background."
    if inp.motivation:
        why = inp.motivation
    else:
        why = "[[PERSONALIZE: one or two sentences, in your own words, on why this team and role"
        if inp.brief.facts:
            why += f' — e.g. something from your research: "{inp.brief.facts[0]["text"][:140]}"'
        why += "]]"
    body = (
        f"Dear Hiring Team at {co.name},\n\n{intro}\n\n{middle}{skill_line}\n\n{why}\n\n"
        "Thank you for considering my application. I would welcome the chance to discuss "
        f"the role.\n\nSincerely,\n{p.full_name}\n{p.email or ''}\n"
    )
    ids = ([edu.id] if edu and edu.id else []) + [f.id for f in facts if f.id]
    return body, ids


# ------------------------------------------------------------------ answers
def _auth_answers(inp: AppInputs) -> list[tuple[str, str]]:
    out = []
    for country in inp.job.countries or ["[[COUNTRY]]"]:
        st = inp.auth.get(country, WorkAuthStatus.UNKNOWN)
        q1 = f"Are you legally authorized to work in {country}?"
        q2 = f"Will you now or in the future require visa sponsorship to work in {country}?"
        a1 = {
            WorkAuthStatus.CITIZEN: "Yes.",
            WorkAuthStatus.PERMANENT_RESIDENT: "Yes.",
            WorkAuthStatus.AUTHORIZED: "Yes.",
            WorkAuthStatus.REQUIRES_SPONSORSHIP: "I would require sponsorship.",
            WorkAuthStatus.NOT_AUTHORIZED: "No.",
        }.get(st, f"[[CONFIRM: your work authorization for {country}]]")
        a2 = {
            WorkAuthStatus.CITIZEN: "No.",
            WorkAuthStatus.PERMANENT_RESIDENT: "No.",
            WorkAuthStatus.REQUIRES_SPONSORSHIP: "Yes.",
        }.get(st, f"[[CONFIRM: whether you need sponsorship in {country}]]")
        out += [(q1, a1), (q2, a2)]
    return out


def answers(inp: AppInputs) -> tuple[str, list[int]]:
    p = inp.profile
    proj = top_facts(inp, 2)
    qa: list[tuple[str, str]] = [
        (
            "Why are you interested in this role?",
            inp.motivation
            or "[[YOUR ANSWER: in your own words. Supporting points CareerOS found: skills the "
            f"role asks for that you have: {', '.join(relevant_skills(inp)) or 'none matched'}"
            "]]",
        ),
        (
            "Describe a relevant project or experience.",
            " ".join(_fact_sentence(f) for f in proj) or "[[YOUR ANSWER]]",
        ),
        *_auth_answers(inp),
        ("Expected graduation date", p.graduation_date or "[[CONFIRM: graduation date]]"),
        (
            "Which term are you available?",
            ", ".join(p.preferences.get("terms") or []) or "[[CONFIRM: available terms]]",
        ),
    ]
    lines = [f"# Application answers — {inp.job.title}, {inp.company.name}", ""]
    for q, a in qa:
        lines += [f"**Q: {q}**", "", a, ""]
    return "\n".join(lines), [f.id for f in proj if f.id]


# ------------------------------------------------------------------ outreach
def why_line(inp: AppInputs, hint: str) -> str:
    return inp.motivation or f"[[PERSONALIZE: {hint}]]"


@dataclass
class Email:
    kind: str
    subject: str
    body: str
    fact_ids: list[int]


def outreach(
    inp: AppInputs, kinds: tuple[str, ...] = ("recruiter", "hiring_manager", "alumni")
) -> list[Email]:
    p, job, co = inp.profile, inp.job, inp.company
    edu = education(inp)
    who = f"I am studying {edu.title} at {edu.organization}" if edu else "I am a student"
    if edu and p.graduation_date:
        who += f", graduating in {p.graduation_date}"
    best = top_facts(inp, 1)
    line = _fact_sentence(best[0]) if best else ""
    sig = "\n".join(x for x in [p.full_name, p.email, p.links[0] if p.links else None] if x)
    subject = f"{job.title} application — {p.full_name}"
    emails = []
    for kind in kinds:
        if kind == "recruiter":
            body = (
                f"Hi [[NAME]],\n\nI recently applied for the {job.title} role at {co.name}. "
                f"{who}. {line}\n\n{why_line(inp, f'one sentence on why {co.name}')}\n\n"
                "Would you be open to a short call, or could you point me to the right person? "
                f"My resume is attached.\n\nThank you,\n{sig}\n"
            )
        elif kind == "hiring_manager":
            body = (
                f"Hi [[NAME]],\n\n{who}, and I applied for the {job.title} role on your team. "
                f"{line}\n\n{why_line(inp, "what about the team's work interests you")}"
                "\n\n"
                "If you have time for a short call in the coming weeks, I would value hearing "
                f"about the team's work. My resume is attached.\n\nBest regards,\n{sig}\n"
            )
            subject_k = f"{job.title} — {p.full_name}"
            emails.append(Email(kind, subject_k, body, [f.id for f in best if f.id]))
            continue
        elif kind == "alumni":
            body = (
                f"Hi [[NAME]],\n\n[[HOW YOU ARE CONNECTED: e.g. we both studied at ...]] {who}, "
                f"and I am applying for the {job.title} role at {co.name}.\n\n"
                f"[[PERSONALIZE: a specific question about their experience at {co.name}]]\n\n"
                "Would you be open to a short chat? I would really appreciate your "
                f"perspective.\n\nThank you,\n{sig}\n"
            )
        else:
            continue
        emails.append(Email(kind, subject, body, [f.id for f in best if f.id]))
    return emails


def follow_up(inp: AppInputs, original_date: str) -> Email:
    p, job, co = inp.profile, inp.job, inp.company
    body = (
        f"Hi [[NAME]],\n\nI wanted to follow up on my note from {original_date[:10]} about the "
        f"{job.title} role at {co.name}. I remain very interested and would be glad to share "
        f"anything that would help.\n\nThank you for your time,\n{p.full_name}\n"
    )
    return Email("follow_up", f"Re: {job.title} application — {p.full_name}", body, [])


def summary(inp: AppInputs) -> dict[str, Any]:
    return {
        "job": inp.job.title,
        "company": inp.company.name,
        "relevant_skills": relevant_skills(inp),
        "top_fact_ids": [f.id for f in top_facts(inp)],
    }
