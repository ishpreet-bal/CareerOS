"""Collect what the user has stated (profile, application section, package) for one job."""

from __future__ import annotations

import html
import re
from pathlib import Path

from careeros.apply.fields import Knowledge
from careeros.context import AppContext
from careeros.domain.models import Application, FactCategory, WorkAuthStatus

MARKER = re.compile(r"\[\[.*?\]\]", re.S)


def _doc_text(ctx: AppContext, doc_id: int | None) -> str | None:
    if doc_id is None:
        return None
    return ctx.personal.read_document_content(doc_id).decode("utf-8")


def build(ctx: AppContext, app: Application, package_dir: Path | None) -> Knowledge:
    profile = ctx.personal.get_profile()
    if profile is None or profile.id is None:
        raise ValueError("Import your profile first: careeros profile import <file>")
    job = ctx.jobs.get(app.job_id)
    company = ctx.companies.get(job.company_id)
    appl = dict(profile.preferences.get("application") or {})
    names = (profile.full_name or "").split()
    facts = ctx.personal.list_facts()
    current = [
        f
        for f in facts
        if f.category is FactCategory.EXPERIENCE and f.organization and f.end_date is None
    ]
    edu = [
        f
        for f in facts
        if f.category is FactCategory.EDUCATION and f.description == f"{f.title}, {f.organization}"
    ]
    auth: dict[str, WorkAuthStatus] = {
        a.country: a.status
        for a in ctx.personal.list_work_authorizations(profile.id)
        if a.confirmed_by_user and a.status is not WorkAuthStatus.UNKNOWN
    }
    from careeros.apply.answers import MOTIVATION_QUESTION, lookup

    specific = lookup(ctx, MOTIVATION_QUESTION, company_id=job.company_id)
    motivation = (specific.answer if specific else None) or appl.get("motivation")
    letter = _doc_text(ctx, app.cover_letter_document_id)
    letter_ok = letter is not None and not MARKER.search(letter)
    resume_pdf = Path(appl["resume_pdf"]) if appl.get("resume_pdf") else None
    if resume_pdf is None and package_dir is not None:
        resume_pdf = package_dir / "resume.pdf"
    return Knowledge(
        first_name=names[0] if names else "",
        last_name=" ".join(names[1:]),
        full_name=profile.full_name or "",
        preferred_name=appl.get("preferred_name"),
        email=profile.email,
        phone=profile.phone,
        location=profile.location,
        country=appl.get("country"),
        links=list(profile.links),
        current_company=current[0].organization if current else None,
        school=edu[0].organization if edu else None,
        degree=edu[0].title if edu else None,
        field_of_study=appl.get("field_of_study"),
        graduation_date=profile.graduation_date,
        gpa=str(appl["gpa"]) if appl.get("gpa") is not None else None,
        auth=auth,
        job_countries=list(job.countries),
        how_did_you_hear=appl.get("how_did_you_hear"),
        earliest_start=appl.get("earliest_start"),
        willing_to_relocate=appl.get("willing_to_relocate"),
        salary_expectation=(
            str(appl["salary_expectation"]) if appl.get("salary_expectation") else None
        ),
        pronouns=appl.get("pronouns"),
        eeo={str(k): str(v) for k, v in (appl.get("eeo") or {}).items()},
        motivation=str(motivation).strip() if motivation else None,
        resume_path=resume_pdf,
        cover_letter_path=(package_dir / "cover_letter.pdf") if letter_ok and package_dir else None,
        cover_letter_text=letter if letter_ok else None,
        company=company.name,
    )


def markdown_to_html(md: str, title: str) -> str:
    """Enough Markdown for the drafts CareerOS writes (headings, bullets, bold, paragraphs)."""
    out = [
        "<!doctype html><html><head><meta charset='utf-8'>",
        f"<title>{html.escape(title)}</title><style>",
        "body{font-family:Helvetica,Arial,sans-serif;font-size:10.5pt;line-height:1.35;"
        "margin:0.6in;color:#111}h1{font-size:18pt;margin:0 0 4pt}h2{font-size:11.5pt;"
        "text-transform:uppercase;border-bottom:1px solid #999;margin:12pt 0 4pt}"
        "ul{margin:2pt 0 6pt 16pt;padding:0}li{margin:1pt 0}p{margin:3pt 0}",
        "</style></head><body>",
    ]
    in_list = False
    for raw in md.splitlines():
        line = html.escape(raw.rstrip())
        line = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", line)
        if line.startswith("- "):
            if not in_list:
                out.append("<ul>")
                in_list = True
            out.append(f"<li>{line[2:]}</li>")
            continue
        if in_list:
            out.append("</ul>")
            in_list = False
        if line.startswith("## "):
            out.append(f"<h2>{line[3:]}</h2>")
        elif line.startswith("# "):
            out.append(f"<h1>{line[2:]}</h1>")
        elif line:
            out.append(f"<p>{line}</p>")
    if in_list:
        out.append("</ul>")
    out.append("</body></html>")
    return "\n".join(out)
