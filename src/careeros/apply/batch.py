"""Batches: fill, review, approve, submit (ADR 0012).

``fill``    reads each posting's form and answers every field (``answers.resolve``);
            writes ``batch.json`` and a review page listing every answer.
``answer``  records your answer to a question (and remembers it for next time).
``approve`` records your approval: a hash of each application's exact answers.
``submit``  sends approved applications whose answers still match that hash, with no
            unanswered required question, within the daily cap; anything unexpected
            (a bot check, a field it can't fill, no confirmation) stops that one and
            hands it to you.
"""

from __future__ import annotations

import hashlib
import html
import json
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from careeros.apply.answers import Answer, Knowledge, resolve
from careeros.apply.forms import FormClient, FormError, FormField, ats_ref
from careeros.context import AppContext
from careeros.core.errors import CareerOSError

READY, NEEDS_YOU, UNSUPPORTED, APPROVED = "ready", "needs_you", "unsupported", "approved"
SUBMITTED, FAILED, HANDED_OFF = "submitted", "failed", "handed_to_you"


class BatchError(CareerOSError):
    pass


@dataclass
class Item:
    job_id: int
    title: str
    company: str
    url: str
    ats: str | None
    apply_url: str | None
    folder: str | None
    state: str
    fields: list[dict[str, Any]] = field(default_factory=list)
    answers: list[dict[str, Any]] = field(default_factory=list)
    note: str = ""
    approved_hash: str | None = None
    submitted_at: str | None = None
    evidence: list[str] = field(default_factory=list)  # screenshots

    def answer_objs(self) -> list[Answer]:
        return [Answer.from_dict(a) for a in self.answers]

    def digest(self) -> str:
        payload = json.dumps(
            [[a["key"], a["value"], a["status"]] for a in self.answers], sort_keys=True
        )
        return hashlib.sha256(payload.encode()).hexdigest()

    def missing(self) -> list[Answer]:
        return [a for a in self.answer_objs() if a.status == "needs_you"]


@dataclass
class Batch:
    id: str
    created_at: str
    items: list[Item]
    approved_at: str | None = None

    def to_json(self) -> str:
        return json.dumps(asdict(self), indent=2, sort_keys=True)

    @classmethod
    def from_json(cls, text: str) -> Batch:
        d = json.loads(text)
        return cls(d["id"], d["created_at"], [Item(**i) for i in d["items"]], d.get("approved_at"))


def root(ctx: AppContext) -> Path:
    return ctx.data_dir / "apply"


def batch_dir(ctx: AppContext, batch_id: str) -> Path:
    return root(ctx) / batch_id


def load(ctx: AppContext, batch_id: str | None = None) -> Batch:
    if batch_id is None:
        ids = sorted(p.name for p in root(ctx).glob("batch-*") if (p / "batch.json").exists())
        if not ids:
            raise BatchError("No batches yet: run `careeros apply fill`.")
        batch_id = ids[-1]
    path = batch_dir(ctx, batch_id) / "batch.json"
    if not path.exists():
        raise BatchError(f"No batch {batch_id!r}.")
    return Batch.from_json(path.read_text(encoding="utf-8"))


def save(ctx: AppContext, batch: Batch) -> Path:
    d = batch_dir(ctx, batch.id)
    d.mkdir(parents=True, exist_ok=True)
    (d / "batch.json").write_text(batch.to_json(), encoding="utf-8")
    (d / "review.html").write_text(review_html(batch), encoding="utf-8")
    return d


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _package_folder(ctx: AppContext, job_id: int) -> Path | None:
    app = ctx.personal.get_application_for_job(job_id)
    if app is None or app.resume_document_id is None:
        return None
    doc = ctx.personal.get_document(app.resume_document_id)
    folder = ctx.data_dir / "exports" / f"job-{job_id}" / f"v{doc.version}"
    return folder if folder.exists() else None


