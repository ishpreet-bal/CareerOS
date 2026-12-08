"""Normalize raw postings into ``jobs`` rows: role family, internship, location, term."""

from __future__ import annotations

import re
from dataclasses import dataclass

from careeros.context import AppContext
from careeros.core.config import SearchConfig
from careeros.domain.models import Company, Job, RemoteType, RoleFamily
from careeros.jobs.sources import RawPosting

_INTERN = re.compile(r"(?i)\b(intern(ship)?s?|co-?op|student|placement|apprentice)\b")
_FAMILIES: list[tuple[RoleFamily, re.Pattern[str]]] = [
    (
        RoleFamily.AI_ML,
        re.compile(
            r"(?i)\b(machine learning|ml|ai|artificial intelligence|deep learning|computer vision"
            r"|nlp|llm|research scientist|applied scientist|perception)\b"
        ),
    ),
    (
        RoleFamily.EMBEDDED,
        re.compile(
            r"(?i)\b(embedded|firmware|hardware|fpga|asic|electrical|robotics|controls"
            r"|microcontroller|silicon)\b"
        ),
    ),
    (
        RoleFamily.DATA,
        re.compile(r"(?i)\b(data (scien|engineer|analy)\w*|analytics|business intelligence)\b"),
    ),
    (
        RoleFamily.SWE,
        re.compile(
            r"(?i)\b(software|developer|swe|backend|back-end|frontend|front-end|full[- ]?stack"
            r"|platform|infrastructure|devops|site reliability|mobile|engineer)\b"
        ),
    ),
]
_CA = re.compile(
    r"(?i)\b(canada|ontario|quebec|québec|british columbia|alberta|manitoba|saskatchewan"
    r"|nova scotia|new brunswick|toronto|montreal|montréal|vancouver|ottawa|waterloo|calgary"
    r"|edmonton|kitchener|mississauga|winnipeg|halifax|victoria, bc|burnaby"
    r"|, ?(on|qc|bc|ab|mb|sk|ns|nb))\b"
)
_US = re.compile(
    r"(?i)\b(united states|usa|u\.s\.|new york|nyc|san francisco|seattle|boston|austin"
    r"|los angeles|chicago|mountain view|palo alto|menlo park|sunnyvale|san jose|redmond"
    r"|denver|atlanta|pittsburgh|washington|california|texas|massachusetts|bay area"
    r"|, ?(ca|ny|wa|ma|tx|il|co|ga|pa|nj|va|nc|or|md|mi|az|ut|mn|fl|oh))\b"
)
_TERM = re.compile(
    r"(?i)\b((summer|fall|autumn|winter|spring)\s*(20\d\d)?|(20\d\d)\s*(summer|fall|winter"
    r"|spring)|(4|8|12|16)[- ]month)"
)


@dataclass
class Normalized:
    job: Job
    is_internship: bool
    in_target: bool


def role_family(title: str, description: str) -> RoleFamily:
    for fam, pat in _FAMILIES:
        if pat.search(title):
            return fam
    head = description[:1500]
    scores = {fam: len(pat.findall(head)) for fam, pat in _FAMILIES}
    best = max(scores.items(), key=lambda kv: kv[1])
    return best[0] if best[1] >= 2 else RoleFamily.OTHER


def countries(location: str | None, hint: str | None = None) -> list[str]:
    out = []
    loc = location or ""
    if (hint and hint.upper() == "CA") or _CA.search(loc):
        out.append("CA")
    if (hint and hint.upper() == "US") or _US.search(loc):
        out.append("US")
    return out


def remote_type(location: str | None, description: str, workplace: str | None) -> RemoteType:
    if workplace in ("remote", "hybrid", "onsite"):
        return RemoteType(workplace)
    text = f"{location or ''} {description[:800]}".lower()
    if "hybrid" in text:
        return RemoteType.HYBRID
    if re.search(r"\bremote\b", location or "", re.I):
        return RemoteType.REMOTE
    if re.search(r"(?i)\b(on-?site|in office|in-office)\b", text):
        return RemoteType.ONSITE
    return RemoteType.UNKNOWN


def term(title: str, description: str) -> str | None:
    m = _TERM.search(title) or _TERM.search(description[:2000])
    return re.sub(r"\s+", " ", m.group(0)).strip().title() if m else None


def normalize(raw: RawPosting) -> Normalized:
    desc = raw.description or ""
    fam = role_family(raw.title, desc)
    cs = countries(raw.location, raw.country_hint)
    rt = remote_type(raw.location, desc, raw.workplace)
    job = Job(
        company_id=0,
        external_id=raw.external_id,
        url=raw.url,
        title=raw.title,
        role_family=fam,
        location_raw=raw.location,
        countries=cs,
        remote_type=rt,
        employment_type=raw.employment_type,
        term=term(raw.title, desc),
        posted_at=raw.posted_at,
        closes_at=raw.extra.get("deadline"),
        description_raw=desc,
    )
    intern = bool(_INTERN.search(raw.title)) or bool(
        raw.employment_type and _INTERN.search(raw.employment_type)
    )
    return Normalized(job, intern, True)


def passes_filters(
    n: Normalized, search: SearchConfig, targets: tuple[str, ...], remote_intl: bool
) -> tuple[bool, str]:
    if search.internships_only and not n.is_internship:
        return False, "not an internship/co-op"
    fam = n.job.role_family.value if n.job.role_family else "other"
    if fam not in search.role_families:
        return False, f"role family {fam} not in search"
    if n.job.countries and not set(n.job.countries) & set(targets):
        return False, "location outside target countries"
    if not n.job.countries and n.job.remote_type is not RemoteType.REMOTE and n.job.location_raw:
        return False, "location not recognised as a target country"
    if not n.job.countries and n.job.remote_type is RemoteType.REMOTE and not remote_intl:
        return False, "remote-international excluded"
    return True, "ok"


@dataclass
class IngestSummary:
    seen: int = 0
    created: int = 0
    duplicates: int = 0
    filtered: int = 0
    reasons: dict[str, int] | None = None
    job_ids: list[int] | None = None


def ingest(
    ctx: AppContext,
    postings: list[RawPosting],
    *,
    keep_filtered: bool = False,
    source_id: int | None = None,
) -> IngestSummary:
    """Normalize, filter and store postings (deduplicated)."""
    s = IngestSummary(reasons={}, job_ids=[])
    assert s.reasons is not None and s.job_ids is not None
    elig = ctx.config.eligibility
    for raw in postings:
        s.seen += 1
        n = normalize(raw)
        ok, why = passes_filters(
            n, ctx.config.search, elig.target_countries, elig.include_remote_international
        )
        if not ok and not keep_filtered:
            s.filtered += 1
            s.reasons[why] = s.reasons.get(why, 0) + 1
            continue
        company = ctx.companies.get_or_create(Company(name=raw.company))
        assert company.id is not None
        job, created = ctx.jobs.upsert(
            n.job.model_copy(update={"company_id": company.id, "source_id": source_id})
        )
        assert job.id is not None
        if job.id not in s.job_ids:
            s.job_ids.append(job.id)
        if created:
            s.created += 1
        else:
            s.duplicates += 1
    return s
