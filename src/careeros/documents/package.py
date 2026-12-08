"""Prepare a review-ready application package (M8).

Writes files under ``<data_dir>/packages/`` (outside any repository), records documents,
creates outreach *drafts*, and runs the truthfulness and style checks. The application
becomes ``ready_for_review`` only if every document has zero unsupported statements.
Submitting and sending are separate steps: by the user, or - only when the user turned
automation on (ADR 0010) - by `careeros apply` / `careeros autopilot`, behind its gates.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from careeros.context import AppContext
from careeros.core.clock import utc_now_iso
from careeros.core.db import to_json
from careeros.documents import builder
from careeros.documents.truth import Corpus, TruthReport, check
from careeros.domain.models import (
    Application,
    ApplicationStatus,
    Document,
    DocumentKind,
)
from careeros.jobs import analysis as job_analysis
from careeros.jobs.eligibility import assess_and_save
from careeros.profile.importer import latest_style
from careeros.profile.style import distance
from careeros.research import research
from careeros.text import slug

STYLE_LIMIT = 0.35  # drafts further than this from your samples are flagged (uncalibrated)


@dataclass
class PackageResult:
    application_id: int
    directory: Path
    status: str
    checks: dict[str, dict[str, Any]] = field(default_factory=dict)
    eligibility: str = ""
    unknown_inputs: list[str] = field(default_factory=list)

    @property
    def unsupported(self) -> int:
        return sum(len(c["truth"]["unsupported"]) for c in self.checks.values())

    @property
    def placeholders(self) -> int:
        return sum(len(c["truth"]["placeholders_to_fill"]) for c in self.checks.values())


def _check(text: str, corp: Corpus, style: dict[str, Any] | None) -> dict[str, Any]:
    rep: TruthReport = check(text, corp)
    out: dict[str, Any] = {"truth": rep.as_dict()}
    if style:
        d = distance(style, text)
        out["style"] = {**d, "flag": d["distance"] > STYLE_LIMIT}
    return out


def _store(
    ctx: AppContext, kind: DocumentKind, title: str, text: str, job_id: int, previous: int | None
) -> int:
    version = 1
    if previous is not None:
        version = ctx.personal.get_document(previous).version + 1
    doc = ctx.personal.add_document(
        Document(
            kind=kind,
            title=title,
            format="md",
            job_id=job_id,
            parent_document_id=previous,
            version=version,
        ),
        text.encode("utf-8"),
    )
    assert doc.id is not None
    return doc.id


def package_dir(ctx: AppContext, app_id: int, company: str, title: str) -> Path:
    d = ctx.data_dir / "packages" / f"{app_id:04d}-{slug(company, 24)}-{slug(title, 48)}"
    (d / "outreach").mkdir(parents=True, exist_ok=True)
    return d


def prepare(ctx: AppContext, job_id: int) -> PackageResult:
    job = ctx.jobs.get(job_id)
    a = job_analysis.analyze(ctx, job)
    elig = assess_and_save(ctx, job, a)
    brief = research(ctx, job.company_id)
    inp = builder.gather(ctx, job, a, brief)
    corp = builder.corpus(inp)
    style = latest_style(ctx)

    existing = ctx.db.query_one("SELECT id FROM applications WHERE job_id=?", (job_id,))
    if existing is None:
        app = ctx.personal.create_application(
            Application(job_id=job_id, status=ApplicationStatus.SHORTLISTED, deadline=job.closes_at)
        )
    else:
        app = ctx.personal.get_application(int(existing["id"]))
    assert app.id is not None
    if app.status in (ApplicationStatus.SHORTLISTED, ApplicationStatus.READY_FOR_REVIEW):
        app = ctx.personal.update_application_status(
            app.id, ApplicationStatus.PREPARING, details={"by": "careeros prepare"}
        )
    elif app.status is not ApplicationStatus.PREPARING:
        raise ValueError(
            f"Application {app.id} is '{app.status.value}'; packages are only (re)built before "
            "you submit."
        )
    assert app.id is not None
    d = package_dir(ctx, app.id, inp.company.name, job.title)

    resume_md, resume_ids = builder.resume(inp)
    letter_md, letter_ids = builder.cover_letter(inp)
    answers_md, answer_ids = builder.answers(inp)
    emails = builder.outreach(inp)
    checks: dict[str, dict[str, Any]] = {
        "resume": _check(resume_md, corp, None),
        "cover_letter": _check(letter_md, corp, style),
        "answers": _check(answers_md, corp, None),
    }
    for e in emails:
        checks[f"outreach_{e.kind}"] = _check(f"{e.subject}\n\n{e.body}", corp, style)

    r_id = _store(
        ctx,
        DocumentKind.RESUME_TAILORED,
        f"Resume — {job.title}",
        resume_md,
        job_id,
        app.resume_document_id,
    )
    c_id = _store(
        ctx,
        DocumentKind.COVER_LETTER,
        f"Cover letter — {job.title}",
        letter_md,
        job_id,
        app.cover_letter_document_id,
    )
    q_id = _store(
        ctx,
        DocumentKind.APPLICATION_ANSWERS,
        f"Answers — {job.title}",
        answers_md,
        job_id,
        app.answers_document_id,
    )
    now = utc_now_iso()
    with ctx.db.transaction() as c:
        c.execute(
            "UPDATE applications SET resume_document_id=?, cover_letter_document_id=?,"
            " answers_document_id=?, updated_at=? WHERE id=?",
            (r_id, c_id, q_id, now, app.id),
        )
        c.execute("DELETE FROM outreach WHERE application_id=? AND status='draft'", (app.id,))
    for e in emails:
        doc_id = _store(
            ctx,
            DocumentKind.OTHER,
            f"Outreach ({e.kind}) — {job.title}",
            f"Subject: {e.subject}\n\n{e.body}",
            job_id,
            None,
        )
        with ctx.db.transaction() as c:
            c.execute(
                "INSERT INTO outreach (application_id, kind, status, subject, body, document_id,"
                " checks, created_at, updated_at) VALUES (?,?,?,?,?,?,?,?,?)",
                (
                    app.id,
                    e.kind,
                    "draft",
                    e.subject,
                    e.body,
                    doc_id,
                    to_json(checks[f"outreach_{e.kind}"]),
                    now,
                    now,
                ),
            )
        (d / "outreach" / f"{e.kind}.md").write_text(
            f"Subject: {e.subject}\n\n{e.body}", encoding="utf-8"
        )
    (d / "resume.md").write_text(resume_md, encoding="utf-8")
    (d / "cover_letter.md").write_text(letter_md, encoding="utf-8")
    (d / "answers.md").write_text(answers_md, encoding="utf-8")
    ok = all(c["truth"]["ok"] for c in checks.values())
    result = PackageResult(app.id, d, "", checks, elig.verdict.value, elig.unknown_inputs)
    (d / "sources.md").write_text(
        _sources(ctx, resume_ids, letter_ids, answer_ids, brief), encoding="utf-8"
    )
    (d / "checklist.md").write_text(_checklist(inp, result, elig.reasons, ok), encoding="utf-8")
    status = ApplicationStatus.READY_FOR_REVIEW if ok else ApplicationStatus.PREPARING
    if status is ApplicationStatus.READY_FOR_REVIEW:
        ctx.personal.update_application_status(
            app.id,
            status,
            details={"unsupported": 0, "placeholders": result.placeholders, "package": str(d)},
        )
    with ctx.db.transaction() as c:
        c.execute(
            "INSERT INTO application_events (application_id, event_type, details, occurred_at)"
            " VALUES (?,?,?,?)",
            (
                app.id,
                "package_prepared",
                to_json(
                    {
                        "unsupported": result.unsupported,
                        "placeholders": result.placeholders,
                        "eligibility": elig.verdict.value,
                        "directory": str(d),
                    }
                ),
                utc_now_iso(),
            ),
        )
    result.status = status.value
    return result


def _sources(ctx: AppContext, *groups: Any) -> str:
    *id_groups, brief = groups
    lines = [
        "# Sources for this package",
        "",
        "Every statement about you comes from these profile facts:",
        "",
    ]
    seen: set[int] = set()
    for ids in id_groups:
        for fid in ids:
            if fid in seen:
                continue
            seen.add(fid)
            f = ctx.personal.get_fact(fid)
            lines.append(f"- F{fid} [{f.category.value}] {f.title}: {f.description}")
    if brief.facts:
        lines += ["", "Research used (cited; verify before relying on it):", ""]
        lines += [f"- {f['text']} — {f['source_ref']}" for f in brief.facts]
    return "\n".join(lines) + "\n"


def _checklist(inp: builder.AppInputs, r: PackageResult, reasons: list[str], ok: bool) -> str:
    job = inp.job
    lines = [
        f"# Checklist — {job.title}, {inp.company.name}",
        "",
        "CareerOS prepared these drafts. Review them and fill any [[...]] marker in your own",
        f"words. Then `careeros apply {r.application_id}` fills the form for you (you press",
        "submit), or autopilot submits it if you turned that on and every check passes.",
        f"If you submit by hand: `careeros apps status {r.application_id} submitted`.",
        "",
        f"- Apply at: {job.url or '[[find the application link]]'}",
        f"- Deadline: {job.closes_at or 'not stated'}",
        f"- Eligibility: **{r.eligibility}**",
    ]
    for reason in reasons:
        lines.append(f"  - {reason}")
    if r.unknown_inputs:
        lines.append(
            "  - Needs your confirmation: "
            + ", ".join(r.unknown_inputs)
            + " (run `careeros profile import` with these stated, or answer them yourself)"
        )
    lines += ["", "## Checks", ""]
    for name, c in r.checks.items():
        t = c["truth"]
        mark = "OK" if t["ok"] else f"{len(t['unsupported'])} UNSUPPORTED"
        extra = ""
        if "style" in c:
            extra = f"; style distance {c['style']['distance']:.2f}" + (
                " (differs from your samples)" if c["style"]["flag"] else ""
            )
        lines.append(f"- {name}: {mark}; {len(t['placeholders_to_fill'])} to fill{extra}")
        for issue in t["unsupported"]:
            lines.append(f'  - "{issue["sentence"][:100]}" — {issue["problem"]}')
    lines += [
        "",
        "## Before you submit",
        "",
        "- [ ] Every [[...]] marker replaced in your own words",
        "- [ ] Resume bullets reviewed (all come from your profile facts; see sources.md)",
        "- [ ] Eligibility items above confirmed",
        "- [ ] Outreach: find the right person yourself (company site, your school's alumni",
        "      network); CareerOS does not look people up or scrape any site",
        "",
        "Overall: "
        + (
            "ready for your review"
            if ok
            else "NOT ready: fix the unsupported "
            "statements above (or your profile facts) and run prepare again"
        ),
    ]
    return "\n".join(lines) + "\n"
