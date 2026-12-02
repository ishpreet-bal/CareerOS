"""Deterministic normalization of raw postings: text, location, remote policy, term,
internship detection and role family. No model, no network."""

from __future__ import annotations

import html
import re
from dataclasses import dataclass, field

from careeros.domain.models import RemoteType, RoleFamily

_TAG_RE = re.compile(r"<[^>]+>")
_BLOCK_RE = re.compile(r"</?(p|div|br|li|ul|ol|h[1-6]|tr)[^>]*>", re.IGNORECASE)


def html_to_text(raw: str | None) -> str:
    """HTML (possibly entity-escaped twice, as Greenhouse returns it) to plain text."""
    if not raw:
        return ""
    text = html.unescape(html.unescape(raw))
    text = _BLOCK_RE.sub("\n", text)
    text = _TAG_RE.sub("", text)
    lines = [" ".join(line.split()) for line in text.splitlines()]
    return "\n".join(line for line in lines if line)


CA_PROVINCES = {
    "ontario": "ON",
    "quebec": "QC",
    "québec": "QC",
    "british columbia": "BC",
    "alberta": "AB",
    "manitoba": "MB",
    "saskatchewan": "SK",
    "nova scotia": "NS",
    "new brunswick": "NB",
    "newfoundland": "NL",
    "prince edward island": "PE",
}
CA_CITIES = {
    "toronto",
    "montreal",
    "montréal",
    "vancouver",
    "ottawa",
    "waterloo",
    "calgary",
    "edmonton",
    "kitchener",
    "mississauga",
    "markham",
    "winnipeg",
    "halifax",
    "victoria",
    "burnaby",
    "quebec city",
}
US_STATES = {
    "AL", "AK", "AZ", "AR", "CA", "CO", "CT", "DE", "FL", "GA", "HI", "ID", "IL", "IN", "IA",
    "KS", "KY", "LA", "ME", "MD", "MA", "MI", "MN", "MS", "MO", "MT", "NE", "NV", "NH", "NJ",
    "NM", "NY", "NC", "ND", "OH", "OK", "OR", "PA", "RI", "SC", "SD", "TN", "TX", "UT", "VT",
    "VA", "WA", "WV", "WI", "WY", "DC",
}  # fmt: skip
US_CITIES = {
    "new york",
    "san francisco",
    "seattle",
    "boston",
    "austin",
    "chicago",
    "los angeles",
    "mountain view",
    "palo alto",
    "menlo park",
    "sunnyvale",
    "san jose",
    "redmond",
    "pittsburgh",
    "atlanta",
    "denver",
    "san diego",
    "washington",
}
CA_PROVINCE_CODES = set(CA_PROVINCES.values())


def countries_from_location(location: str | None) -> list[str]:
    """ISO codes mentioned by a location string ("Toronto, ON" -> CA; "NYC, NY" -> US).
    A two-letter code alone is ambiguous with US states, so ``CA`` means California
    unless the text says Canada. Unknown -> []."""
    if not location:
        return []
    low = location.lower()
    found: set[str] = set()
    if "canada" in low or any(p in low for p in CA_PROVINCES) or any(c in low for c in CA_CITIES):
        found.add("CA")
    if re.search(r"\b(united states|usa|u\.s\.a?\.?|us)\b", low) or any(
        c in low for c in US_CITIES
    ):
        found.add("US")
    for code in re.findall(r"\b([A-Z]{2})\b", location):
        if code in CA_PROVINCE_CODES and code not in US_STATES:
            found.add("CA")
        elif code in US_STATES and not (code == "CA" and "CA" in found):
            found.add("US")
    for name, code in (
        ("united kingdom", "GB"),
        ("london", "GB"),
        ("germany", "DE"),
        ("berlin", "DE"),
        ("ireland", "IE"),
        ("dublin", "IE"),
        ("india", "IN"),
        ("bangalore", "IN"),
        ("bengaluru", "IN"),
        ("france", "FR"),
        ("paris", "FR"),
        ("netherlands", "NL"),
        ("amsterdam", "NL"),
        ("singapore", "SG"),
        ("japan", "JP"),
        ("tokyo", "JP"),
        ("australia", "AU"),
        ("sydney", "AU"),
        ("israel", "IL"),
        ("tel aviv", "IL"),
        ("switzerland", "CH"),
        ("zurich", "CH"),
        ("zürich", "CH"),
        ("poland", "PL"),
        ("spain", "ES"),
        ("mexico", "MX"),
        ("brazil", "BR"),
    ):
        if name in low:
            found.add(code)
    return sorted(found)