def _skills(ctx: AppContext) -> list[str]:
    return [s.name for s in ctx.personal.list_skills() if s.evidence_fact_ids]


def _settle(item: Item) -> None:
    """State from the answers: a person-check form is yours to finish; otherwise ready
    unless a required question is unanswered."""
    answers = item.answer_objs()
    if any(a.note.startswith("checks that a person") for a in answers):
        item.state, item.approved_hash = HANDED_OFF, None
        item.note = (
            "this form checks that a person is applying, so CareerOS won't send it: the "
            "answers below are ready for you to paste in"
        )
        return
    missing = [a for a in answers if a.status == "needs_you"]
    if missing:
        item.state = NEEDS_YOU
        item.note = f"{len(missing)} question(s) need your answer"
    else:
        item.state = APPROVED if item.approved_hash else READY
        item.note = ""


def candidates(ctx: AppContext, limit: int) -> list[int]:
    """Jobs with a prepared package, not yet submitted, on a supported form system."""
    from careeros.domain.models import ApplicationStatus as S

    out = []
    for app in ctx.personal.list_applications():
        if app.status not in (S.SHORTLISTED, S.PREPARING, S.READY_FOR_REVIEW):
            continue
        if ats_ref(ctx.jobs.get(app.job_id).url) and _package_folder(ctx, app.job_id):
            out.append(app.job_id)
    return out[:limit]


def fill(
    ctx: AppContext,
    job_ids: list[int],
    *,
    client: FormClient | None = None,
    prepare: Callable[[int], None] | None = None,
) -> Batch:
    """Read each form and answer it. ``prepare`` builds a missing package first."""
    client = client or FormClient()
    profile = ctx.personal.get_profile()
    if profile is None:
        raise BatchError("No profile: run `careeros profile import <file>` first.")
    facts = ctx.personal.list_facts()
    items: list[Item] = []
    for jid in job_ids:
        job = ctx.jobs.get(jid)
        company = ctx.companies.get(job.company_id).name
        ref = ats_ref(job.url)
        folder = _package_folder(ctx, jid)
        if folder is None and prepare is not None:
            prepare(jid)
            folder = _package_folder(ctx, jid)
        item = Item(
            jid,
            job.title,
            company,
            job.url or "",
            ref.ats if ref else None,
            ref.apply_url if ref else None,
            str(folder) if folder else None,
            READY,
        )
        if ref is None:
            item.state = UNSUPPORTED
            item.note = (
                "This posting is on a system CareerOS can't fill (Workday, a company "
                "site, ...): use the package's apply.md to apply yourself."
            )
            items.append(item)
            continue
        if folder is None:
            item.state, item.note = NEEDS_YOU, "no application package yet"
            items.append(item)
            continue
        try:
            form = client.fetch(ref)
        except FormError as exc:
            item.state, item.note = FAILED, str(exc)
            items.append(item)
            continue
        k = Knowledge(
            profile,
            facts,
            job.title,
            company,
            list(job.countries or []),
            job.description_raw or "",
            folder,
            saved_rules(ctx),
            _skills(ctx),
        )
        answers = resolve(form.fields, k)
        item.fields = [f.as_dict() for f in form.fields]
        item.answers = [a.as_dict() for a in answers]
        _settle(item)
        items.append(item)
    batch = Batch(f"batch-{datetime.now(UTC).strftime('%Y%m%d-%H%M%S')}", _now(), items)
    save(ctx, batch)
    return batch


def refresh(ctx: AppContext, batch: Batch) -> Batch:
    """Re-answer every item from the current profile (after you added answers)."""
    profile = ctx.personal.get_profile()
    assert profile is not None
    facts = ctx.personal.list_facts()
    for item in batch.items:
        if item.state in (SUBMITTED, UNSUPPORTED, FAILED) or not item.fields:
            continue
        job = ctx.jobs.get(item.job_id)
        k = Knowledge(profile, facts, job.title, item.company, list(job.countries or []),
                      job.description_raw or "", Path(item.folder) if item.folder else None,
                      saved_rules(ctx), _skills(ctx))  # fmt: skip
        fields = [FormField.from_dict(f) for f in item.fields]
        item.answers = [a.as_dict() for a in resolve(fields, k)]
        if item.approved_hash and item.approved_hash != item.digest():
            item.approved_hash = None  # answers changed: approval no longer applies
        _settle(item)
    save(ctx, batch)
    return batch


