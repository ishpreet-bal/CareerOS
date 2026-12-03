"""Application forms, read from the job board itself (ADR 0012).

Each supported system publishes the form a candidate fills in:

* Greenhouse - ``boards-api.greenhouse.io/v1/boards/<board>/jobs/<id>?questions=true``
  (questions, location questions, EEO/compliance questions);
* Ashby - the public job-posting GraphQL query the hosted page itself uses;
* Lever - the hosted ``/apply`` page (standard fields, custom question cards, EEO).

Everything becomes a list of ``FormField`` with a stable ``key`` (the form's own field
name), the question text, its kind, whether it is required and its options.
"""

from __future__ import annotations

import html
import json
import re
import urllib.request
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from typing import Any
from urllib.parse import urlparse

from careeros.core.errors import CareerOSError

#: text | textarea | file | select | multiselect | boolean | date | location
FieldKind = str

ATS_HOSTS = {
    "greenhouse": ("job-boards.greenhouse.io", "boards.greenhouse.io"),
    "ashby": ("jobs.ashbyhq.com",),
    "lever": ("jobs.lever.co",),
}
USER_AGENT = "CareerOS/0.1 (personal job-application assistant)"


class FormError(CareerOSError):
    pass


@dataclass
class FormField:
    key: str
    label: str
    kind: FieldKind
    required: bool = False
    options: list[str] = field(default_factory=list)
    #: The value the form submits for each option, when it differs from the label.
    option_values: list[str] = field(default_factory=list)
    section: str = "application"  # application | eeo | location
    description: str = ""

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> FormField:
        return cls(**d)


@dataclass
class JobForm:
    ats: str
    url: str  # the page a person (or the browser) fills in
    fields: list[FormField]


@dataclass(frozen=True)
class AtsRef:
    ats: str
    board: str
    job: str

    @property
    def apply_url(self) -> str:
        if self.ats == "greenhouse":
            return f"https://job-boards.greenhouse.io/{self.board}/jobs/{self.job}"
        if self.ats == "ashby":
            return f"https://jobs.ashbyhq.com/{self.board}/{self.job}/application"
        return f"https://jobs.lever.co/{self.board}/{self.job}/apply"


def ats_ref(url: str | None) -> AtsRef | None:
    """Which supported system hosts this posting, or None (Workday, company sites, ...)."""
    if not url:
        return None
    p = urlparse(url)
    host = (p.hostname or "").lower()
    parts = [x for x in p.path.split("/") if x]
    if host in ATS_HOSTS["greenhouse"] and len(parts) >= 3 and parts[1] == "jobs":
        return AtsRef("greenhouse", parts[0], parts[2])
    if host in ATS_HOSTS["greenhouse"]:
        m = re.search(r"[?&](?:for|board)=([\w-]+).*?[?&]token=(\d+)", url)
        if m:
            return AtsRef("greenhouse", m.group(1), m.group(2))
    if host in ATS_HOSTS["ashby"] and len(parts) >= 2:
        return AtsRef("ashby", parts[0], parts[1])
    if host in ATS_HOSTS["lever"] and len(parts) >= 2:
        return AtsRef("lever", parts[0], parts[1])
    return None


# --------------------------------------------------------------------------- parsers

_GH_KIND = {
    "input_text": "text",
    "textarea": "textarea",
    "input_file": "file",
    "multi_value_single_select": "select",
    "multi_value_multi_select": "multiselect",
    "input_hidden": "hidden",
}


def _strip_html(s: str | None) -> str:
    text = re.sub(r"<[^>]+>", " ", html.unescape(html.unescape(s or "")))
    return " ".join(text.split())


