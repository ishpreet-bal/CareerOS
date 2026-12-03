"""Answer every field of an application form from what CareerOS knows about you.

Sources, in order:

1. your standing answers - ``preferences.application.rules`` (question pattern -> answer),
   which also collects every answer you give on a review page, so a question is asked
   once and remembered;
2. your profile - name, email, phone, address, links, school, current employer;
3. ``preferences.application`` - work authorization, sponsorship, relocation, how you
   heard, demographic choices (default: decline to self-identify);
4. the application package - resume and cover letter files, and the drafted answers
   (already fact-checked against your profile).

A required question nothing can answer truthfully is marked ``needs_you``; it is never
guessed. Work authorization and sponsorship are never assumed.
"""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from careeros.apply.forms import FormField
from careeros.documents.builder import posting_terms_named
from careeros.domain.models import CandidateProfile, FactCategory, ProfileFact

DECLINE = re.compile(
    r"decline|not wish|don.t wish|do not want|prefer not|not to (answer|disclose|say)|"
    r"choose not|rather not",
    re.I,
)


@dataclass
class Answer:
    key: str
    label: str
    kind: str
    required: bool
    value: Any = None  # str | list[str] | bool | None
    source: str = ""
    status: str = "ok"  # ok | needs_you | skip
    note: str = ""
    options: list[str] = field(default_factory=list)
    section: str = "application"

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> Answer:
        return cls(**d)

    @property
    def display(self) -> str:
        if self.status == "skip":
            return "(left blank)"
        if self.status == "needs_you":
            return "NEEDS YOUR ANSWER"
        if isinstance(self.value, bool):
            return "Yes" if self.value else "No"
        if isinstance(self.value, list):
            return ", ".join(map(str, self.value))
        return str(self.value)


def pick_option(options: list[str], wanted: Any) -> str | None:
    """The option that says ``wanted`` (bool -> Yes/No, "decline" -> the opt-out)."""
    if not options:
        return None
    if isinstance(wanted, bool):
        rx = re.compile(
            r"^\s*(yes|true|i am|i do|i have|i will)\b" if wanted else r"^\s*no\b", re.I
        )
        hit = [o for o in options if rx.search(o)]
        return hit[0] if hit else None
    w = str(wanted).strip().lower()
    if w in ("decline", "prefer not to say", "decline to self-identify"):
        hit = [o for o in options if DECLINE.search(o)]
        return hit[0] if hit else None
    for o in options:
        if o.strip().lower() == w:
            return o
    hit = [o for o in options if w and w in o.lower()]
    if len(hit) == 1:
        return hit[0]
    hit = [o for o in options if o.strip() and o.strip().lower() in w]
    return max(hit, key=len) if hit else None


def _pick_polar(options: list[str], yes: bool) -> str | None:
    hit = pick_option(options, yes)
    if hit:
        return hit
    rx = re.compile(
        r"\bwithout\b|\bcan\b|\bdo not need\b" if yes else r"\bwill need\b|\brequire", re.I
    )
    return next((o for o in options if rx.search(o)), None)


def parse_answers_md(text: str) -> dict[str, str]:
    """``answers.md`` (## question / answer) -> {question: answer}."""
    out: dict[str, str] = {}
    for block in re.split(r"^## ", text, flags=re.M)[1:]:
        q, _, a = block.partition("\n")
        out[q.strip()] = a.strip()
    return out