def approve(ctx: AppContext, batch: Batch, *, skip: list[int] | None = None) -> list[Item]:
    """Approve every ready item (except ``skip``): binds the approval to its answers."""
    done = []
    for item in batch.items:
        if item.job_id in (skip or []):
            item.approved_hash, item.state = None, READY if item.state == APPROVED else item.state
            continue
        if item.state in (READY, APPROVED) and not item.missing():
            item.approved_hash = item.digest()
            item.state = APPROVED
            done.append(item)
    batch.approved_at = _now()
    save(ctx, batch)
    return done


def submitted_today(ctx: AppContext) -> int:
    today = datetime.now(UTC).date().isoformat()
    n = 0
    for p in root(ctx).glob("batch-*/batch.json"):
        for i in Batch.from_json(p.read_text(encoding="utf-8")).items:
            n += bool(i.submitted_at and i.submitted_at.startswith(today))
    return n


# --------------------------------------------------------------------------- review page

_CSS = """
body{font:14px/1.45 system-ui,sans-serif;margin:24px auto;max-width:1100px;color:#1f2328}
h1{font-size:22px} h2{font-size:17px;margin:28px 0 6px} .muted{color:#667}
table{border-collapse:collapse;width:100%;margin:6px 0 18px} td,th{border-top:1px solid #ddd;
padding:6px 8px;vertical-align:top;text-align:left} th{font-weight:600;background:#f6f8fa}
.chip{display:inline-block;padding:1px 8px;border-radius:10px;font-size:12px}
.ready,.approved{background:#dafbe1}.needs_you{background:#fff1c2}.failed{background:#ffd8d3}
.unsupported,.handed_to_you{background:#eaeef2}.submitted{background:#c8e1ff}
.need{background:#fff8d6} pre{white-space:pre-wrap;margin:0;font:inherit}
"""


def review_html(batch: Batch) -> str:
    def esc(x: object) -> str:
        return html.escape(str(x))

    counts: dict[str, int] = {}
    for i in batch.items:
        counts[i.state] = counts.get(i.state, 0) + 1
    out = [
        f"<!doctype html><meta charset=utf-8><title>{esc(batch.id)}</title><style>{_CSS}</style>",
        f"<h1>Applications to review - {esc(batch.id)}</h1>",
        "<p class=muted>"
        + " &middot; ".join(f"{v} {esc(k)}" for k, v in counts.items())
        + ". Nothing is sent until you approve, and only answers exactly as shown here.</p>",
    ]
    for i in batch.items:
        out.append(
            f"<h2>#{i.job_id} {esc(i.title)} - {esc(i.company)} "
            f"<span class='chip {esc(i.state)}'>{esc(i.state)}</span></h2>"
            f"<div class=muted>{esc(i.ats or 'other system')} &middot; "
            f"<a href='{esc(i.apply_url or i.url)}'>form</a>"
            + (f" &middot; {esc(i.note)}" if i.note else "")
            + "</div>"
        )
        if not i.answers:
            continue
        out.append("<table><tr><th>Question</th><th>Answer</th><th>From</th></tr>")
        for a in i.answer_objs():
            if a.status == "skip" and not a.required:
                continue
            value = a.display
            if a.kind == "file" and a.status == "ok":
                value = Path(str(a.value)).name
            cls = " class=need" if a.status == "needs_you" else ""
            req = " *" if a.required else ""
            out.append(
                f"<tr{cls}><td>{esc(a.label)}{req}</td><td><pre>{esc(value)}</pre></td>"
                f"<td class=muted>{esc(a.source or a.note)}</td></tr>"
            )
        out.append("</table>")
    return "\n".join(out) + "\n"


