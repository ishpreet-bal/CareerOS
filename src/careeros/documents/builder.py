"""Document drafts and rendering (M8).

The deterministic builders here produce a truthful baseline with no model at all: resume
bullets are the facts' own descriptions, letters and answers are templates filled from
facts and the posting. Model workers (``documents.workers``) may rewrite them, under the
same truthfulness checks. Rendering is Markdown (PDF later).
"""

from __future__ import annotations

import re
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


THEME_PATTERNS: dict[str, str] = {
    "ai": r"\b(ai|a\.i\.|ml|machine learning|llms?|genai|generative|agents?|agentic|nlp|"
    r"deep learning|applied scien|model)",
    "llm": r"\b(llms?|language models?|genai|generative|nlp|agents?)\b",
    "embedded": r"\b(embedded|firmware|fpga|asic|hardware|digital design|rtl|verilog|"
    r"microcontroller|robot|electrical)",
    "automation": r"\b(automation|business systems|internal tools|workflows?|operations|"
    r"process|enterprise|it)\b",
    "data": r"\b(data|analytics|sql|etl|pipeline)",
    "web": r"\b(front[- ]?end|full[- ]?stack|web|react|next\.js|ui)\b",
    "mobile": r"\b(mobile|ios|android|react native)\b",
    "swe": r"\b(software|backend|back-end|developer|platform|infrastructure)",
}
INTRO_ORDER = ("ai", "embedded", "automation", "web")


SPECIFIC_THEMES = frozenset({"ai", "llm", "embedded", "web", "mobile", "fullstack"})
_BOILERPLATE = {"listing", "data", "simplifyjobs", "internship", "intern", "terms", "degrees"}


def theme_weights(title: str, analysis: dict[str, Any]) -> dict[str, float]:
    """How strongly a posting is about each theme: the title counts three times as much
    as skills/keywords, and specific themes (AI, embedded, web) outweigh generic ones."""
    rest = " ".join(
        [*analysis.get("required_skills", []), *analysis.get("preferred_skills", []),
         *[k for k in analysis.get("keywords", []) if k.lower() not in _BOILERPLATE]]
    ).lower()  # fmt: skip
    weights: dict[str, float] = {}
    for theme, rx in THEME_PATTERNS.items():
        w = 3.0 * bool(re.search(rx, title.lower())) + 1.0 * bool(re.search(rx, rest))
        if w:
            weights[theme] = w * (2.0 if theme in SPECIFIC_THEMES else 1.0)
    if "web" in weights or "mobile" in weights:
        weights["fullstack"] = max(weights.get("web", 0), weights.get("mobile", 0))
    return weights


def job_themes(title: str, analysis: dict[str, Any]) -> set[str]:
    return set(theme_weights(title, analysis))


_TERM = re.compile(r"\b(Winter|Spring|Summer|Fall|Autumn)\s*(?:term\s*)?'?(20\d\d|\d\d)\b", re.I)


def posting_terms_named(text: str) -> list[str]:
    """Terms the posting names ("Summer 2027", "Fall '27"), in order, normalised."""
    out: list[str] = []
    for season, year in _TERM.findall(text):
        name = "Fall" if season.lower() == "autumn" else season.capitalize()
        term = f"{name} {year if len(year) == 4 else '20' + year}"
        if term not in out:
            out.append(term)
    return out


def availability_sentence(profile: CandidateProfile, posting_text: str) -> str:
    """Name the posting's own term when it lists one you can take (more useful to a
    recruiter than a two-year range); otherwise say when you can start."""
    terms = [str(t) for t in profile.preferences.get("terms") or []]
    if not terms:
        return ""
    wanted = [t for t in posting_terms_named(posting_text) if t in terms]
    if wanted:
        last = terms.index(wanted[-1])
        nxt = terms[last + 1] if last + 1 < len(terms) else None
        named = " and ".join(wanted)
        s = f"I'm available for the {named} term{'s' if len(wanted) > 1 else ''}"
        return s + (f", and I can extend into {nxt} if a longer placement helps." if nxt else ".")
    if len(terms) == 1:
        return f"I'm available for the {terms[0]} term."
    return (
        f"I'm available starting {terms[0]}, for any internship or co-op term through {terms[-1]}."
    )