@dataclass
class Knowledge:
    profile: CandidateProfile
    facts: list[ProfileFact]
    job_title: str
    company: str
    countries: list[str]
    posting_text: str
    folder: Path | None
    #: Answers you gave on earlier review pages (apply/saved-answers.json).
    rules: list[dict[str, Any]] = field(default_factory=list)
    #: Skills with evidence in your profile (only these are ever claimed).
    skills: list[str] = field(default_factory=list)

    @property
    def app(self) -> dict[str, Any]:
        a = self.profile.preferences.get("application")
        return a if isinstance(a, dict) else {}

    def edu(self) -> ProfileFact | None:
        return next((f for f in self.facts if f.category is FactCategory.EDUCATION), None)

    def current_employer(self) -> str | None:
        jobs = [
            f for f in self.facts
            if f.category is FactCategory.EXPERIENCE and f.organization and not f.end_date
            and "founder" not in f.title.lower()
        ]  # fmt: skip
        jobs.sort(key=lambda f: f.start_date or "", reverse=True)
        return jobs[0].organization if jobs else None

    def link(self, word: str) -> str | None:
        return next((u for u in self.profile.links if word in u.lower()), None)

    def website(self) -> str | None:
        return next(
            (u for u in self.profile.links if "linkedin" not in u and "github" not in u), None
        )

    def drafted(self) -> dict[str, str]:
        if self.folder and (self.folder / "answers.md").exists():
            return parse_answers_md((self.folder / "answers.md").read_text(encoding="utf-8"))
        return {}

    def letter(self) -> str | None:
        if self.folder and (self.folder / "cover_letter.md").exists():
            return (self.folder / "cover_letter.md").read_text(encoding="utf-8").strip()
        return None

    def file(self, name: str) -> str | None:
        if self.folder and (self.folder / name).exists():
            return str(self.folder / name)
        return None


def _country(label: str, k: Knowledge) -> str:
    low = label.lower()
    if "canad" in low:
        return "CA"
    if re.search(r"united states|\bu\.?s\.?a?\b|america", low):
        return "US"
    return k.countries[0] if k.countries else "US"


def _yes_no(value: Any) -> bool | None:
    if isinstance(value, bool):
        return value
    if isinstance(value, str) and value.strip().lower() in ("yes", "true", "no", "false"):
        return value.strip().lower() in ("yes", "true")
    return None


def _rule(label: str, k: Knowledge) -> Any:
    for r in [*k.rules, *(k.app.get("rules") or [])]:
        if not isinstance(r, dict) or "match" not in r:
            continue
        if re.search(str(r["match"]), label, re.I):
            return r.get("answer")
    return None


#: Questions that exist to check a person (not software) is applying. CareerOS never
#: answers these; an application that has one is left for you to finish yourself.
HUMAN_CHECK = re.compile(
    r"submitted directly by the applicant|application verification|not a (ro)?bot|"
    r"are you (a )?human|prove you.re human|verification question",
    re.I,
)


def is_human_check(f: FormField) -> bool:
    return bool(HUMAN_CHECK.search(f"{f.label} {f.description}"))


