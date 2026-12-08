"""Decide what goes in each application-form field (pure logic, no browser).

Every value comes from something the user stated: the profile, the ``application:``
section of the profile file, the answer bank, or the reviewed application package.
Nothing is guessed. A required field with no known answer is *unresolved*, and an
application with any unresolved required field is never submitted.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from careeros.domain.models import WorkAuthStatus

Kind = Literal[
    "text", "email", "tel", "textarea", "file", "select", "radio", "checkbox", "combobox", "date"
]


@dataclass
class FormField:
    key: str  # opaque handle the browser driver uses to find the element(s)
    label: str
    kind: Kind
    required: bool = False
    options: list[str] = field(default_factory=list)
    name: str = ""
    multiple: bool = False  # checkbox group allowing several answers


@dataclass
class Fill:
    value: str | list[str] | Path
    source: str  # where the value came from (for the attempt log)


@dataclass
class Knowledge:
    """Everything the user has stated that an application form may ask."""

    first_name: str = ""
    last_name: str = ""
    full_name: str = ""
    preferred_name: str | None = None
    email: str | None = None
    phone: str | None = None
    location: str | None = None
    country: str | None = None
    links: list[str] = field(default_factory=list)
    current_company: str | None = None
    school: str | None = None
    degree: str | None = None
    field_of_study: str | None = None
    graduation_date: str | None = None  # YYYY or YYYY-MM
    gpa: str | None = None
    auth: dict[str, WorkAuthStatus] = field(default_factory=dict)  # confirmed only
    job_countries: list[str] = field(default_factory=list)
    how_did_you_hear: str | None = None
    earliest_start: str | None = None
    willing_to_relocate: bool | None = None
    salary_expectation: str | None = None
    pronouns: str | None = None
    eeo: dict[str, str] = field(default_factory=dict)
    motivation: str | None = None
    resume_path: Path | None = None
    cover_letter_path: Path | None = None
    cover_letter_text: str | None = None
    company: str = ""


# Country names as forms write them, for "authorized to work in <country>" questions.
COUNTRY_WORDS = {
    "CA": re.compile(r"(?i:\bcanad(a|ian)\b)"),
    # "US"/"UK" only in capitals, so "tell us" is not a country.
    "US": re.compile(r"(?i:\bunited states\b|\bamerica\b)|\bU\.S\.(A\.)?|\bUSA?\b(?! ?\$)"),
    "GB": re.compile(r"(?i:\bunited kingdom\b|\bbritain\b)|\bUK\b"),
}
_DECLINE = re.compile(
    r"(?i)decline|prefer not|do not wish|don.t wish|not to (say|disclose|answer|self)|"
    r"choose not|rather not|not specified|i don.t want"
)
_EEO = {
    "gender": re.compile(r"(?i)\bgender\b|\bsex\b"),
    "race": re.compile(r"(?i)\brace\b|ethnic|hispanic|latin"),
    "veteran": re.compile(r"(?i)veteran|military"),
    "disability": re.compile(r"(?i)disabilit"),
    "sexual_orientation": re.compile(r"(?i)sexual orientation"),
    "transgender": re.compile(r"(?i)transgender|gender identity"),
    "indigenous": re.compile(r"(?i)indigenous|aboriginal|first nations"),
    "visible_minority": re.compile(r"(?i)visible minority|racialized"),
}


def _clean(label: str) -> str:
    return re.sub(r"\s+", " ", re.sub(r"[*✱]", " ", label)).strip()


def _month_name(ym: str) -> str:
    months = (
        *("January", "February", "March", "April", "May", "June"),
        *("July", "August", "September", "October", "November", "December"),
    )
    if re.fullmatch(r"\d{4}-\d{2}", ym):
        return f"{months[int(ym[5:]) - 1]} {ym[:4]}"
    return ym


def choose_option(value: str, options: list[str]) -> str | None:
    """The option that means ``value`` (exact, yes/no synonyms, then containment)."""
    if not options:
        return value
    norm = {o: re.sub(r"\s+", " ", o).strip().lower() for o in options}
    v = value.strip().lower()
    for o, n in norm.items():
        if n == v:
            return o
    # Same words, different punctuation: "Other (School Not Listed)" = "Other - School ...".
    loose = {o: " ".join(re.findall(r"[a-z0-9]+", n)) for o, n in norm.items()}
    lv = " ".join(re.findall(r"[a-z0-9]+", v))
    same = [o for o, n in loose.items() if n == lv]
    if len(same) == 1:
        return same[0]
    if v in ("yes", "no"):
        for o, n in norm.items():
            if n.startswith(v) and (len(n) == len(v) or not n[len(v)].isalpha()):
                return o
        return None
    if v == "decline":
        return next((o for o, n in norm.items() if _DECLINE.search(n)), None)
    hits = [o for o, n in norm.items() if v in n or (len(n) > 2 and n in v)]
    return hits[0] if len(hits) == 1 else None


_REGIONS = {
    "on": "ontario",
    "qc": "quebec",
    "bc": "british",
    "ab": "alberta",
    "mb": "manitoba",
    "sk": "saskatchewan",
    "ns": "nova",
    "nb": "brunswick",
    "nl": "newfoundland",
    "pe": "prince",
    "yt": "yukon",
    "nt": "northwest",
    "nu": "nunavut",
    "al": "alabama",
    "ak": "alaska",
    "az": "arizona",
    "ar": "arkansas",
    "ca": "california",
    "co": "colorado",
    "ct": "connecticut",
    "de": "delaware",
    "fl": "florida",
    "ga": "georgia",
    "hi": "hawaii",
    "id": "idaho",
    "il": "illinois",
    "in": "indiana",
    "ia": "iowa",
    "ks": "kansas",
    "ky": "kentucky",
    "la": "louisiana",
    "me": "maine",
    "md": "maryland",
    "ma": "massachusetts",
    "mi": "michigan",
    "mn": "minnesota",
    "ms": "mississippi",
    "mo": "missouri",
    "mt": "montana",
    "ne": "nebraska",
    "nv": "nevada",
    "nh": "hampshire",
    "nj": "jersey",
    "nm": "mexico",
    "ny": "york",
    "nc": "carolina",
    "nd": "dakota",
    "oh": "ohio",
    "ok": "oklahoma",
    "or": "oregon",
    "pa": "pennsylvania",
    "ri": "rhode",
    "sc": "carolina",
    "sd": "dakota",
    "tn": "tennessee",
    "tx": "texas",
    "ut": "utah",
    "vt": "vermont",
    "va": "virginia",
    "wa": "washington",
    "wv": "virginia",
    "wi": "wisconsin",
    "wy": "wyoming",
    "dc": "columbia",
}


def _words(t: str) -> list[str]:
    return re.findall(r"[a-z0-9]+", t.lower())


def suggestion_for(value: str, shown: list[str]) -> str | None:
    """A type-ahead suggestion that clearly is ``value`` (e.g. "Toronto, ON" ->
    "Toronto, Ontario, Canada"); None when none or several match."""
    head = _words(value.split(",")[0])
    if not head:
        return None
    hits = [o for o in shown if _words(o)[: len(head)] == head]
    if len(hits) > 1:
        rest = {_REGIONS.get(w, w) for w in _words(value)} - set(head)
        hits = [o for o in hits if rest & set(_words(o))] or hits
    return hits[0] if len(hits) == 1 else None


def _country_in(label: str, k: Knowledge) -> str | None:
    named = [code for code, pat in COUNTRY_WORDS.items() if pat.search(label)]
    if len(named) == 1:
        return named[0]
    if named:
        return None  # several countries in one question: ask the user
    return k.job_countries[0] if len(k.job_countries) == 1 else None


def _link(k: Knowledge, host: str) -> str | None:
    return next((u for u in k.links if host in u.lower()), None)


def _portfolio(k: Knowledge) -> str | None:
    return next(
        (u for u in k.links if not any(h in u.lower() for h in ("linkedin", "github"))),
        None,
    )


def _yes_no(b: bool) -> str:
    return "Yes" if b else "No"


#: Type-to-search fields whose options depend on what is typed.
AUTOCOMPLETE = re.compile(r"(?i)location|city|school|university|college|institution")

Rule = Callable[[str, FormField, Knowledge], Fill | None]


def _identity(lab: str, f: FormField, k: Knowledge) -> Fill | None:
    if re.search(r"(?i)preferred (first )?name", lab):
        v = k.preferred_name or (k.first_name if f.required else None)
        return Fill(v, "profile") if v else None
    if re.search(r"(?i)^first name|given name|^first$", lab):
        return Fill(k.first_name, "profile") if k.first_name else None
    if re.search(r"(?i)^last name|family name|surname|^last$", lab):
        return Fill(k.last_name, "profile") if k.last_name else None
    if re.search(r"(?i)^(full |legal )?name$|^your name|full name|legal name", lab):
        return Fill(k.full_name, "profile") if k.full_name else None
    if f.kind == "email" or re.search(r"(?i)^e-?mail", lab):
        return Fill(k.email, "profile") if k.email else None
    if f.kind == "tel" or re.search(r"(?i)^phone|mobile|telephone", lab):
        return Fill(k.phone, "profile") if k.phone else None
    if re.search(r"(?i)pronoun", lab):
        return Fill(k.pronouns, "application") if k.pronouns else None
    return None


def _links(lab: str, f: FormField, k: Knowledge) -> Fill | None:
    if re.search(r"(?i)linkedin", lab):
        v = _link(k, "linkedin")
    elif re.search(r"(?i)github", lab):
        v = _link(k, "github")
    elif re.search(r"(?i)portfolio|personal (web)?site|^website|other website", lab):
        v = _portfolio(k)
    else:
        return None
    return Fill(v, "profile") if v else None


def _place(lab: str, f: FormField, k: Knowledge) -> Fill | None:
    if re.search(r"(?i)relocat", lab):
        if k.willing_to_relocate is None:
            return None
        return Fill(_yes_no(k.willing_to_relocate), "application")
    if re.search(r"(?i)^country\b|country of residence", lab):
        return Fill(k.country, "application") if k.country else None
    if re.search(r"(?i)^(current )?location|^city|where are you (currently )?(based|located)", lab):
        return Fill(k.location, "profile") if k.location else None
    if re.search(r"(?i)current (company|employer)|^company$|^organi[sz]ation$", lab):
        return Fill(k.current_company, "profile") if k.current_company else None
    return None


def _education(lab: str, f: FormField, k: Knowledge) -> Fill | None:
    if re.search(r"(?i)graduat", lab):
        if not k.graduation_date:
            return None
        if re.search(r"(?i)year", lab):
            return Fill(k.graduation_date[:4], "profile")
        if f.kind == "date" and re.fullmatch(r"\d{4}-\d{2}", k.graduation_date):
            return Fill(f"{k.graduation_date}-01", "profile")
        return Fill(_month_name(k.graduation_date), "profile")
    if re.search(r"(?i)^school|university|college|institution", lab):
        return Fill(k.school, "profile") if k.school else None
    if re.search(r"(?i)^degree", lab):
        return Fill(k.degree, "profile") if k.degree else None
    if re.search(r"(?i)field of study|^major|discipline", lab):
        return Fill(k.field_of_study, "application") if k.field_of_study else None
    if re.search(r"(?i)\bgpa\b|grade point", lab):
        return Fill(k.gpa, "application") if k.gpa else None
    return None


def _authorization(lab: str, f: FormField, k: Knowledge) -> Fill | None:
    sponsor = re.search(r"(?i)sponsor", lab)
    authorized = re.search(
        r"(?i)(legally )?(authori[sz]ed|eligible|permitted) to work|work permit", lab
    )
    if not (sponsor or authorized):
        return None
    country = _country_in(lab, k)
    if country is None:
        return None
    st = k.auth.get(country)
    if st is None or st is WorkAuthStatus.UNKNOWN:
        return None  # A3: never assume authorization
    if sponsor:
        if st in (WorkAuthStatus.CITIZEN, WorkAuthStatus.PERMANENT_RESIDENT):
            return Fill("No", f"work authorization ({country})")
        if st is WorkAuthStatus.REQUIRES_SPONSORSHIP:
            return Fill("Yes", f"work authorization ({country})")
        return None  # "authorized" may still need future sponsorship: ask the user
    yes = st in (
        WorkAuthStatus.CITIZEN,
        WorkAuthStatus.PERMANENT_RESIDENT,
        WorkAuthStatus.AUTHORIZED,
    )
    return Fill(_yes_no(yes), f"work authorization ({country})")


def _logistics(lab: str, f: FormField, k: Knowledge) -> Fill | None:
    if re.search(r"(?i)how did you (hear|find)|where did you (hear|find)|referral source", lab):
        return Fill(k.how_did_you_hear, "application") if k.how_did_you_hear else None
    if re.search(
        r"(?i)(earliest|available|availability|when can you|internship|co-?op).{0,30}"
        r"(start|begin)|availability",
        lab,
    ):
        return Fill(k.earliest_start, "application") if k.earliest_start else None
    if re.search(r"(?i)salary|compensation expectation|pay expectation", lab):
        return Fill(k.salary_expectation, "application") if k.salary_expectation else None
    return None


def _eeo(lab: str, f: FormField, k: Knowledge) -> Fill | None:
    for key, pat in _EEO.items():
        if pat.search(lab) and f.kind in ("select", "radio", "checkbox", "combobox"):
            if key in k.eeo:
                return Fill(k.eeo[key], "application (voluntary)")
            return Fill("decline", "voluntary: declined to self-identify")
    return None


def _documents(lab: str, f: FormField, k: Knowledge) -> Fill | None:
    if f.kind == "file":
        if re.search(r"(?i)autofill|auto-fill|parse", lab):
            return None  # "fill the form from your resume" would overwrite checked answers
        if re.search(r"(?i)resume|\bcv\b|curriculum", lab) or "resume" in f.name.lower():
            return Fill(k.resume_path, "package resume") if k.resume_path else None
        if re.search(r"(?i)cover", lab) or "cover" in f.name.lower():
            return (
                Fill(k.cover_letter_path, "package cover letter") if (k.cover_letter_path) else None
            )
        return None
    if re.search(r"(?i)cover letter", lab) and f.kind == "textarea":
        return Fill(k.cover_letter_text, "package cover letter") if k.cover_letter_text else None
    if re.search(
        r"(?i)why (are you|do you want|would you like|this|us|join)|interest(ed)? in", lab
    ):
        return Fill(k.motivation, "application motivation") if k.motivation else None
    return None


RULES: tuple[Rule, ...] = (
    _documents,
    _eeo,
    _authorization,
    _identity,
    _links,
    _education,
    _place,
    _logistics,
)


def resolve(
    f: FormField,
    k: Knowledge,
    bank: Callable[[str], str | None] = lambda q: None,
) -> Fill | None:
    """The value for ``f``, or None when CareerOS does not know it."""
    lab = _clean(f.label)
    # The user's own answer to this exact question wins over the generic rules.
    if lab and f.kind != "file":
        ans = bank(lab)
        if ans is not None:
            return _fit(Fill(ans, "answer bank"), f)
    for rule in RULES:
        got = rule(lab, f, k)
        if got is not None and got.value:
            return _fit(got, f)
    return None


def _fit(fill: Fill, f: FormField) -> Fill | None:
    """Map a value onto a choice field's options; None if no option means that value."""
    if f.kind not in ("select", "radio", "combobox", "checkbox") or isinstance(fill.value, Path):
        return fill
    if f.kind == "checkbox" and not f.options:
        # A single checkbox: only an explicit yes/no answer may tick it.
        v = str(fill.value).strip().lower()
        if v in ("yes", "true", "no", "false"):
            return Fill("yes" if v in ("yes", "true") else "no", fill.source)
        return None
    if not f.options or (f.kind == "combobox" and AUTOCOMPLETE.search(f.label)):
        return fill  # options appear only after typing: the browser picks the match
    values = fill.value if isinstance(fill.value, list) else [str(fill.value)]
    if f.multiple and len(values) == 1 and "," in values[0]:
        values = [v.strip() for v in values[0].split(",")]
    picked = [choose_option(v, f.options) for v in values]
    if any(p is None for p in picked):
        return None
    chosen = [p for p in picked if p is not None]
    return Fill(chosen if f.multiple else chosen[0], fill.source)


def is_consent(label: str) -> bool:
    """Optional marketing/SMS consents are left unticked."""
    return bool(re.search(r"(?i)consent|marketing|future (job )?opportunit|sms|whatsapp", label))