def parse_greenhouse(payload: dict[str, Any]) -> list[FormField]:
    out: list[FormField] = []

    def add(q: dict[str, Any], section: str) -> None:
        fields = q.get("fields") or []
        # "Resume/CV" offers a file or pasted text: keep the file (the text is a fallback).
        files = [f for f in fields if f.get("type") == "input_file"]
        for f in files or fields:
            kind = _GH_KIND.get(str(f.get("type")), "text")
            if kind == "hidden":
                continue
            values = f.get("values") or []
            out.append(
                FormField(
                    key=str(f["name"]),
                    label=str(q.get("label") or f["name"]),
                    kind=kind,
                    required=bool(q.get("required")),
                    options=[str(v.get("label")) for v in values],
                    option_values=[str(v.get("value")) for v in values],
                    section=section,
                    description=_strip_html(q.get("description")),
                )
            )

    for q in payload.get("questions") or []:
        add(q, "application")
    for q in payload.get("location_questions") or []:
        add(q, "location")
    for block in payload.get("compliance") or []:
        for q in block.get("questions") or []:
            add(q, "eeo")
    for q in (
        payload.get("demographic_questions", {}).get("questions", [])
        if isinstance(payload.get("demographic_questions"), dict)
        else []
    ):
        answers = q.get("answer_options") or []
        out.append(
            FormField(
                key=f"demographic_{q.get('id')}",
                label=str(q.get("name") or ""),
                kind="multiselect" if q.get("type") == "multi_value_multi_select" else "select",
                required=bool(q.get("required")),
                options=[str(a.get("label")) for a in answers],
                option_values=[str(a.get("id")) for a in answers],
                section="eeo",
            )
        )
    return out


_ASHBY_KIND = {
    "String": "text",
    "Email": "text",
    "Phone": "text",
    "LongText": "textarea",
    "File": "file",
    "ValueSelect": "select",
    "MultiValueSelect": "multiselect",
    "Boolean": "boolean",
    "Date": "date",
    "Location": "location",
    "Number": "text",
}


def parse_ashby(payload: dict[str, Any]) -> list[FormField]:
    posting = (payload.get("data") or {}).get("jobPosting")
    if not posting:
        raise FormError("ashby: posting not found (closed or moved)")
    out: list[FormField] = []
    for section_key in ("applicationForm",):
        form = posting.get(section_key) or {}
        for sec in form.get("sections") or []:
            for entry in sec.get("fieldEntries") or []:
                f = entry.get("field") or {}
                if not f.get("path"):
                    continue
                values = f.get("selectableValues") or []
                out.append(
                    FormField(
                        key=str(f["path"]),
                        label=str(f.get("title") or f["path"]),
                        kind=_ASHBY_KIND.get(str(f.get("type")), "text"),
                        required=bool(entry.get("isRequired")),
                        options=[str(v.get("label")) for v in values],
                        option_values=[str(v.get("value")) for v in values],
                    )
                )
    for sec in posting.get("surveyForms") or []:
        for s in sec.get("sections") or []:
            for entry in s.get("fieldEntries") or []:
                f = entry.get("field") or {}
                values = f.get("selectableValues") or []
                if f.get("path"):
                    out.append(
                        FormField(
                            key=str(f["path"]),
                            label=str(f.get("title") or f["path"]),
                            kind=_ASHBY_KIND.get(str(f.get("type")), "text"),
                            required=bool(entry.get("isRequired")),
                            options=[str(v.get("label")) for v in values],
                            option_values=[str(v.get("value")) for v in values],
                            section="eeo",
                        )
                    )
    return out


ASHBY_QUERY = (
    "query ApiJobPosting($organizationHostedJobsPageName: String!, $jobPostingId: String!) "
    "{ jobPosting(organizationHostedJobsPageName: $organizationHostedJobsPageName, "
    "jobPostingId: $jobPostingId) { id title "
    "applicationForm { sections { title fieldEntries { ... on FormFieldEntry "
    "{ id field isRequired } } } } "
    "surveyForms { sections { title fieldEntries { ... on FormFieldEntry "
    "{ id field isRequired } } } } } }"
)

_LEVER_STD = {
    "resume": ("Resume/CV", "file", True),
    "name": ("Full name", "text", True),
    "email": ("Email", "text", True),
    "phone": ("Phone", "text", False),
    "location": ("Current location", "location", False),
    "org": ("Current company", "text", False),
    "urls[LinkedIn]": ("LinkedIn URL", "text", False),
    "urls[GitHub]": ("GitHub URL", "text", False),
    "urls[Portfolio]": ("Portfolio URL", "text", False),
    "urls[Other]": ("Other website", "text", False),
    "urls[Twitter]": ("Twitter URL", "text", False),
    "comments": ("Additional information", "textarea", False),
}


