"""Prepare an application package (M8): deterministic baseline or model path.

Both paths end the same way: every statement is re-checked (truthfulness), documents are
stored as versioned ``documents`` rows (personal data, in the data directory), copies are
exported to ``<data dir>/exports/job-<id>/`` and the job's application moves to
``ready_for_review``. **Nothing is ever submitted** - you review and submit.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from careeros.context import AppContext
from careeros.core.clock import utc_now, utc_now_iso
from careeros.core.db import from_json
from careeros.core.errors import CareerOSError
from careeros.discovery.service import analyze_job
from careeros.documents import jake
from careeros.documents.builder import (
    build_answers,
    build_letter,
    build_resume,
    grounding,
    header_of,
    relevance,
    render_answers,
    render_resume,
)
from careeros.documents.keywords import Coverage, coverage, posting_terms
from careeros.documents.playbook import PLAYBOOK_VERSION, Grade, grade_bullets, grade_letter
from careeros.documents.truthfulness import (
    GroundingFact,
    Violation,
    check_bullets,
    check_letter,
)
from careeros.domain.models import (
    Application,
    ApplicationStatus,
    Document,
    DocumentKind,
    ObjectiveStatus,
    Priority,
)
from careeros.llm.base import ModelAdapter
from careeros.profile.style import distance
from careeros.quality.human_style import StyleReport, check_text


@dataclass
class Package:
    job_id: int
    application_id: int
    resume_md: str
    letter_md: str
    answers_md: str
    document_ids: dict[str, int]
    export_dir: Path
    method: str
    unsupported_claims: int
    style_distance: float | None = None
    objective_id: int | None = None
    notes: list[str] = field(default_factory=list)
    #: ATS keyword coverage of the tailored resume against the posting.
    keywords: Coverage | None = None
    #: Writing check of the cover letter (rules H1-H7).
    letter_style: StyleReport | None = None
    resume_pdf: Path | None = None
    resume_pages: int | None = None


def _context(ctx: AppContext, job_id: int) -> dict[str, Any]:
    profile = ctx.personal.get_profile()
    if profile is None:
        raise CareerOSError("No profile: run `careeros profile import <file>` first.")
    job = ctx.jobs.get(job_id)
    company = ctx.companies.get(job.company_id)
    analysis = ctx.jobs.get_analysis(job_id) or analyze_job(ctx, job_id)
    facts = ctx.personal.list_facts()
    if not facts:
        raise CareerOSError("Your profile has no active facts to build documents from.")
    skills = ctx.personal.list_skills()
    score = ctx.db.query_one(
        "SELECT top_fact_ids FROM match_scores WHERE job_id=? AND profile_version=?",
        (job_id, profile.version),
    )
    research = ctx.db.query_one(
        "SELECT summary, facts FROM company_research WHERE company_id=? AND expires_at > "
        "datetime('now')",
        (company.id,),
    )
    style = ctx.personal.latest_style_profile()
    return {
        "profile": profile,
        "job": job,
        "company": company,
        "analysis": analysis,
        "facts": facts,
        "skills": skills,
        "top": from_json(score["top_fact_ids"], []) if score else [],
        "research": (
            {
                "summary": research["summary"],
                "verified": from_json(research["facts"], {}).get("verified", []),
            }
            if research
            else None
        ),
        "style": style.features if style else None,
    }


def _check_all(
    c: dict[str, Any], bullets: list[dict[str, Any]], letter: str, letter_ids: list[Any]
) -> list[Violation]:
    facts = {
        f.id: GroundingFact.from_dict(g)
        for f, g in zip(c["facts"], grounding(c["facts"]), strict=True)
        if f.id
    }
    evidenced = [s.name for s in c["skills"] if s.evidence_fact_ids]
    job = c["job"]
    return check_bullets(bullets, facts, evidenced) + check_letter(
        letter,
        letter_ids,
        facts,
        evidenced,
        context=(job.description_raw or "") + str(c["research"] or ""),
        # Your stated terms (preferences.terms) may be named in the availability line.
        title=f"{job.title} {c['company'].name} "
        + " ".join(map(str, c["profile"].preferences.get("terms") or [])),
    )


def _store(
    ctx: AppContext,
    c: dict[str, Any],
    resume_md: str,
    letter_md: str,
    answers_md: str,
    *,
    method: str,
    objective_id: int | None,
    unsupported: int,
    rewrites: dict[int, str] | None = None,
) -> Package:
    job = c["job"]
    # One folder per prepared version, so an application always points at the exact
    # resume and cover letter it was prepared with: exports/job-<id>/v<n>/.
    version = 1 + len(
        [d for d in ctx.personal.list_documents(DocumentKind.RESUME_TAILORED) if d.job_id == job.id]
    )
    out = ctx.data_dir / "exports" / f"job-{job.id}" / f"v{version}"
    out.mkdir(parents=True, exist_ok=True)
    # Jake's Resume (LaTeX -> one-page PDF), keyword coverage and the writing check.
    terms = posting_terms(c["analysis"], job.title)
    rel = {f.id: relevance(f, c["analysis"], c["top"]) for f in c["facts"] if f.id}
    jr = jake.build(c["profile"], c["facts"], c["skills"], rel, terms, rewrites)
    fit = jake.fit_one_page(jr, out / "resume.pdf")
    resume_tex = jr.render()
    (out / "resume.tex").write_text(resume_tex, encoding="utf-8")
    kw = coverage(terms, jr.text(), c["facts"], c["skills"])
    letter_style = check_text(
        letter_md,
        kind="letter",
        company=c["company"].name,
        posting_terms=terms + [w for w in job.title.split() if len(w) > 3],
        style_profile=c["style"],
    )
    answer_styles = [
        check_text(a, kind="answer", style_profile=c["style"])
        for a in answers_md.split("\n## ")[1:]
    ]
    # Playbook grades (documents/playbook.py): the standard every package is held to.
    letter_grade = grade_letter(
        letter_md,
        company=c["company"].name,
        posting_terms=terms + [w for w in job.title.split() if len(w) > 3],
    )
    bullet_grade = grade_bullets(
        [b[2] for e in jr.experience + jr.projects for b in e.bullets],
        [[b[2] for b in e.bullets] for e in jr.experience + jr.projects],
    )
    letter_pages = jake.letter_pdf(
        c["profile"], letter_md, utc_now().strftime("%B %-d, %Y"), out / "cover_letter.pdf"
    )
    (out / "report.md").write_text(
        _report(c, kw, letter_style, answer_styles, fit, method)
        + _playbook_section(letter_grade, bullet_grade, letter_pages),
        encoding="utf-8",
    )
    (out / "meta.json").write_text(
        json.dumps(
            {
                "version": version,
                "method": method,
                "prepared_at": utc_now_iso(),
                "letter_score": letter_style.score,
                "playbook_version": PLAYBOOK_VERSION,
                "letter_playbook": letter_grade.score,
                "letter_words": letter_grade.metrics.get("words"),
                "letter_pages": letter_pages,
                "resume_playbook": bullet_grade.score,
                "letter_passed": letter_style.passed,
                "keyword_coverage": round(kw.ratio, 3),
                "keywords_matched": kw.matched,
                "keyword_gaps": kw.gaps,
                "resume_pages": fit["pages"],
                "objective_id": objective_id,
            },
            indent=1,
        ),
        encoding="utf-8",
    )
    (out / "apply.md").write_text(_apply_kit(c, out), encoding="utf-8")
    assert job.id is not None
    title = f"{job.title} - {c['company'].name}"
    store = ctx.personal
    ids: dict[str, int] = {}
    for kind, body in (
        (DocumentKind.RESUME_TAILORED, resume_tex),
        (DocumentKind.COVER_LETTER, letter_md),
        (DocumentKind.APPLICATION_ANSWERS, answers_md),
    ):
        prev = [d for d in store.list_documents(kind) if d.job_id == job.id]
        doc = store.add_document(
            Document(
                kind=kind,
                title=title,
                format="tex" if kind is DocumentKind.RESUME_TAILORED else "md",
                job_id=job.id,
                version=len(prev) + 1,
                parent_document_id=prev[-1].id if prev else None,
            ),
            content=body.encode("utf-8"),
        )
        assert doc.id is not None
        ids[kind.value] = doc.id
    app = store.get_application_for_job(job.id) or store.create_application(
        Application(job_id=job.id, priority=Priority.HIGH, deadline=job.closes_at)
    )
    assert app.id is not None
    app = store.update_application(
        app.model_copy(
            update={
                "resume_document_id": ids["resume_tailored"],
                "cover_letter_document_id": ids["cover_letter"],
                "answers_document_id": ids["application_answers"],
                "objective_id": objective_id or app.objective_id,
            }
        ),
        event=f"documents_prepared:{method}",
    )
    assert app.id is not None
    if app.status in (ApplicationStatus.SHORTLISTED, ApplicationStatus.PREPARING):
        store.update_application_status(
            app.id, ApplicationStatus.READY_FOR_REVIEW, details={"method": method}
        )
    (out / "resume.md").write_text(resume_md, encoding="utf-8")
    (out / "cover_letter.md").write_text(letter_md, encoding="utf-8")
    (out / "answers.md").write_text(answers_md, encoding="utf-8")
    style = distance(c["style"], letter_md) if c["style"] else None
    return Package(
        job_id=job.id,
        application_id=app.id,
        resume_md=resume_md,
        letter_md=letter_md,
        answers_md=answers_md,
        document_ids=ids,
        export_dir=out,
        method=method,
        unsupported_claims=unsupported,
        style_distance=style,
        objective_id=objective_id,
        keywords=kw,
        letter_style=letter_style,
        resume_pdf=fit["pdf"],
        resume_pages=fit["pages"],
    )


def _apply_kit(c: dict[str, Any], out: Path) -> str:
    """Everything needed to fill the employer's form by hand, in one place."""
    p, job = c["profile"], c["job"]
    edu = next((f for f in c["facts"] if f.category.value == "education"), None)
    terms = ", ".join(map(str, p.preferences.get("terms") or [])) or "(set preferences.terms)"
    lines = [
        f"# Apply: {job.title} - {c['company'].name}",
        "",
        f"1. Open the posting: {job.url or '(no URL stored)'}",
        f"2. Upload `{out / 'resume.pdf'}` (one page, Jake's template).",
        f"3. Cover letter: `{out / 'cover_letter.md'}` (paste, or save as PDF).",
        "4. Answer the form with the values below; check every attestation yourself.",
        "5. After you submit: `careeros app update <application id> submitted`.",
        "",
        "| Field | Value |",
        "|---|---|",
        f"| Name | {p.full_name or ''} |",
        f"| Email | {p.email or ''} |",
        f"| Location | {p.location or ''} |",
        *[f"| Link | {link} |" for link in p.links],
        f"| School | {edu.organization if edu else ''} |",
        f"| Degree | {edu.title if edu else ''} |",
        f"| Expected graduation | {p.graduation_date or 'NOT SET - add graduation_date'} |",
        f"| Available terms | {terms} |",
        "| Work authorization / sponsorship | answer yourself - CareerOS never assumes it |",
        "",
        "Application answers: see answers.md in this folder.",
    ]
    return "\n".join(lines) + "\n"


