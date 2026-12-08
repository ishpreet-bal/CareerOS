"""Import a candidate profile from YAML or Markdown-with-front-matter (M5).

The file is the user's own, kept outside any git repository. Every resume bullet becomes
one atomic, citable ``profile_fact``; documents may only state what these facts say.
Work authorization is taken only from what the file states explicitly (amendment A3):
any country not listed is ``unknown``.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from careeros.context import AppContext
from careeros.core.clock import utc_now_iso
from careeros.core.db import to_json
from careeros.core.errors import CareerOSError
from careeros.domain.models import (
    CandidateProfile,
    Document,
    DocumentKind,
    FactCategory,
    ProfileFact,
    WorkAuthorization,
    WorkAuthStatus,
)
from careeros.profile.style import build_profile
from careeros.storage.location import find_git_root
from careeros.text import find_skills, slug

_DATE = re.compile(r"^(\d{4})(-(0[1-9]|1[0-2]))?$")
_SECTIONS: dict[str, FactCategory] = {
    "experience": FactCategory.EXPERIENCE,
    "projects": FactCategory.PROJECT,
    "awards": FactCategory.AWARD,
    "activities": FactCategory.ACTIVITY,
    "publications": FactCategory.PUBLICATION,
}
_AUTH = {s.value for s in WorkAuthStatus} - {"unknown"}


class ProfileImportError(CareerOSError):
    pass


@dataclass
class ParsedProfile:
    data: dict[str, Any]
    base_dir: Path
    samples: list[tuple[str, str]] = field(default_factory=list)  # (title, text)


@dataclass
class Validation:
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.errors


@dataclass
class ImportSummary:
    profile_version: int
    facts: int
    skills: int
    samples: int
    work_authorization: dict[str, str]
    warnings: list[str]


def parse_file(path: Path) -> ParsedProfile:
    text = path.read_text(encoding="utf-8")
    samples: list[tuple[str, str]] = []
    if path.suffix.lower() in (".md", ".markdown"):
        m = re.match(r"^---\s*\n(.*?)\n---\s*\n?(.*)$", text, re.S)
        if not m:
            raise ProfileImportError("Markdown profile must start with a '---' YAML front matter.")
        data = yaml.safe_load(m.group(1)) or {}
        for title, body in re.findall(
            r"^##\s+Writing sample:?\s*(.*?)\n(.*?)(?=^##\s|\Z)", m.group(2), re.S | re.M
        ):
            if body.strip():
                samples.append((title.strip() or "writing sample", body.strip()))
    else:
        data = yaml.safe_load(text) or {}
    if not isinstance(data, dict):
        raise ProfileImportError("Profile file must contain a mapping at the top level.")
    return ParsedProfile(data, path.parent, samples)


def _date_ok(v: Any) -> bool:
    return v is None or str(v).lower() in ("present", "current") or bool(_DATE.match(str(v)))


def _norm_date(v: Any) -> str | None:
    if v is None or str(v).lower() in ("present", "current"):
        return None
    return str(v)


def validate(parsed: ParsedProfile, *, source: Path | None = None) -> Validation:
    v = Validation()
    d = parsed.data
    prof = d.get("profile")
    if not isinstance(prof, dict) or not prof.get("full_name"):
        v.errors.append("profile.full_name is required")
        prof = prof if isinstance(prof, dict) else {}
    if not prof.get("email"):
        v.warnings.append("profile.email is empty: outreach drafts will have no reply address")
    grad = prof.get("graduation_date")
    if grad is None:
        v.warnings.append(
            "profile.graduation_date is unknown: graduation-window rules will ask you"
        )
    elif not _date_ok(grad):
        v.errors.append(f"profile.graduation_date {grad!r} must be YYYY or YYYY-MM")
    auth = d.get("work_authorization") or []
    if not isinstance(auth, list):
        v.errors.append("work_authorization must be a list of {country, status}")
        auth = []
    seen_c: set[str] = set()
    for i, a in enumerate(auth):
        c = str((a or {}).get("country", "")).upper()
        s = str((a or {}).get("status", ""))
        if len(c) != 2 or not c.isalpha():
            v.errors.append(f"work_authorization[{i}].country must be a 2-letter code")
        if s not in _AUTH and s != "unknown":
            v.errors.append(
                f"work_authorization[{i}].status must be one of: {', '.join(sorted(_AUTH))}"
            )
        if c in seen_c:
            v.errors.append(f"work_authorization lists {c} twice")
        seen_c.add(c)
    if not auth:
        v.warnings.append(
            "no work_authorization stated: every job will need your confirmation (A3)"
        )
    n_facts = 0
    bullets_seen: set[str] = set()
    edu = d.get("education") or []
    for i, e in enumerate(edu if isinstance(edu, list) else []):
        if not (e or {}).get("institution") or not e.get("degree"):
            v.errors.append(f"education[{i}] needs institution and degree")
        for k in ("start", "end"):
            if not _date_ok((e or {}).get(k)):
                v.errors.append(f"education[{i}].{k} must be YYYY, YYYY-MM or 'present'")
        n_facts += 1
    for section in _SECTIONS:
        items = d.get(section) or []
        if not isinstance(items, list):
            v.errors.append(f"{section} must be a list")
            continue
        for i, it in enumerate(items):
            it = it or {}
            name = it.get("title") or it.get("name")
            if not name:
                v.errors.append(f"{section}[{i}] needs a title (or name)")
            for k in ("start", "end", "date"):
                if not _date_ok(it.get(k)):
                    v.errors.append(f"{section}[{i}].{k} must be YYYY, YYYY-MM or 'present'")
            bullets = it.get("bullets") or ([it["description"]] if it.get("description") else [])
            if not bullets:
                v.errors.append(f"{section}[{i}] needs bullets (or a description)")
            for b in bullets:
                b = str(b).strip()
                if len(b) > 260:
                    v.warnings.append(f"{section}[{i}]: a bullet is over 260 characters")
                if b.lower() in bullets_seen:
                    v.warnings.append(f"{section}[{i}]: duplicate bullet {b[:40]!r}")
                bullets_seen.add(b.lower())
                n_facts += 1
    if n_facts == 0:
        v.errors.append("no facts: add education, experience or projects")
    appl = d.get("application") or {}
    if not isinstance(appl, dict):
        v.errors.append("application must be a mapping")
        appl = {}
    for i, qa in enumerate(appl.get("answers") or []):
        if not isinstance(qa, dict) or not qa.get("question") or qa.get("answer") is None:
            v.errors.append(f"application.answers[{i}] needs question and answer")
    rp = appl.get("resume_pdf")
    if rp and not (parsed.base_dir / str(rp)).expanduser().is_file():
        v.errors.append(f"application.resume_pdf not found: {rp}")
    if not appl.get("motivation"):
        v.warnings.append(
            "application.motivation is empty: cover letters keep a [[PERSONALIZE]] marker "
            "and cannot be submitted automatically"
        )
    samples = d.get("writing_samples") or []
    for p in samples if isinstance(samples, list) else []:
        f = (parsed.base_dir / str(p)).expanduser()
        if not f.is_file():
            v.errors.append(f"writing sample not found: {p}")
    if not samples and not parsed.samples:
        v.warnings.append("no writing samples: style scoring will be unavailable")
    if source is not None and find_git_root(source) is not None:
        v.warnings.append(
            "this file is inside a git working tree; keep personal files outside any repository"
        )
    return v


def _facts(d: dict[str, Any]) -> list[ProfileFact]:
    out: list[ProfileFact] = []
    for e in d.get("education") or []:
        group = f"group:edu-{slug(str(e['institution']))}"
        base = dict(
            category=FactCategory.EDUCATION,
            title=str(e["degree"]),
            organization=str(e["institution"]),
            start_date=_norm_date(e.get("start")),
            end_date=_norm_date(e.get("end")),
            tags=[group, "education"],
            verified=True,
        )
        out.append(ProfileFact(description=f"{e['degree']}, {e['institution']}", **base))
        for detail in e.get("details") or []:
            out.append(ProfileFact(description=str(detail).strip(), **base))
    for section, cat in _SECTIONS.items():
        for it in d.get(section) or []:
            name = str(it.get("title") or it.get("name"))
            org = it.get("organization")
            techs = [str(t) for t in it.get("technologies") or []]
            group = f"group:{section}-{slug(name)}-{slug(str(org or ''), 20)}"
            bullets = it.get("bullets") or [it.get("description")]
            for b in bullets:
                text = str(b).strip()
                out.append(
                    ProfileFact(
                        category=cat,
                        title=name,
                        organization=str(org) if org else None,
                        start_date=_norm_date(it.get("start") or it.get("date")),
                        end_date=_norm_date(it.get("end")),
                        description=text,
                        technologies=techs,
                        tags=[group, section, *[str(t) for t in it.get("tags") or []]],
                        metrics={"link": it["link"]} if it.get("link") else {},
                        verified=True,
                    )
                )
    return out


def _skill_names(d: dict[str, Any]) -> list[tuple[str, str | None]]:
    raw = d.get("skills") or []
    out: list[tuple[str, str | None]] = []
    if isinstance(raw, dict):
        for cat, names in raw.items():
            out += [(str(n), str(cat)) for n in names or []]
    else:
        out += [(str(n), None) for n in raw]
    seen: set[str] = set()
    uniq = []
    for n, c in out:
        if n.lower() not in seen:
            seen.add(n.lower())
            uniq.append((n, c))
    return uniq


def import_profile(ctx: AppContext, path: Path) -> ImportSummary:
    """Validate and import ``path``. Replaces active facts, skills and the style profile
    atomically enough for a single user: old facts are deactivated, never deleted, so
    documents that cite them still resolve."""
    path = path.expanduser().resolve()
    parsed = parse_file(path)
    val = validate(parsed, source=path)
    if not val.ok:
        raise ProfileImportError("Profile is invalid:\n- " + "\n- ".join(val.errors))
    if ctx.db.dataset_kind == "personal" and find_git_root(path) is not None:
        raise ProfileImportError(
            "Refusing to import a personal profile from inside a git working tree; "
            "move the file outside any repository (amendment A2)."
        )
    d = parsed.data
    prof = d["profile"]
    existing = ctx.personal.get_profile()
    profile = ctx.personal.save_profile(
        CandidateProfile(
            id=existing.id if existing else None,
            full_name=prof.get("full_name"),
            email=prof.get("email"),
            phone=str(prof["phone"]) if prof.get("phone") else None,
            location=prof.get("location"),
            links=[str(x) for x in prof.get("links") or []],
            education_level=prof.get("education_level"),
            graduation_date=_norm_date(prof.get("graduation_date")),
            preferences={
                **dict(prof.get("preferences") or {}),
                "application": _application(d, parsed.base_dir),
            },
        )
    )
    assert profile.id is not None
    stated = {str(a["country"]).upper(): a for a in d.get("work_authorization") or [] if a}
    for prev in ctx.personal.list_work_authorizations(profile.id):
        if prev.country not in stated:
            ctx.personal.set_work_authorization(
                WorkAuthorization(profile_id=profile.id, country=prev.country)
            )
    for country, a in stated.items():
        status = WorkAuthStatus(str(a["status"]))
        ctx.personal.set_work_authorization(
            WorkAuthorization(
                profile_id=profile.id,
                country=country,
                status=status,
                details=a.get("details"),
                confirmed_by_user=status is not WorkAuthStatus.UNKNOWN,
            )
        )
    now = utc_now_iso()
    with ctx.db.transaction() as c:
        c.execute("UPDATE profile_facts SET active=0, updated_at=? WHERE active=1", (now,))
        c.execute("DELETE FROM skills")
    facts = [ctx.personal.add_fact(f) for f in _facts(d)]
    corpus = {f.id: (f.description + " " + " ".join(f.technologies)) for f in facts}
    skills = _skill_names(d)
    derived = {s for f in facts for s in f.technologies} | {
        s for f in facts for s in find_skills(f.description)
    }
    for name in sorted(derived, key=str.lower):
        if name.lower() not in {n.lower() for n, _ in skills}:
            skills.append((name, "from facts"))
    with ctx.db.transaction() as c:
        for name, cat in skills:
            ev = [
                fid
                for fid, txt in corpus.items()
                if fid is not None and re.search(rf"(?i)(?<![a-z]){re.escape(name)}(?![a-z])", txt)
            ]
            c.execute(
                "INSERT INTO skills (name, category, evidence_fact_ids) VALUES (?,?,?)",
                (name, cat, to_json(ev)),
            )
    texts: list[tuple[str, str]] = list(parsed.samples)
    for p in d.get("writing_samples") or []:
        f = (parsed.base_dir / str(p)).expanduser()
        texts.append((f.name, f.read_text(encoding="utf-8")))
    doc_ids = []
    for title, body in texts:
        doc = ctx.personal.add_document(
            Document(kind=DocumentKind.WRITING_SAMPLE, title=title, format="txt"),
            body.encode("utf-8"),
        )
        doc_ids.append(doc.id)
    if texts:
        with ctx.db.transaction() as c:
            c.execute(
                "INSERT INTO style_profiles (features, sample_document_ids, computed_at)"
                " VALUES (?,?,?)",
                (to_json(build_profile([t for _, t in texts])), to_json(doc_ids), now),
            )
    from careeros.apply import answers as answer_bank

    for qa in (d.get("application") or {}).get("answers") or []:
        answer_bank.set_answer(ctx, str(qa["question"]), str(qa["answer"]), source="profile")
    auths = {a.country: a.status.value for a in ctx.personal.list_work_authorizations(profile.id)}
    return ImportSummary(profile.version, len(facts), len(skills), len(texts), auths, val.warnings)


_APPLICATION_KEYS = (
    "motivation",
    "preferred_name",
    "pronouns",
    "country",
    "current_company",
    "how_did_you_hear",
    "earliest_start",
    "willing_to_relocate",
    "salary_expectation",
    "gpa",
    "field_of_study",
    "eeo",
    "resume_pdf",
)


def _application(d: dict[str, Any], base_dir: Path) -> dict[str, Any]:
    """Answers for application forms, as the user wrote them (never inferred)."""
    a = dict(d.get("application") or {})
    out = {k: a[k] for k in _APPLICATION_KEYS if a.get(k) is not None}
    if out.get("resume_pdf"):
        out["resume_pdf"] = str((base_dir / str(out["resume_pdf"])).expanduser().resolve())
    return out


def latest_style(ctx: AppContext) -> dict[str, Any] | None:
    from careeros.core.db import from_json

    row = ctx.db.query_one("SELECT features FROM style_profiles ORDER BY id DESC LIMIT 1")
    return None if row is None else dict(from_json(row["features"], {}))


TEMPLATE = """\
# CareerOS profile. Keep this file OUTSIDE any git repository (it is personal data).
# Every bullet becomes one citable fact: drafts can only say what these bullets say.
profile:
  full_name: "Your Name"
  email: "you@example.com"
  phone: null
  location: "City, Province/State"
  links: ["https://github.com/you"]
  education_level: bachelor_in_progress   # e.g. bachelor_in_progress, master_in_progress
  graduation_date: "2028-04"              # YYYY-MM; null if you prefer to be asked
  preferences:
    role_families: [ai_ml, swe, embedded]
    terms: ["Summer 2027"]
    remote_ok: true
    enrolled_student: true                # used for "must be returning to school" rules

