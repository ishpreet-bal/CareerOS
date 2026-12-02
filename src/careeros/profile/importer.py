"""Profile import (M5): YAML or Markdown into citable ``profile_facts``.

Your real profile file lives **outside the repository** (for example
``~/careeros-private/profile.yaml``); ``config/profile.example.yaml`` is a synthetic
template. Importing is repeatable: facts are matched by their ``key`` (explicit, or
derived from category/title/organization), updated in place so their ids - and every
citation of them - stay valid, and facts that disappeared from the file are retired
(``active = 0``), never deleted.

Work authorization (amendment A3) is imported only when the entry says
``confirmed_by_user: true``; otherwise every country stays ``unknown``.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from careeros.context import AppContext
from careeros.core.clock import utc_now_iso
from careeros.core.errors import CareerOSError
from careeros.domain.models import (
    CandidateProfile,
    Document,
    DocumentKind,
    FactCategory,
    ProfileFact,
    Skill,
    StyleProfile,
    WorkAuthorization,
    WorkAuthStatus,
)
from careeros.profile.style import profile_from
from careeros.storage.location import find_git_root


class ProfileImportError(CareerOSError):
    pass


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ProfileIn(_Strict):
    full_name: str | None = None
    email: str | None = None
    phone: str | None = None
    location: str | None = None
    links: list[str] = Field(default_factory=list)
    education_level: str | None = None
    graduation_date: str | None = None
    preferences: dict[str, Any] = Field(default_factory=dict)


class FactIn(_Strict):
    key: str | None = Field(default=None, pattern=r"^[a-z0-9][a-z0-9_\-]{0,63}$")
    category: FactCategory
    title: str = Field(min_length=1)
    organization: str | None = None
    start_date: str | None = None
    end_date: str | None = None
    description: str = Field(min_length=1)
    metrics: dict[str, Any] = Field(default_factory=dict)
    tags: list[str] = Field(default_factory=list)
    technologies: list[str] = Field(default_factory=list)
    verified: bool = False
    #: Tight resume line for the same fact (no claim the description does not make).
    resume_bullet: str | None = None
    #: Resume heading shared by several facts (e.g. one project, several bullets).
    entry: str | None = None


class SkillIn(_Strict):
    name: str = Field(min_length=1)
    category: str | None = None
    proficiency: str | None = None
    #: Fact keys that demonstrate the skill.
    evidence: list[str] = Field(default_factory=list)


class AuthIn(_Strict):
    country: str
    status: WorkAuthStatus = WorkAuthStatus.UNKNOWN
    details: str | None = None
    confirmed_by_user: bool = False


class SampleIn(_Strict):
    path: str
    title: str | None = None


class ProfileFile(_Strict):
    profile: ProfileIn = Field(default_factory=ProfileIn)
    work_authorization: list[AuthIn] = Field(default_factory=list)
    facts: list[FactIn] = Field(default_factory=list)
    skills: list[SkillIn] = Field(default_factory=list)
    writing_samples: list[SampleIn] = Field(default_factory=list)


@dataclass
class ImportSummary:
    profile_id: int
    profile_version: int
    facts_added: int = 0
    facts_updated: int = 0
    facts_unchanged: int = 0
    facts_retired: int = 0
    skills: int = 0
    skills_removed: int = 0
    samples: int = 0
    auth_confirmed: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)

    def lines(self) -> list[str]:
        out = [
            f"Profile {self.profile_id} (version {self.profile_version})",
            f"Facts: {self.facts_added} added, {self.facts_updated} updated, "
            f"{self.facts_unchanged} unchanged, {self.facts_retired} retired",
            f"Skills: {self.skills} ({self.skills_removed} removed)",
            f"Writing samples: {self.samples}",
        ]
        if self.auth_confirmed:
            out.append("Work authorization confirmed for: " + ", ".join(self.auth_confirmed))
        out += [f"WARNING: {w}" for w in self.warnings]
        return out


def slug(*parts: str | None) -> str:
    text = "-".join(p for p in parts if p)
    s = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return s[:64] or "fact"


def fact_key(f: FactIn) -> str:
    return f.key or slug(f.category.value, f.title, f.organization)


# ================================================================== parsing
def parse_markdown(text: str) -> dict[str, Any]:
    """A simple, documented Markdown layout (example: ``examples/profile/profile.example.md``)::

    # Full Name
    email: you@example.com
    graduation_date: 2028-04
    ## Experience                       <- category heading (or "Skills")
    ### Title | Organization | 2025-05 - 2025-08
    key: my-key                         <- optional lines "name: value"
    technologies: Python, PyTorch
    - What you did (bullets form the description)
    ## Skills
    - Python (language, intermediate) [evidence: my-key]
    """
    data: dict[str, Any] = {"profile": {}, "facts": [], "skills": []}
    category: str | None = None
    fact: dict[str, Any] | None = None
    bullets: list[str] = []

    def flush() -> None:
        nonlocal fact, bullets
        if fact is not None:
            if bullets:
                fact["description"] = " ".join(bullets)
            data["facts"].append(fact)
        fact, bullets = None, []

    profile_keys = set(ProfileIn.model_fields) - {"preferences"}
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        if line.startswith("### "):
            flush()
            parts = [p.strip() for p in line[4:].split("|")]
            fact = {"category": category or "other", "title": parts[0]}
            if len(parts) > 1 and parts[1]:
                fact["organization"] = parts[1]
            if len(parts) > 2 and parts[2]:
                dates = re.split(r"\s+[-\u2013]\s+|\s+to\s+", parts[2])
                fact["start_date"] = dates[0].strip()
                if len(dates) > 1 and dates[1].strip().lower() not in ("present", "now", ""):
                    fact["end_date"] = dates[1].strip()
        elif line.startswith("## "):
            flush()
            category = line[3:].strip().lower().rstrip("s") if line[3:].strip() else None
            if category in ("skill",):
                category = "skills"
            elif category == "publication" or category in {c.value for c in FactCategory}:
                pass
            else:
                category = {"educatio": "education", "honor": "award", "award": "award"}.get(
                    category or "", category
                )
        elif line.startswith("# "):
            data["profile"]["full_name"] = line[2:].strip()
        elif line.startswith(("- ", "* ")):
            item = line[2:].strip()
            if category == "skills":
                m = re.match(r"^(.*?)\s*(?:\((.*?)\))?\s*(?:\[evidence:\s*(.*?)\])?$", item)
                assert m is not None
                skill: dict[str, Any] = {"name": m.group(1).strip()}
                if m.group(2):
                    bits = [b.strip() for b in m.group(2).split(",")]
                    skill["category"] = bits[0] or None
                    if len(bits) > 1:
                        skill["proficiency"] = bits[1] or None
                if m.group(3):
                    skill["evidence"] = [e.strip() for e in m.group(3).split(",") if e.strip()]
                data["skills"].append(skill)
            elif fact is not None:
                bullets.append(item.rstrip(".") + ".")
        elif ":" in line:
            name, _, value = line.partition(":")
            name, value = name.strip().lower().replace(" ", "_"), value.strip()
            if fact is not None:
                if name in ("technologies", "tags"):
                    fact[name] = [v.strip() for v in value.split(",") if v.strip()]
                elif name == "verified":
                    fact[name] = value.lower() in ("yes", "true", "1")
                elif name in ("key", "description"):
                    fact[name] = value
            elif category is None and name in profile_keys:
                if name == "links":
                    data["profile"][name] = [v.strip() for v in value.split(",") if v.strip()]
                else:
                    data["profile"][name] = value
    flush()
    for f in data["facts"]:
        f.setdefault("description", f["title"])
        if f["category"] not in {c.value for c in FactCategory}:
            f["category"] = "other"
    return data


def load_profile_file(path: Path) -> tuple[ProfileFile, bytes]:
    try:
        raw = path.read_bytes()
    except OSError as exc:
        raise ProfileImportError(f"Cannot read {path}: {exc}") from exc
    text = raw.decode("utf-8")
    try:
        data = (
            parse_markdown(text)
            if path.suffix.lower() in (".md", ".markdown")
            else (yaml.safe_load(text) or {})
        )
        return ProfileFile.model_validate(data), raw
    except (yaml.YAMLError, ValidationError) as exc:
        raise ProfileImportError(f"Invalid profile file {path.name}: {exc}") from exc


# ================================================================== import
def _same(a: ProfileFact, b: ProfileFact) -> bool:
    skip = {"id", "source_document_id"}
    return a.model_dump(exclude=skip) == b.model_dump(exclude=skip)


def import_profile(ctx: AppContext, path: Path) -> ImportSummary:
    """Import (or re-import) a profile file into the current database."""
    path = path.expanduser().resolve()
    if ctx.db.dataset_kind == "personal" and find_git_root(path.parent) is not None:
        raise ProfileImportError(
            f"Refusing to import {path}: personal profile files must live outside any git "
            "repository (amendment A2). Move it, e.g. to ~/careeros-private/."
        )
    spec, raw = load_profile_file(path)
    keys = [fact_key(f) for f in spec.facts]
    dupes = sorted({k for k in keys if keys.count(k) > 1})
    if dupes:
        raise ProfileImportError(f"Duplicate fact keys: {', '.join(dupes)} (set explicit keys)")
    for s in spec.skills:
        missing = [e for e in s.evidence if e not in keys]
        if missing:
            raise ProfileImportError(f"Skill {s.name!r} cites unknown fact keys: {missing}")

    store = ctx.personal
    existing = store.get_profile()
    new_profile = CandidateProfile(**spec.profile.model_dump())
    if existing is None:
        profile = store.save_profile(new_profile)
    elif existing.model_dump(exclude={"id", "version"}) != new_profile.model_dump(
        exclude={"id", "version"}
    ):
        profile = store.save_profile(new_profile.model_copy(update={"id": existing.id}))
    else:
        profile = existing
    assert profile.id is not None
    summary = ImportSummary(profile_id=profile.id, profile_version=profile.version)

    # facts ------------------------------------------------------------------------
    ids: dict[str, int] = {}
    for f, key in zip(spec.facts, keys, strict=True):
        incoming = ProfileFact(**f.model_dump(exclude={"key"}), fact_key=key, active=True)
        current = store.get_fact_by_key(key)
        if current is None:
            saved = store.add_fact(incoming)
            summary.facts_added += 1
        elif _same(current, incoming):
            saved = current
            summary.facts_unchanged += 1
        else:
            saved = store.update_fact(incoming.model_copy(update={"id": current.id}))
            summary.facts_updated += 1
        assert saved.id is not None
        ids[key] = saved.id
    for old in store.list_facts(active_only=True):
        if old.fact_key is not None and old.fact_key not in ids:
            store.update_fact(old.model_copy(update={"active": False}))
            summary.facts_retired += 1

    # skills -----------------------------------------------------------------------
    for s in spec.skills:
        store.upsert_skill(
            Skill(
                name=s.name,
                category=s.category,
                proficiency=s.proficiency,
                evidence_fact_ids=[ids[k] for k in s.evidence],
            )
        )
    summary.skills = len(spec.skills)
    if spec.skills:
        summary.skills_removed = store.delete_skills_except({s.name for s in spec.skills})
    unevidenced = [s.name for s in spec.skills if not s.evidence]
    if unevidenced:
        summary.warnings.append(
            "skills without evidence (they will not be claimed in documents): "
            + ", ".join(unevidenced)
        )

    # work authorization (A3) -------------------------------------------------------------
    for a in spec.work_authorization:
        if a.status is not WorkAuthStatus.UNKNOWN and not a.confirmed_by_user:
            summary.warnings.append(
                f"work authorization for {a.country.upper()} ignored: set "
                "confirmed_by_user: true to confirm it is accurate"
            )
            continue
        store.set_work_authorization(
            WorkAuthorization(
                profile_id=profile.id,
                country=a.country,
                status=a.status,
                details=a.details,
                confirmed_by_user=a.confirmed_by_user,
                confirmed_at=utc_now_iso() if a.confirmed_by_user else None,
            )
        )
        if a.confirmed_by_user and a.status is not WorkAuthStatus.UNKNOWN:
            summary.auth_confirmed.append(a.country.upper())
    for country in ctx.config.eligibility.target_countries:
        if store.get_work_authorization(profile.id, country).needs_user_confirmation:
            summary.warnings.append(
                f"work authorization for {country} is unknown: jobs there will show "
                "needs_user_confirmation"
            )

    # writing samples + style profile --------------------------------------------------------
    texts: list[str] = []
    doc_ids: list[int] = []
    for sample in spec.writing_samples:
        sp = (path.parent / sample.path).expanduser().resolve()
        try:
            content = sp.read_bytes()
        except OSError as exc:
            raise ProfileImportError(f"Cannot read writing sample {sample.path}: {exc}") from exc
        known = {
            d.content_hash: d
            for d in store.list_documents(DocumentKind.WRITING_SAMPLE)
            if d.content_hash
        }
        digest = hashlib.sha256(content).hexdigest()
        doc = known.get(digest) or store.add_document(
            Document(
                kind=DocumentKind.WRITING_SAMPLE,
                title=sample.title or sp.name,
                format=sp.suffix.lstrip(".").lower() or "txt",
            ),
            content=content,
        )
        assert doc.id is not None
        doc_ids.append(doc.id)
        texts.append(content.decode("utf-8", errors="replace"))
    summary.samples = len(doc_ids)
    if texts:
        store.save_style_profile(
            StyleProfile(features=profile_from(texts), sample_document_ids=doc_ids)
        )
    elif not spec.writing_samples:
        summary.warnings.append("no writing samples: style matching is disabled")

    with ctx.db.transaction() as c:
        c.execute(
            "INSERT INTO profile_imports (source_name, source_hash, facts_added, facts_updated,"
            " facts_retired, imported_at) VALUES (?,?,?,?,?,?)",
            (
                path.name,
                hashlib.sha256(raw).hexdigest(),
                summary.facts_added,
                summary.facts_updated,
                summary.facts_retired,
                utc_now_iso(),
            ),
        )
    return summary


# ================================================================== validation
def validate_profile(ctx: AppContext) -> list[str]:
    """Problems that would weaken matching, eligibility or documents. Empty = fine."""
    out: list[str] = []
    store = ctx.personal
    profile = store.get_profile()
    if profile is None:
        return ["no profile: run `careeros profile import <file>`"]
    if not profile.graduation_date:
        out.append("graduation_date is unknown: graduation-window rules need confirmation")
    if not profile.education_level:
        out.append("education_level is unknown: degree rules need confirmation")
    prefs = profile.preferences
    if not prefs.get("role_families"):
        out.append("preferences.role_families is empty: matching cannot rank by role family")
    if not prefs.get("terms"):
        out.append("preferences.terms is empty: term rules need confirmation")
    facts = store.list_facts()
    if not facts:
        out.append("no active facts: documents cannot cite anything")
    for f in facts:
        if f.category in (FactCategory.EXPERIENCE, FactCategory.PROJECT) and not f.technologies:
            out.append(f"fact {f.id} ({f.title}): no technologies listed")
        if len(f.description.split()) < 6:
            out.append(f"fact {f.id} ({f.title}): description is very short")
    assert profile.id is not None
    for country in ctx.config.eligibility.target_countries:
        if store.get_work_authorization(profile.id, country).needs_user_confirmation:
            out.append(f"work authorization for {country} is unknown (only you can set it)")
    if store.latest_style_profile() is None:
        out.append("no writing samples: style distance cannot be measured")
    return out
