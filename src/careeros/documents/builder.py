"""Document drafts and rendering (M8).

The deterministic builders here produce a truthful baseline with no model at all: resume
bullets are the facts' own descriptions, letters and answers are templates filled from
facts and the posting. Model workers (``documents.workers``) may rewrite them, under the
same truthfulness checks. Rendering is Markdown (PDF later).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from careeros.domain.models import CandidateProfile, FactCategory, ProfileFact, Skill

SECTION_ORDER = [
    (FactCategory.EDUCATION, "Education"),
    (FactCategory.EXPERIENCE, "Experience"),
    (FactCategory.PROJECT, "Projects"),
    (FactCategory.PUBLICATION, "Publications"),
    (FactCategory.AWARD, "Awards"),
    (FactCategory.ACTIVITY, "Activities"),
    (FactCategory.OTHER, "Other"),
]
_PAST_VERBS = frozenset(
    [
        "built",
        "wrote",
        "led",
        "ran",
        "made",
        "taught",
        "drew",
        "grew",
        "won",
        "set",
        "put",
        "held",
        "kept",
        "began",
        "brought",
        "sought",
        "thought",
        "found",
        "shipped",
    ]
)
_PRESENT_VERBS = frozenset(
    [
        "write",
        "own",
        "manage",
        "coordinate",
        "secure",
        "build",
        "design",
        "lead",
        "run",
        "maintain",
        "develop",
        "support",
        "help",
        "teach",
        "create",
    ]
)
DEFAULT_QUESTIONS = (
    "Why are you interested in this role?",
    "Describe a project you are proud of.",
)


def grounding(facts: list[ProfileFact]) -> list[dict[str, Any]]:
    """Facts in the compact form given to workers and models: id, text, technologies."""
    out = []
    for f in facts:
        when = " - ".join(x for x in (f.start_date, f.end_date) if x)
        metrics = ", ".join(f"{k}: {v}" for k, v in f.metrics.items())
        text = " | ".join(
            x
            for x in (f.category.value, f.title, f.organization, when, f.description, metrics)
            if x
        )
        out.append(
            {
                "id": f.id,
                "category": f.category.value,
                "text": text,
                "description": f.description,
                "technologies": list(f.technologies),
            }
        )
    return out


def relevance(f: ProfileFact, analysis: dict[str, Any], top_fact_ids: list[int]) -> float:
    wanted = {s.lower() for s in analysis.get("required_skills", [])}
    nice = {s.lower() for s in analysis.get("preferred_skills", [])}
    keywords = {k.lower() for k in analysis.get("keywords", [])}
    text = (f.title + " " + f.description).lower()
    techs = {t.lower() for t in f.technologies}
    score = 2.0 * len(techs & wanted) + 1.0 * len(techs & nice)
    score += 0.3 * sum(1 for k in keywords if k in text)
    if f.id in top_fact_ids:
        score += 1.5 - 0.3 * top_fact_ids.index(f.id)
    return score


@dataclass
class ResumeDraft:
    header: dict[str, Any]
    #: (section title, [ {text, fact_ids, title, organization, dates} ])
    sections: list[tuple[str, list[dict[str, Any]]]] = field(default_factory=list)
    skills: list[str] = field(default_factory=list)

    def bullets(self) -> list[dict[str, Any]]:
        return [b for _, items in self.sections for b in items]


def header_of(profile: CandidateProfile) -> dict[str, Any]:
    return {
        "name": profile.full_name or "",
        "email": profile.email,
        "phone": profile.phone,
        "location": profile.location,
        "links": list(profile.links),
    }


def build_resume(
    profile: CandidateProfile,
    facts: list[ProfileFact],
    skills: list[Skill],
    analysis: dict[str, Any],
    top_fact_ids: list[int] | None = None,
    max_items: int = 8,
    rewrites: dict[int, str] | None = None,
) -> ResumeDraft:
    """Pick the most relevant facts (education always kept) and order them by relevance.
    ``rewrites`` maps fact id -> an already-checked bullet text (from a model)."""
    top = top_fact_ids or []
    ranked = sorted(facts, key=lambda f: relevance(f, analysis, top), reverse=True)
    chosen = [f for f in facts if f.category is FactCategory.EDUCATION]
    for f in ranked:
        if len(chosen) >= max_items:
            break
        if f not in chosen:
            chosen.append(f)
    draft = ResumeDraft(header=header_of(profile))
    for cat, title in SECTION_ORDER:
        items = sorted(
            (f for f in chosen if f.category is cat),
            key=lambda f: relevance(f, analysis, top),
            reverse=True,
        )
        if items:
            draft.sections.append(
                (
                    title,
                    [
                        {
                            "text": (rewrites or {}).get(f.id or -1, f.description),
                            "fact_ids": [f.id],
                            "title": f.title,
                            "organization": f.organization,
                            "dates": " - ".join(x for x in (f.start_date, f.end_date) if x),
                        }
                        for f in items
                    ],
                )
            )
    wanted = [s.lower() for s in analysis.get("required_skills", [])] + [
        s.lower() for s in analysis.get("preferred_skills", [])
    ]
    evidenced = [s for s in skills if s.evidence_fact_ids]
    evidenced.sort(key=lambda s: wanted.index(s.name.lower()) if s.name.lower() in wanted else 99)
    draft.skills = [s.name for s in evidenced]
    return draft


def render_resume(d: ResumeDraft) -> str:
    h = d.header
    contact = " | ".join(
        x for x in [h.get("email"), h.get("phone"), h.get("location"), *h.get("links", [])] if x
    )
    lines = [f"# {h.get('name') or 'Your Name'}", ""]
    if contact:
        lines += [contact, ""]
    for title, items in d.sections:
        lines += [f"## {title}", ""]
        for b in items:
            head = f"**{b['title']}**" + (f", {b['organization']}" if b.get("organization") else "")
            if b.get("dates"):
                head += f" ({b['dates']})"
            lines += [head, f"- {b['text']}", ""]
    if d.skills:
        lines += ["## Skills", "", ", ".join(d.skills), ""]
    return "\n".join(lines).rstrip() + "\n"


def _lower_first(text: str) -> str:
    return text[:1].lower() + text[1:] if text and not text[:2].isupper() else text


def claim_sentence(f: ProfileFact, *, lead: bool = True) -> str:
    """A first-person sentence that says exactly what the fact says (truthful by
    construction: the words are the fact's own, only the grammar changes)."""
    desc = f.description.rstrip(".")
    first = desc.split(" ", 1)[0]
    low = first.lower()
    where = (
        f"At {f.organization}, "
        if lead and f.organization and f.category is FactCategory.EXPERIENCE
        else ""
    )
    # "For Pockit, I'm building Pockit..." would repeat itself: skip the lead then.
    name = f.title.split(" (")[0].split()[0].lower()
    if f.category is FactCategory.PROJECT and lead and name not in desc.lower()[:60]:
        where = f"For {f.title}, "
    if low.endswith("ing"):
        return f"{where}I'm {_lower_first(desc)}."
    if low.endswith("ed") or low in _PAST_VERBS or low in _PRESENT_VERBS:
        return f"{where}I {_lower_first(desc)}."
    if low in ("primary", "lead", "main"):
        return f"{where}I'm the {_lower_first(desc)}."
    if low in ("one", "part"):
        return f"{where}I'm {_lower_first(desc)}."
    return f'My {f.category.value} "{f.title}": {desc}.'


def build_letter(
    profile: CandidateProfile,
    facts: list[ProfileFact],
    job_title: str,
    company: str,
    analysis: dict[str, Any],
    top_fact_ids: list[int] | None = None,
    have_terms: list[str] | None = None,
) -> tuple[str, list[int]]:
    """A plain, truthful template letter that also follows the writing rules in
    ``quality/human_style.py``: names the employer, uses the posting's own terms, varies
    sentence length, no stock phrases or em dashes. Returns (text, cited fact ids)."""
    ranked = sorted(
        (f for f in facts if f.category is not FactCategory.EDUCATION),
        key=lambda f: relevance(f, analysis, top_fact_ids or []),
        reverse=True,
    )[:2]
    edu = next((f for f in facts if f.category is FactCategory.EDUCATION), None)
    cited = [f.id for f in ranked if f.id] + ([edu.id] if edu and edu.id else [])
    opening = f"I'm applying for the {job_title} role."
    if edu:
        degree = edu.title.replace(" (in progress)", "")
        opening += (
            f" I'm working toward a {degree} at {edu.organization}." if edu.organization else ""
        )
    terms = (have_terms or analysis.get("required_skills") or [])[:2]
    resp = analysis.get("responsibilities") or []
    hook = ""
    if terms:
        hook = f"The posting asks for {' and '.join(terms)} experience. "
    elif resp:
        hook = f"The posting describes the work as: {resp[0].rstrip('.')}. "
    body = [hook + claim_sentence(ranked[0])] if ranked else []
    if len(ranked) > 1:
        body.append(
            claim_sentence(ranked[1], lead=ranked[1].organization != ranked[0].organization)
            + f" I'd like to bring that kind of work to {company}."
        )
    elif ranked:
        body[-1] += f" I'd like to bring that kind of work to {company}."
    paras = [
        f"Dear {company} hiring team,",
        opening,
        *body,
        "Thanks for reading. My resume has the details, and I'm happy to walk through any of it.",
        f"Sincerely,\n{profile.full_name or ''}".rstrip(),
    ]
    return "\n\n".join(paras) + "\n", cited


def build_answers(
    facts: list[ProfileFact], job_title: str, company: str, analysis: dict[str, Any]
) -> list[dict[str, Any]]:
    ranked = sorted(
        (f for f in facts if f.category in (FactCategory.PROJECT, FactCategory.EXPERIENCE)),
        key=lambda f: relevance(f, analysis, []),
        reverse=True,
    )
    out = []
    if ranked:
        f = ranked[0]
        out.append(
            {
                "question": DEFAULT_QUESTIONS[0],
                "answer": f"The {job_title} role at {company} builds on my {f.category.value} "
                f'"{f.title}": {f.description}',
                "fact_ids": [f.id],
            }
        )
        g = ranked[-1] if len(ranked) > 1 else f
        out.append(
            {
                "question": DEFAULT_QUESTIONS[1],
                "answer": f'My {g.category.value} "{g.title}": {g.description}',
                "fact_ids": [g.id],
            }
        )
    return out


def render_answers(answers: list[dict[str, Any]]) -> str:
    lines = ["# Application answers", ""]
    for a in answers:
        lines += [f"## {a['question']}", "", str(a["answer"]), ""]
    return "\n".join(lines).rstrip() + "\n"