# --------------------------------------------------------------------------- answers you give


def rules_path(ctx: AppContext) -> Path:
    return root(ctx) / "saved-answers.json"


def saved_rules(ctx: AppContext) -> list[dict[str, Any]]:
    p = rules_path(ctx)
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else []


def remember(ctx: AppContext, question: str, answer: Any) -> None:
    """Save an answer for this exact question (and any question worded the same)."""
    import re

    rules = [r for r in saved_rules(ctx) if r.get("question") != question]
    words = re.sub(r"[^a-z0-9 ]", " ", question.lower()).split()
    pattern = r"\b" + r"\W+".join(map(re.escape, words)) + r"\b"
    rules.append({"question": question, "match": pattern, "answer": answer})
    root(ctx).mkdir(parents=True, exist_ok=True)
    rules_path(ctx).write_text(json.dumps(rules, indent=2), encoding="utf-8")


# --------------------------------------------------------------------------- submitting


STOP_FILE = "STOP"


def submit(
    ctx: AppContext,
    batch: Batch,
    *,
    dry_run: bool,
    runner: Callable[..., Any] | None = None,
    sleep: Callable[[float], None] | None = None,
    only: list[int] | None = None,
) -> list[tuple[Item, str]]:
    """Send the approved items (``dry_run``: fill only, never click submit)."""
    import time

    from careeros.apply import browser
    from careeros.domain.models import ApplicationStatus as S
    from careeros.tracking.lifecycle import track

    cfg = ctx.config.apply
    if not dry_run and not cfg.allow_submit:
        raise BatchError(
            "Submitting is off: set apply.allow_submit: true in config/careeros.yaml "
            "(docs/CONNECTING.md, 'Applying for you')."
        )
    runner = runner or browser.run
    sleep = sleep or time.sleep
    results: list[tuple[Item, str]] = []
    sent = submitted_today(ctx)
    first = True
    for item in batch.items:
        if only and item.job_id not in only:
            continue
        if (root(ctx) / STOP_FILE).exists():
            results.append((item, "stopped: the STOP file exists"))
            break
        if item.state != APPROVED or not item.approved_hash:
            continue
        if not item.ats or not item.apply_url:
            continue
        if item.approved_hash != item.digest():
            item.state, item.approved_hash = READY, None
            results.append((item, "answers changed since you approved: review again"))
            continue
        if item.missing():
            results.append((item, "a required question has no answer"))
            continue
        if not dry_run and sent >= cfg.max_per_day:
            results.append((item, f"daily cap reached ({cfg.max_per_day}); left for tomorrow"))
            continue
        if not first and not dry_run:
            sleep(cfg.seconds_between)
        first = False
        evidence = batch_dir(ctx, batch.id) / f"job-{item.job_id}"
        outcome = runner(
            item.ats, item.apply_url, item.answer_objs(), evidence, submit=not dry_run,
            browser_path=cfg.browser_path, headless=cfg.headless,
        )  # fmt: skip
        item.evidence = list(outcome.screenshots)
        if outcome.status == "submitted":
            item.state, item.submitted_at = SUBMITTED, _now()
            sent += 1
            app = track(ctx, item.job_id)
            assert app.id is not None
            if app.status not in (S.SUBMITTED,):
                ctx.personal.update_application_status(
                    app.id, S.SUBMITTED,
                    details={"by": "careeros", "batch": batch.id, "approved": item.approved_hash},
                )  # fmt: skip
        elif outcome.status == "filled":
            pass  # dry run: state stays approved
        else:
            item.state = HANDED_OFF if outcome.status == "handed_to_you" else FAILED
            item.note = outcome.detail
        results.append((item, outcome.detail))
        save(ctx, batch)
    save(ctx, batch)
    return results