def _value_for(f: FormField, k: Knowledge) -> tuple[Any, str]:
    """(value, source); value None means nothing known."""
    label = f.label.strip()
    low = label.lower()
    if is_human_check(f):
        return None, ""
    app = k.app
    name = (k.profile.full_name or "").split()
    ruled = _rule(label, k)
    if ruled is not None:
        return ruled, "your saved answer"
    key = f.key.lower()

    # identity
    if key in ("first_name",) or re.fullmatch(r"(legal )?first name", low):
        return (name[0] if name else None), "profile"
    if key in ("last_name",) or re.fullmatch(r"(legal )?last name|surname|family name", low):
        return (" ".join(name[1:]) if len(name) > 1 else None), "profile"
    if key in ("name", "_systemfield_name") or re.fullmatch(r"(full |legal )?name", low):
        return k.profile.full_name, "profile"
    if "preferred name" in low or "preferred first name" in low:
        return app.get("preferred_name") or (name[0] if name else None), "profile"
    if key in ("email", "_systemfield_email") or re.fullmatch(r"e-?mail( address)?", low):
        return k.profile.email, "profile"
    if key == "phone" or re.search(r"\bphone\b", low):
        return app.get("phone"), "profile"
    if "pronoun" in low:
        return app.get("pronouns"), "profile"

    # documents
    if f.kind == "file":
        if "cover" in low:
            return k.file("cover_letter.pdf"), "package"
        if re.search(r"resume|cv\b", low) or key in ("resume", "_systemfield_resume"):
            return k.file("resume.pdf"), "package"
        return None, ""
    if re.search(r"cover letter", low) and f.kind in ("textarea", "text"):
        return k.letter(), "package"

    # links
    if "linkedin" in low:
        return k.link("linkedin"), "profile"
    if "github" in low and not re.search(r"portfolio|website", low):
        return k.link("github"), "profile"
    if re.search(r"github or portfolio|portfolio|personal (web)?site|website|other website", low):
        return k.website() or k.link("github"), "profile"

    # location and address
    if re.search(r"mailing address|street address|home address|^address", low):
        return app.get("address"), "profile"
    if re.search(r"postal|zip", low):
        return app.get("postal_code"), "profile"
    if f.kind == "location" or re.fullmatch(r"(current )?(location|city)( \(city.*\))?", low):
        return app.get("city") or k.profile.location, "profile"
    if re.search(r"current (company|employer)|^company$", low):
        return k.current_employer(), "profile"

    # education
    edu = k.edu()
    if re.search(
        r"^(name of )?(your )?(current )?(school|college|university|institution)\b|"
        r"college or university|school name|university name|which (school|university)|"
        r"(school|university) (you )?(attend|are attending)",
        low,
    ) and not re.search(r"year|schedule|enrolled|graduat|experience", low):
        return (edu.organization if edu else None), "profile"
    if re.search(r"major|field of study|discipline|area of study|program of study", low):
        degree = re.sub(r"^B\.\s?\w+\.?\s*|\s*\(in progress\)", "", edu.title) if edu else None
        return degree, "profile"
    if re.search(r"degree|program type|level of (study|education)|enrolled in", low) and f.options:
        hit = next(
            (o for o in f.options
             if re.search(r"bachelor|undergrad|b\.?\s?s\b|b\.?\s?eng|b\.?a\.?sc", o, re.I)),
            None,
        )  # fmt: skip
        return hit, "profile"
    if re.search(r"graduat", low) and re.search(r"date|when|expected|year|month", low):
        grad = app.get("graduation") or k.profile.graduation_date
        if grad and f.kind == "date":
            return f"{str(grad)[:7]}-01", "profile"
        return grad, "profile"
    if re.search(r"\bgpa\b|grade point", low):
        return app.get("gpa"), "profile"

    # work authorization (never assumed)
    if re.search(r"sponsor", low):
        country = _country(label, k)
        spon = (app.get("sponsorship") or {}).get(country)
        auth = (app.get("authorized") or {}).get(country)
        if re.search(r"without (the need for |requiring |any )?(visa )?sponsor", low):
            # "Can you work WITHOUT sponsorship?" - yes only if authorized and no sponsorship
            if auth is None or spon is None:
                return None, ""
            ok = bool(auth) and not bool(spon)
            if f.options:
                return _pick_polar(f.options, ok), "your answer"
            return ok, "your answer"
        if (
            spon is False
            and f.options
            and not any(re.match(r"\s*(yes|no)\b", o, re.I) for o in f.options)
        ):
            none = next(
                (o for o in f.options if re.match(r"\s*(none|n/a|not applicable)", o, re.I)), None
            )
            return none, "your answer"
        return spon, "your answer"
    if re.search(r"(authori[sz]ed|eligible|legal(ly)? (right|able)) to work", low):
        auth = (app.get("authorized") or {}).get(_country(label, k))
        return auth, "your answer"

    # the job itself
    if re.search(r"which term|term\(s\)|terms? (would|are) you|internship term|season", low):
        wanted = [t for t in posting_terms_named(f"{k.job_title}\n{k.posting_text}")
                  if t in [str(x) for x in k.profile.preferences.get("terms") or []]]  # fmt: skip
        seasons = [t.split()[0] for t in wanted] or [
            str(t).split()[0] for t in (k.profile.preferences.get("terms") or [])[:1]
        ]
        return seasons, "your terms"
    if re.search(
        r"in[- ]person|on-?site|relocat|commut|aware that this (internship|role|position) "
        r"will be in|able to work (from|in|at)",
        low,
    ):
        return app.get("in_person"), "your answer"
    if re.search(r"how did you (hear|find|learn)|where did you (hear|find)|referr?al source", low):
        return app.get("how_heard") or "Company website", "your answer"
    if re.search(r"full[- ]time.*after|after (your|the) internship|return offer", low):
        return app.get("full_time_after"), "your answer"

    if re.search(r"how many (prior |previous )?internships", low):
        return _internships(f, k), "profile"
    if re.search(r"technolog|tech stack|languages|frameworks|tools", low) and re.search(
        r"experience|comfortable|familiar|proficien|worked with|used", low
    ):
        return _known_tech(f, k, ai=bool(re.search(r"\bai\b|machine learning|llm", low))), (
            "your skills"
        )

    # demographic questions: your choice, declined unless you say otherwise
    eeo = app.get("eeo") or {}
    for word, keyname in (
        ("gender", "gender"), ("sex", "gender"), ("race", "race"), ("ethnic", "race"),
        ("hispanic", "race"), ("veteran", "veteran"), ("disab", "disability"),
        ("sexual orientation", "orientation"), ("transgender", "transgender"),
    ):  # fmt: skip
        if word in low or (f.section == "eeo" and word in key):
            return eeo.get(keyname, "decline"), "demographics (your choice)"

    # consent / acknowledgement
    if f.options and re.search(
        r"\b(acknowledge|consent|agree|privacy (policy|notice)|i certify|i understand)\b", low
    ):
        yes = pick_option(f.options, True) or next(
            (o for o in f.options if re.search(r"agree|acknowledge|consent|accept", o, re.I)),
            None,
        )
        return yes, "acknowledgement"

    # written answers: drafted from your own paragraphs and checked against your facts
    drafted = k.drafted()
    if f.kind in ("textarea", "text") and drafted:
        why, project = [*drafted.values(), "", ""][:2]
        if re.search(r"\bwhy\b|interest(ed)? in|motivat|excite|draws you", low):
            return why or None, "drafted from your paragraphs"
        if re.search(r"bullet points|exceptional|accomplish|achievement", low):
            return _bullets(k), "your resume bullets"
        if re.search(r"project|proud|tell us about|describe (a|an|your)|experience with", low):
            return project or None, "drafted from your paragraphs"
    return None, ""