def _playbook_section(letter: Grade, bullets: Grade, letter_pages: int | None) -> str:
    lines = [
        "",
        f"## Playbook ({PLAYBOOK_VERSION})",
        f"- cover letter: {letter.score}/100, {letter.metrics.get('words')} words, "
        f"{letter_pages if letter_pages is not None else '?'} page(s)"
        + ("" if letter.passed else " - NEEDS WORK"),
        *[f"  - {i}" for i in letter.issues],
        f"- resume bullets: {bullets.score}/100" + ("" if bullets.passed else " - NEEDS WORK"),
        *[f"  - {i}" for i in bullets.issues],
    ]
    return "\n".join(lines) + "\n"


def _report(
    c: dict[str, Any],
    kw: Coverage,
    letter: StyleReport,
    answers: list[StyleReport],
    fit: dict[str, Any],
    method: str,
) -> str:
    job = c["job"]
    lines = [
        f"# {job.title} - {c['company'].name}",
        "",
        f"Prepared by CareerOS ({method}). Nothing was submitted.",
        f"Posting: {job.url or '-'}",
        "",
        "## Resume (Jake's template)",
        f"- pages: {fit['pages'] if fit['pages'] is not None else 'not compiled (no pdflatex)'}"
        + (
            f"; {fit['dropped_to_fit']} least-relevant bullet(s) dropped to fit"
            if fit["dropped_to_fit"]
            else ""
        ),
        "",
        "## ATS keywords",
        *[f"- {x.strip()}" for x in kw.lines()],
        "",
        f"## Cover letter writing check: {letter.score}/100 "
        + ("PASS" if letter.passed else "NEEDS WORK"),
        *([f"- {i}" for i in letter.issues] or ["- no issues found"]),
        *[f"- {k}: {v}" for k, v in letter.metrics.items()],
        "",
        "## Answers writing check",
        *[
            f"- answer {n}: {a.score}/100" + (f" ({a.feedback(3)})" if a.issues else "")
            for n, a in enumerate(answers, start=1)
        ],
        "",
        "All statements cite your profile facts (truthfulness rules T1-T5).",
        "No checker can promise how an employer's AI detector scores a text; specific, true",
        "writing in your own voice is the goal. Read it once and change anything that does",
        "not sound like you.",
    ]
    return "\n".join(lines) + "\n"