def remote_type(*texts: str | None) -> RemoteType:
    low = " ".join(t for t in texts if t).lower()
    if "hybrid" in low:
        return RemoteType.HYBRID
    if re.search(r"\bremote\b", low) and not re.search(r"\b(not|no) remote\b", low):
        return RemoteType.REMOTE
    if re.search(r"\b(on-?site|in[- ]office|in[- ]person)\b", low):
        return RemoteType.ONSITE
    return RemoteType.UNKNOWN


_TERM_RE = re.compile(
    r"\b(summer|fall|autumn|winter|spring)\s*(?:term\s*)?[-/ ]?\s*'?(20\d\d|\d\d)\b", re.IGNORECASE
)


def term_from(*texts: str | None) -> str | None:
    """'Summer 2027' style term, if any text names one."""
    for t in texts:
        if not t:
            continue
        m = _TERM_RE.search(t)
        if m:
            season = m.group(1).capitalize().replace("Autumn", "Fall")
            year = m.group(2)
            return f"{season} {'20' + year if len(year) == 2 else year}"
    return None


def terms_in(*texts: str | None) -> list[str]:
    """Every 'Season YYYY' term the texts mention, normalized, in order, no repeats."""
    out: list[str] = []
    for t in texts:
        for m in _TERM_RE.finditer(t or ""):
            season = m.group(1).capitalize().replace("Autumn", "Fall")
            year = m.group(2)
            term = f"{season} {'20' + year if len(year) == 2 else year}"
            if term not in out:
                out.append(term)
    return out


_INTERN_RE = re.compile(r"\b(intern|internship|co-?op|coop|student|placement|apprentice)\b", re.I)


def is_internship(title: str, employment_type: str | None = None) -> bool:
    if employment_type and re.search(r"intern", employment_type, re.I):
        return True
    return bool(_INTERN_RE.search(title))


ROLE_RULES: list[tuple[RoleFamily, re.Pattern[str]]] = [
    (
        RoleFamily.AI_ML,
        re.compile(
            r"\b(machine learning|ml|ai|artificial intelligence|deep learning|llm|nlp|"
            r"computer vision|research scientist|applied scientist)\b",
            re.I,
        ),
    ),
    (
        RoleFamily.EMBEDDED,
        re.compile(r"\b(embedded|firmware|hardware|fpga|robotics|electrical|rtos)\b", re.I),
    ),
    (
        RoleFamily.DATA,
        re.compile(r"\b(data scien\w*|data engineer\w*|analytics|data analyst)\b", re.I),
    ),
    (
        RoleFamily.SWE,
        re.compile(
            r"\b(software|backend|back-end|frontend|front-end|full[- ]?stack|developer|"
            r"engineer|sre|devops|platform|mobile|ios|android)\b",
            re.I,
        ),
    ),
]


def role_family(title: str, description: str = "") -> RoleFamily:
    """Title decides first; the description breaks a tie only when the title says nothing."""
    for family, pattern in ROLE_RULES:
        if pattern.search(title):
            return family
    head = description[:1500]
    for family, pattern in ROLE_RULES[:3]:
        if len(pattern.findall(head)) >= 2:
            return family
    return RoleFamily.OTHER


@dataclass
class RawPosting:
    """A posting as a source reports it, before it is stored."""

    source: str
    external_id: str
    title: str
    company: str
    url: str | None = None
    location: str | None = None
    description: str = ""
    employment_type: str | None = None
    posted_at: str | None = None
    workplace: str | None = None
    extra_countries: list[str] = field(default_factory=list)