_AI_SKILL = re.compile(
    r"api|llm|agent|rag|tool use|prompt|pytorch|hugging|langchain|openai|anthropic|claude", re.I
)


def _internships(f: FormField, k: Knowledge) -> str | None:
    """How many internships/co-ops (distinct employers) your profile lists."""
    orgs = {
        x.organization
        for x in k.facts
        if x.category is FactCategory.EXPERIENCE
        and x.organization
        and re.search(r"intern|co-?op", x.title, re.I)
    }
    n = str(len(orgs))
    if not f.options:
        return n
    return pick_option(f.options, n) or next((o for o in f.options if o.startswith(n)), None)


def _known_tech(f: FormField, k: Knowledge, *, ai: bool) -> Any:
    """Only technologies with evidence in your profile."""
    known = {s.lower() for s in k.skills}
    if f.options:
        hit = [
            o
            for o in f.options
            if any(part.strip().lower() in known for part in re.split(r"[,/]", o))
        ]
        return hit or None
    chosen = [s for s in k.skills if _AI_SKILL.search(s)] if ai else k.skills[:12]
    return ", ".join(chosen) or None


def _bullets(k: Knowledge, n: int = 3) -> str | None:
    if not k.folder or not (k.folder / "resume.md").exists():
        return None
    lines = [
        ln[2:].strip()
        for ln in (k.folder / "resume.md").read_text(encoding="utf-8").splitlines()
        if ln.startswith("- ") and len(ln) > 60
    ]
    return "\n".join(f"- {ln}" for ln in lines[:n]) or None


def resolve(fields: list[FormField], k: Knowledge) -> list[Answer]:
    out: list[Answer] = []
    for f in fields:
        a = Answer(f.key, f.label, f.kind, f.required, options=list(f.options), section=f.section)
        value, source = _value_for(f, k)
        if f.kind in ("select", "multiselect", "boolean") and value is not None:
            if f.kind == "boolean":
                yn = _yes_no(value)
                value = yn if yn is not None else None
            elif f.kind == "multiselect":
                wanted = value if isinstance(value, list) else [value]
                picked = [p for p in (pick_option(f.options, w) for w in wanted) if p]
                value = picked or None
            else:
                yn = _yes_no(value)
                value = pick_option(f.options, yn if yn is not None else value)
        if is_human_check(f):
            a.status = "needs_you"
            a.note = "checks that a person is applying: CareerOS leaves this application to you"
        elif value in (None, "", []):
            a.status = "needs_you" if f.required else "skip"
            if f.required:
                a.note = "required, and nothing in your profile answers it truthfully"
        else:
            a.value, a.source = value, source
        out.append(a)
    return out