def parse_lever(page: str) -> list[FormField]:
    if 'id="application-form"' not in page and "application-form" not in page:
        raise FormError("lever: no application form on the page (closed or moved)")
    out: list[FormField] = []
    names = set(re.findall(r'name="([^"]+)"', page))
    for key, (label, kind, required) in _LEVER_STD.items():
        if key in names:
            out.append(FormField(key=key, label=label, kind=kind, required=required))
    # Custom question cards: a hidden baseTemplate input carries the JSON definition.
    for tag in re.findall(r"<input[^>]*baseTemplate[^>]*>", page):
        card = re.search(r'name="cards\[([\w-]+)\]\[baseTemplate\]"', tag)
        value = re.search(r'value="([^"]*)"', tag)
        if not card or not value:
            continue
        try:
            tpl = json.loads(html.unescape(value.group(1)))
        except json.JSONDecodeError:
            continue
        for i, f in enumerate(tpl.get("fields") or []):
            kind = {
                "multiple-choice": "select",
                "multiple-select": "multiselect",
                "dropdown": "select",
                "textarea": "textarea",
                "text": "text",
                "file-upload": "file",
            }.get(str(f.get("type")), "text")
            opts = [str(o.get("text")) for o in f.get("options") or []]
            out.append(
                FormField(
                    key=f"cards[{card.group(1)}][field{i}]",
                    label=str(f.get("text") or ""),
                    kind=kind,
                    required=bool(f.get("required")),
                    options=opts,
                    option_values=opts,
                    description=str(f.get("description") or ""),
                )
            )
    for key, label in (
        ("eeo[gender]", "Gender"),
        ("eeo[race]", "Race"),
        ("eeo[veteran]", "Veteran status"),
        ("eeo[disability]", "Disability status"),
    ):
        block = re.search(rf'<select[^>]*name="{re.escape(key)}"[^>]*>(.*?)</select>', page, re.S)
        if block:
            opts = [
                html.unescape(o.strip())
                for o in re.findall(r"<option[^>]*>([^<]*)</option>", block.group(1))
                if o.strip() and not o.strip().lower().startswith("select")
            ]
            out.append(FormField(key=key, label=label, kind="select", options=opts,
                                 option_values=opts, section="eeo"))  # fmt: skip
    return out


# --------------------------------------------------------------------------- client

Getter = Callable[[str], str]
Poster = Callable[[str, str], str]


def _http_get(url: str) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})  # noqa: S310
    with urllib.request.urlopen(req, timeout=30) as resp:  # noqa: S310 - ATS hosts only
        return str(resp.read().decode("utf-8"))


def _http_post(url: str, body: str) -> str:
    req = urllib.request.Request(  # noqa: S310 - ATS hosts only
        url,
        data=body.encode("utf-8"),
        headers={"User-Agent": USER_AGENT, "Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=30) as resp:  # noqa: S310
        return str(resp.read().decode("utf-8"))


class FormClient:
    """Reads a posting's application form. ``get``/``post`` are injectable for tests."""

    def __init__(self, get: Getter | None = None, post: Poster | None = None) -> None:
        self._get = get or _http_get
        self._post = post or _http_post

    def fetch(self, ref: AtsRef) -> JobForm:
        try:
            if ref.ats == "greenhouse":
                api = (
                    f"https://boards-api.greenhouse.io/v1/boards/{ref.board}/jobs/{ref.job}"
                    "?questions=true"
                )
                fields = parse_greenhouse(json.loads(self._get(api)))
            elif ref.ats == "ashby":
                body = json.dumps(
                    {
                        "operationName": "ApiJobPosting",
                        "variables": {
                            "organizationHostedJobsPageName": ref.board,
                            "jobPostingId": ref.job,
                        },
                        "query": ASHBY_QUERY,
                    }
                )
                api = "https://jobs.ashbyhq.com/api/non-user-graphql?op=ApiJobPosting"
                fields = parse_ashby(json.loads(self._post(api, body)))
            else:
                fields = parse_lever(self._get(ref.apply_url))
        except FormError:
            raise
        except Exception as exc:  # network, HTTP, bad payload
            raise FormError(f"{ref.ats}: could not read the form: {exc}") from exc
        if not fields:
            raise FormError(f"{ref.ats}: the form has no fields (closed or moved)")
        return JobForm(ref.ats, ref.apply_url, fields)