def _paragraph_letter(
    profile: CandidateProfile,
    facts: list[ProfileFact],
    job_title: str,
    company: str,
    analysis: dict[str, Any],
    *,
    posting_text: str = "",
    min_words: int = 340,
    max_words: int = 450,
) -> tuple[str, list[int]] | None:
    """A full-page letter (about 350-450 words) from the profile's own material:

    1. opening - the role and employer, who you are, why this kind of work;
    2-3. stories - the paragraphs that best fit the posting's themes (a third, also
       relevant, when the page has room for it: content before spacing);
    4. how you work - ``preferences.letter_voice`` (your own words; one paragraph, or
       one per theme with a ``default``);
    5. availability (your terms) and a direct close.

    None when the profile has no letter paragraphs."""
    prefs = profile.preferences
    paras = prefs.get("letter_paragraphs") or []
    by_key = {f.fact_key: f for f in facts if f.fact_key}
    weights = theme_weights(job_title, analysis)
    themes = set(weights)
    scored = []
    for i, para in enumerate(paras):
        keys = [str(k) for k in para.get("facts", [])]
        if not para.get("text") or not keys or any(k not in by_key for k in keys):
            continue
        overlap = sum(weights.get(str(t), 0.0) for t in para.get("themes", []))
        scored.append((overlap, -i, para, [by_key[k].id for k in keys]))
    if not scored:
        return None
    scored.sort(key=lambda x: (x[0], x[1]), reverse=True)
    edu = next((f for f in facts if f.category is FactCategory.EDUCATION), None)
    ranked_themes = sorted((t for t in INTRO_ORDER if t in themes), key=lambda t: -weights[t])
    intros = prefs.get("letter_intros") or {}
    whys = prefs.get("letter_why") or {}
    intro = next((str(intros[t]) for t in ranked_themes if t in intros), "")
    why = next((str(whys[t]) for t in ranked_themes if t in whys), "")

    opening = f"I'm applying for the {job_title} role at {company}."
    if edu and edu.organization:
        degree = re.sub(r"^B\.Eng\.\s*", "", edu.title.replace(" (in progress)", ""))
        opening += f" I study {degree} at {edu.organization}."
    opening += "".join(f" {x}" for x in (intro, why) if x)

    # letter_voice: one paragraph, or a mapping theme -> paragraph (plus "default").
    raw_voice = prefs.get("letter_voice") or ""
    if isinstance(raw_voice, dict):
        raw_voice = next(
            (raw_voice[t] for t in ranked_themes if t in raw_voice), raw_voice.get("default", "")
        )
    voice = str(raw_voice).strip()
    avail = availability_sentence(profile, f"{job_title}\n{posting_text}")
    site = next(
        (link for link in profile.links if "linkedin" not in link and "github" not in link), None
    )
    close = f"{avail} " if avail else ""
    close += f"I'd be glad to talk about how I could help the team at {company}."
    if site:
        shown = re.sub(r"^https?://(www\.)?", "", site).rstrip("/")
        close += f" My resume has the details, and {shown} has write-ups of these projects."

    chosen = scored[:2]

    def assemble(stories: list[Any]) -> str:
        body = [str(p[2]["text"]).strip() for p in stories]
        middle = (
            [voice + f" That is the kind of work I'd like to keep doing at {company}."]
            if voice
            else []
        )
        return "\n\n".join(
            [f"Dear {company} hiring team,", opening, *body, *middle, close,
             f"Thanks for reading,\n{profile.full_name or ''}".rstrip()]
        ) + "\n"  # fmt: skip

    letter = assemble(chosen)
    extra = 2
    while len(letter.split()) < min_words and extra < len(scored):
        chosen = [*chosen, scored[extra]]
        extra += 1
        letter = assemble(chosen)
    # Room left on the page goes to another story that fits this posting, not to spacing.
    if len(chosen) == 2 and len(scored) > 2 and scored[2][0] > 0:
        longer = assemble([*chosen, scored[2]])
        if len(longer.split()) <= max_words:
            chosen, letter = [*chosen, scored[2]], longer
    cited = [fid for *_, ids in chosen for fid in ids if fid] + ([edu.id] if edu and edu.id else [])
    return letter, cited


def build_letter(
    profile: CandidateProfile,
    facts: list[ProfileFact],
    job_title: str,
    company: str,
    analysis: dict[str, Any],
    top_fact_ids: list[int] | None = None,
    have_terms: list[str] | None = None,
    posting_text: str = "",
) -> tuple[str, list[int]]:
    """A truthful template letter that also follows the writing rules in
    ``quality/human_style.py``. Uses the profile's own letter paragraphs when it has them
    (picked by the posting's themes); otherwise sentences built from facts. Returns
    (text, cited fact ids)."""
    composed = _paragraph_letter(
        profile, facts, job_title, company, analysis, posting_text=posting_text
    )
    if composed is not None:
        return composed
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
    facts: list[ProfileFact],
    job_title: str,
    company: str,
    analysis: dict[str, Any],
    profile: CandidateProfile | None = None,
) -> list[dict[str, Any]]:
    """Common application questions. With the profile's letter paragraphs, answers reuse
    the best-fitting ones (your own words); otherwise short fact-based answers."""
    if profile is not None and profile.preferences.get("letter_paragraphs"):
        composed = _paragraph_letter(profile, facts, job_title, company, analysis)
        if composed is not None:
            letter, cited = composed
            parts = letter.split("\n\n")
            intro, body = parts[1], parts[2:-2]
            return [
                {"question": DEFAULT_QUESTIONS[0], "answer": " ".join([intro, *body[:1]]),
                 "fact_ids": cited},
                {
                    "question": DEFAULT_QUESTIONS[1],
                    "answer": body[1] if len(body) > 2 else body[0],
                    "fact_ids": cited,
                },
            ]  # fmt: skip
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