def prepare_deterministic(ctx: AppContext, job_id: int) -> Package:
    """No model: facts verbatim, template letter and answers. Always truthful."""
    c = _context(ctx, job_id)
    job, company = c["job"], c["company"]
    resume = build_resume(c["profile"], c["facts"], c["skills"], c["analysis"], c["top"])
    terms = posting_terms(c["analysis"], job.title)
    have = coverage(terms, "", c["facts"], c["skills"]).addable
    letter, letter_ids = build_letter(
        c["profile"],
        c["facts"],
        job.title,
        company.name,
        c["analysis"],
        c["top"],
        have,
        posting_text=job.description_raw or "",
    )
    answers = build_answers(c["facts"], job.title, company.name, c["analysis"], c["profile"])
    violations = _check_all(c, resume.bullets(), letter, letter_ids)
    for a in answers:
        violations += _check_all(c, [], str(a["answer"]), a["fact_ids"])
    if violations:  # a bug in a template, never acceptable
        raise CareerOSError(
            "deterministic draft failed truthfulness: " + "; ".join(map(str, violations))
        )
    return _store(
        ctx,
        c,
        render_resume(resume),
        letter,
        render_answers(answers),
        method="deterministic",
        objective_id=None,
        unsupported=0,
    )


def application_inputs(c: dict[str, Any]) -> dict[str, Any]:
    job = c["job"]
    a = c["analysis"]
    return {
        "text": job.description_raw or job.title,
        "job_title": job.title,
        "company": c["company"].name,
        "job_skills": list(a.get("required_skills", [])) + list(a.get("preferred_skills", [])),
        "facts": grounding(c["facts"]),
        "skills": [s.name for s in c["skills"] if s.evidence_fact_ids],
        "candidate": header_of(c["profile"]),
        **({"research": c["research"]} if c["research"] else {}),
        **({"style_features": c["style"]} if c["style"] else {}),
        **(
            {"letter_paragraphs": c["profile"].preferences["letter_paragraphs"]}
            if c["profile"].preferences.get("letter_paragraphs")
            else {}
        ),
    }


