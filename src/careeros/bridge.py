"""Manual AI bridge (M4, amendment A5): $0 polishing with any chat assistant the user
already uses, with CareerOS's checks applied to whatever comes back.

``export`` writes a self-contained prompt file (facts with ids, the posting summary, the
current draft, strict rules). The user pastes it into an assistant of their choice and saves
the reply. ``import_reply`` accepts the reply only if it passes the truthfulness check
against the same sources, keeps every ``[[...]]`` marker for the user to fill, and is
within the length limits; otherwise it is rejected with the reasons. CareerOS makes no
model call and no network request here; nothing leaves the machine unless the user
copies it.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from careeros.context import AppContext
from careeros.core.clock import utc_now_iso
from careeros.core.db import from_json, to_json
from careeros.core.errors import CareerOSError
from careeros.documents import builder
from careeros.documents.truth import PLACEHOLDER, check
from careeros.domain.models import Document, DocumentKind
from careeros.jobs import analysis as job_analysis
from careeros.profile.importer import latest_style
from careeros.profile.style import distance
from careeros.research import research

BEGIN, END = "=== BEGIN REVISED TEXT ===", "=== END REVISED TEXT ==="
PURPOSES = ("cover_letter", "outreach")


class BridgeError(CareerOSError):
    pass


@dataclass
class ImportResult:
    exchange_id: int
    accepted: bool
    issues: list[str] = field(default_factory=list)
    style: dict[str, Any] | None = None
    path: Path | None = None


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _target(ctx: AppContext, app_id: int, purpose: str, outreach_id: int | None) -> tuple[str, str]:
    app = ctx.personal.get_application(app_id)
    if purpose == "cover_letter":
        if app.cover_letter_document_id is None:
            raise BridgeError("No cover letter yet: run `careeros prepare` first")
        text = ctx.personal.read_document_content(app.cover_letter_document_id).decode()
        return text, f"document:{app.cover_letter_document_id}"
    if purpose == "outreach":
        row = ctx.db.query_one(
            "SELECT * FROM outreach WHERE id=? AND application_id=?", (outreach_id, app_id)
        )
        if row is None or row["status"] != "draft":
            raise BridgeError("Pick a draft outreach message of this application (--outreach)")
        return row["body"], f"outreach:{outreach_id}"
    raise BridgeError(f"purpose must be one of {PURPOSES}")


def export(
    ctx: AppContext, app_id: int, purpose: str, *, outreach_id: int | None = None
) -> tuple[int, Path]:
    draft, target = _target(ctx, app_id, purpose, outreach_id)
    app = ctx.personal.get_application(app_id)
    job = ctx.jobs.get(app.job_id)
    inp = builder.gather(ctx, job, job_analysis.analyze(ctx, job), research(ctx, job.company_id))
    style = latest_style(ctx)
    facts = "\n".join(
        f"- F{f.id}: [{f.category.value}] {f.title}"
        f"{' @ ' + f.organization if f.organization else ''}: {f.description}"
        for f in inp.facts
    )
    posting = (job.description_raw or "")[:3000]
    style_note = ""
    if style:
        style_note = (
            f"- Match the writer's style: about {style['sentence_len_mean']:.0f} words per "
            f"sentence; {'uses' if style['contraction_rate'] > 0.005 else 'avoids'} "
            "contractions; plain, direct wording.\n"
        )
    limit = 350 if purpose == "cover_letter" else 150
    prompt = f"""# Revise this {purpose.replace("_", " ")} — rules first

You are helping a student polish a draft. Follow these rules exactly:
- Use ONLY the candidate facts listed below. Do not add employers, projects, numbers,
  dates, technologies, skills or achievements that are not in the facts.
- Do not claim the candidate has used any technology unless a fact says so (the posting
  lists what the employer wants; that is not evidence about the candidate).
- Keep every [[...]] marker exactly as written: the candidate fills those in personally.
- Do not invent reasons for interest, names of people, or details about the company
  beyond the posting text below.
- At most {limit} words.
{style_note}- Reply with ONLY the revised text between these two lines:
{BEGIN}
...revised text...
{END}

## Candidate facts
{facts}

## The job: {job.title} at {inp.company.name}
{posting}