# Only what you state here is used. Any country not listed stays "unknown" and every job
# there will ask you to confirm. Allowed: citizen, permanent_resident, authorized,
# requires_sponsorship, not_authorized.
work_authorization: []
#  - {country: CA, status: citizen}

education:
  - institution: "Your University"
    degree: "B.Eng. Computer Engineering"
    start: "2024-09"
    end: "2028-04"
    details: ["Relevant coursework: machine learning, operating systems"]

experience:
  - title: "Software Developer Intern"
    organization: "Company"
    start: "2025-05"
    end: "2025-08"
    technologies: [Python, Docker]
    bullets:
      - "Built ... that ... (state only what you can back up)"

projects:
  - name: "Project name"
    start: "2025-01"
    end: "2025-04"
    technologies: [PyTorch]
    link: null
    bullets:
      - "Trained ... achieving ... on ..."

awards: []
activities: []
skills:
  languages: [Python, C++]
  tools: [Git, Linux]

# Plain-text files of your own writing (relative to this file), for style matching.
writing_samples: []

# Answers for application forms and emails. Only what you write here is used; anything a
# form asks that is not covered becomes a question for you (`careeros answers pending`).
application:
  # Your own words on what you look for; fills the "why" part of cover letters and
  # emails. Leave empty to write it per application instead.
  motivation: null
  country: null                 # e.g. Canada (for "Country" fields)
  how_did_you_hear: "Company careers page"
  earliest_start: null          # e.g. "May 2027"
  willing_to_relocate: null     # true / false
  salary_expectation: null      # forms asking this stop for you unless set
  pronouns: null
  preferred_name: null
  gpa: null
  field_of_study: null          # e.g. Computer Engineering
  # Demographic (EEO) questions are voluntary; CareerOS answers "decline to self-identify"
  # unless you set them here, e.g. {gender: "Woman"}.
  eeo: {}
  resume_pdf: null              # your own resume PDF; default is the tailored one
  answers: []
  #  - {question: "Are you fluent in French?", answer: "No"}
"""