def prepare_with_models(
    ctx: AppContext, job_id: int, *, adapter: ModelAdapter | None = None
) -> Package:
    """Run the ``prepare_application`` playbook through the Career Manager (mock models
    unless real providers were approved, M10), then store the checked result."""
    from careeros.manager.manager import CareerManager, ObjectiveRequest

    c = _context(ctx, job_id)
    manager = CareerManager(ctx, adapter=adapter)
    oid = manager.submit(
        ObjectiveRequest(
            title=f"Prepare application: {c['job'].title} at {c['company'].name}",
            kind="prepare_application",
            inputs=application_inputs(c),
        )
    )
    summary = manager.run(oid)
    if summary.status is not ObjectiveStatus.DONE:
        raise CareerOSError(
            f"Objective {oid} is {summary.status.value} ({summary.stop_reason}). "
            "See `careeros approvals` and `careeros resume {oid}`."
        )
    return collect(ctx, job_id, oid)


def collect(ctx: AppContext, job_id: int, objective_id: int) -> Package:
    """Store the result of a finished ``prepare_application`` objective."""
    c = _context(ctx, job_id)
    row = ctx.db.query_one(
        "SELECT r.output FROM tasks t JOIN task_results r ON r.id = t.accepted_result_id"
        " WHERE t.objective_id=? AND t.step='assemble'",
        (objective_id,),
    )
    if row is None:
        raise CareerOSError(f"objective {objective_id} has no assembled package")
    out = from_json(row["output"], {})
    bullets = out.get("resume_bullets", [])
    letter = str(out.get("letter", ""))
    violations = _check_all(c, bullets, letter, out.get("letter_fact_ids", []))
    if violations:
        raise CareerOSError(
            "package failed the final truthfulness check: " + "; ".join(map(str, violations))
        )
    rewrites = {int(k): v for k, v in (out.get("rewrites") or {}).items()}
    job, company = c["job"], c["company"]
    resume = build_resume(
        c["profile"], c["facts"], c["skills"], c["analysis"], c["top"], rewrites=rewrites
    )
    answers = build_answers(c["facts"], job.title, company.name, c["analysis"], c["profile"])
    return _store(
        ctx,
        c,
        render_resume(resume),
        letter.strip() + "\n",
        render_answers(answers),
        method="model",
        objective_id=objective_id,
        unsupported=0,
        rewrites=rewrites,
    )