## Current draft
{draft}
"""
    out_dir = ctx.data_dir / "bridge"
    out_dir.mkdir(parents=True, exist_ok=True)
    now = utc_now_iso()
    with ctx.db.transaction() as c:
        cur = c.execute(
            "INSERT INTO bridge_exchanges (purpose, application_id, target_ref, prompt_path,"
            " prompt_sha, created_at) VALUES (?,?,?,?,?,?)",
            (purpose, app_id, target, "", _sha(prompt), now),
        )
        ex_id = cur.lastrowid
        assert ex_id is not None
        path = out_dir / f"{ex_id:04d}-{purpose}-app{app_id}.prompt.md"
        c.execute("UPDATE bridge_exchanges SET prompt_path=? WHERE id=?", (str(path), ex_id))
    path.write_text(prompt, encoding="utf-8")
    return ex_id, path


def _extract(reply: str) -> str:
    m = re.search(re.escape(BEGIN) + r"\s*(.*?)\s*" + re.escape(END), reply, re.S)
    return (m.group(1) if m else reply).strip()


def import_reply(ctx: AppContext, exchange_id: int, reply: str) -> ImportResult:
    ex = ctx.db.query_one("SELECT * FROM bridge_exchanges WHERE id=?", (exchange_id,))
    if ex is None:
        raise BridgeError(f"Bridge exchange {exchange_id} not found")
    if ex["status"] != "exported":
        raise BridgeError(f"Bridge exchange {exchange_id} was already {ex['status']}")
    app_id = int(ex["application_id"])
    purpose = str(ex["purpose"])
    outreach_id = int(ex["target_ref"].split(":")[1]) if purpose == "outreach" else None
    draft, target = _target(ctx, app_id, purpose, outreach_id)
    if target != ex["target_ref"]:
        raise BridgeError("The draft changed since this prompt was exported; export again")
    text = _extract(reply)
    app = ctx.personal.get_application(app_id)
    job = ctx.jobs.get(app.job_id)
    inp = builder.gather(ctx, job, job_analysis.analyze(ctx, job), research(ctx, job.company_id))
    issues: list[str] = []
    rep = check(text, builder.corpus(inp))
    issues += [f'unsupported: "{i["sentence"][:90]}" — {i["problem"]}' for i in rep.issues]
    before, after = set(PLACEHOLDER.findall(draft)), set(PLACEHOLDER.findall(text))
    if before - after:
        issues.append(
            "the reply removed or filled [[...]] markers you must write yourself: "
            + "; ".join(sorted(before - after))[:300]
        )
    words = len(text.split())
    limit = 350 if purpose == "cover_letter" else 150
    if words > limit:
        issues.append(f"too long: {words} words (limit {limit})")
    if words < 20:
        issues.append("reply is empty or too short")
    style = latest_style(ctx)
    sd = distance(style, text) if style else None
    now = utc_now_iso()
    result = ImportResult(exchange_id, not issues, issues, sd)
    doc_id = None
    if result.accepted:
        if purpose == "cover_letter":
            prev = app.cover_letter_document_id
            assert prev is not None
            doc = ctx.personal.add_document(
                Document(
                    kind=DocumentKind.COVER_LETTER,
                    title=f"Cover letter — {job.title}",
                    format="md",
                    job_id=job.id,
                    parent_document_id=prev,
                    version=ctx.personal.get_document(prev).version + 1,
                ),
                text.encode("utf-8"),
            )
            doc_id = doc.id
            with ctx.db.transaction() as c:
                c.execute(
                    "UPDATE applications SET cover_letter_document_id=?, updated_at=? WHERE id=?",
                    (doc_id, now, app_id),
                )
            result.path = _package_file(ctx, app_id, "cover_letter.md")
        else:
            row = ctx.db.query_one("SELECT * FROM outreach WHERE id=?", (outreach_id,))
            assert row is not None
            with ctx.db.transaction() as c:
                c.execute(
                    "UPDATE outreach SET body=?, checks=?, updated_at=? WHERE id=?"
                    " AND status='draft'",
                    (
                        text,
                        to_json({"truth": rep.as_dict(), "style": sd, "via": "bridge"}),
                        now,
                        outreach_id,
                    ),
                )
            result.path = _package_file(ctx, app_id, f"outreach/{row['kind']}.md")
            text = f"Subject: {row['subject']}\n\n{text}"
        if result.path is not None:
            result.path.write_text(text, encoding="utf-8")
    with ctx.db.transaction() as c:
        c.execute(
            "UPDATE bridge_exchanges SET status=?, reply_sha=?, issues=?, document_id=?,"
            " imported_at=? WHERE id=? AND status='exported'",
            (
                "accepted" if result.accepted else "rejected",
                _sha(reply),
                to_json(issues),
                doc_id,
                now,
                exchange_id,
            ),
        )
    return result


def _package_file(ctx: AppContext, app_id: int, name: str) -> Path | None:
    pkg = ctx.data_dir / "packages"
    matches = sorted(pkg.glob(f"{app_id:04d}-*")) if pkg.is_dir() else []
    return matches[-1] / name if matches else None


def list_exchanges(ctx: AppContext) -> list[dict[str, Any]]:
    return [
        {**dict(r), "issues": from_json(r["issues"], [])}
        for r in ctx.db.query("SELECT * FROM bridge_exchanges ORDER BY id")
    ]
