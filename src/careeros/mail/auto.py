"""Automatic outreach (ADR 0010 §3): send the reviewed drafts, one follow-up, read replies.

Rules (all enforced here):
- only when ``automation.auto_send_email`` is on and autopilot is not paused;
- only after the application is submitted, and only to contacts the user recorded, with
  an email address and a source (CareerOS never looks people up or guesses addresses);
- one first message per company at a time: nobody else at that company is contacted while
  a message is waiting for a reply or a follow-up window is open;
- every [[...]] marker must be filled from what the user stated (the contact's name, the
  user's connection to them, the user's motivation) - otherwise the message is skipped;
- the final text passes the truthfulness check with zero unsupported statements;
- at most ``max_emails_per_day`` messages in 24 hours; at most one follow-up per message;
- a reply or a bounce stops everything for that contact.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path

from careeros import tracking
from careeros.apply.runner import is_paused
from careeros.context import AppContext
from careeros.core.clock import utc_now, utc_now_iso
from careeros.core.db import from_json
from careeros.documents import builder
from careeros.documents.truth import Corpus, check
from careeros.jobs import analysis as job_analysis
from careeros.mail.mailer import Mailer, MailError, build_message
from careeros.research import research

MARKER = re.compile(r"\[\[(.*?)\]\]", re.S)
_ROLE_KIND = (
    (re.compile(r"(?i)recruit|talent|university|campus|people|hr\b"), "recruiter"),
    (re.compile(r"(?i)manager|lead|director|head|engineer|scientist"), "hiring_manager"),
)


@dataclass
class SendResult:
    sent: list[str] = field(default_factory=list)
    skipped: list[str] = field(default_factory=list)
    replies: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)


def _sent_last_day(ctx: AppContext) -> int:
    since = (utc_now() - timedelta(days=1)).isoformat()
    r = ctx.db.query_one(
        "SELECT COUNT(*) AS n FROM email_log WHERE result='sent' AND sent_at>=?", (since,)
    )
    return int(r["n"]) if r else 0


def kind_for(contact: dict[str, object]) -> str:
    if contact.get("connection"):
        return "alumni"
    role = str(contact.get("role") or "")
    for pat, kind in _ROLE_KIND:
        if pat.search(role):
            return kind
    return "recruiter"


def personalize(text: str, contact: dict[str, object], motivation: str | None) -> str:
    first = str(contact.get("name") or "").split()[0] if contact.get("name") else ""

    def fill(m: re.Match[str]) -> str:
        inner = m.group(1).strip()
        if inner.upper() == "NAME" and first:
            return first
        if inner.upper().startswith("HOW YOU ARE CONNECTED") and contact.get("connection"):
            return str(contact["connection"]).rstrip(".") + "."
        if inner.upper().startswith("PERSONALIZE") and motivation:
            return motivation
        return m.group(0)

    return MARKER.sub(fill, text)


def _inputs(ctx: AppContext, app_id: int) -> builder.AppInputs:
    app = ctx.personal.get_application(app_id)
    job = ctx.jobs.get(app.job_id)
    return builder.gather(ctx, job, job_analysis.analyze(ctx, job), research(ctx, job.company_id))


def _verify(text: str, inp: builder.AppInputs, contact: dict[str, object], *also: str) -> list[str]:
    base = builder.corpus(inp)
    extra = [str(contact.get("name") or ""), str(contact.get("connection") or ""), *also]
    corp = Corpus(
        base.fact_texts,
        [*base.profile_texts, *extra],
        base.other_texts,
        [*base.names, str(contact.get("name") or "")],
    )
    rep = check(text, corp)
    problems = [f'"{u["sentence"][:80]}": {u["problem"]}' for u in rep.as_dict()["unsupported"]]
    left = MARKER.findall(text)
    if left:
        problems.append("unfilled: " + "; ".join(x[:50] for x in left))
    return problems


def _resume(ctx: AppContext, app_id: int) -> Path | None:
    r = ctx.db.query_one(
        "SELECT details FROM application_events WHERE application_id=? AND"
        " event_type='package_prepared' ORDER BY id DESC LIMIT 1",
        (app_id,),
    )
    d = from_json(r["details"], {}).get("directory") if r else None
    pdf = Path(d) / "resume.pdf" if d else None
    return pdf if pdf and pdf.is_file() else None


def _company_busy(ctx: AppContext, company_id: int) -> bool:
    """A first message to this company is still waiting (no reply, follow-up not done)."""
    r = ctx.db.query_one(
        "SELECT 1 FROM outreach o JOIN contacts c ON c.id=o.contact_id WHERE c.company_id=?"
        " AND o.status='sent' AND o.kind!='follow_up'",
        (company_id,),
    )
    return r is not None


def candidates(ctx: AppContext) -> list[tuple[int, dict[str, object], int]]:
    """(application id, contact, draft outreach id) for first messages to send."""
    out = []
    rows = ctx.db.query(
        "SELECT a.id AS app_id, j.company_id FROM applications a JOIN jobs j ON j.id=a.job_id"
        " WHERE a.status='submitted' ORDER BY a.submitted_at"
    )
    busy: set[int] = set()
    for r in rows:
        cid = int(r["company_id"])
        if cid in busy or _company_busy(ctx, cid):
            continue
        contacts = [
            dict(c)
            for c in ctx.db.query(
                "SELECT * FROM contacts WHERE company_id=? AND email IS NOT NULL AND"
                " source IS NOT NULL AND id NOT IN (SELECT contact_id FROM outreach WHERE"
                " contact_id IS NOT NULL) ORDER BY id",
                (cid,),
            )
        ]
        for c in contacts:
            draft = ctx.db.query_one(
                "SELECT id FROM outreach WHERE application_id=? AND kind=? AND status='draft'",
                (r["app_id"], kind_for(c)),
            )
            if draft is not None:
                out.append((int(r["app_id"]), c, int(draft["id"])))
                busy.add(cid)
                break
    return out


def _deliver(
    ctx: AppContext,
    mailer: Mailer,
    outreach_id: int,
    contact: dict[str, object],
    subject: str,
    body: str,
    attachments: list[Path],
    in_reply_to: str | None,
) -> str:
    profile = ctx.personal.get_profile()
    assert profile is not None
    msg = build_message(
        from_addr=profile.email or "",
        from_name=profile.full_name or "",
        to=str(contact["email"]),
        subject=subject,
        body=body,
        attachments=attachments,
        in_reply_to=in_reply_to,
    )
    now = utc_now_iso()
    try:
        mailer.send(msg)
    except MailError as exc:
        with ctx.db.transaction() as c:
            c.execute(
                "INSERT INTO email_log (outreach_id, to_address, message_id, result, error,"
                " sent_at) VALUES (?,?,?,?,?,?)",
                (outreach_id, contact["email"], msg["Message-ID"], "failed", str(exc), now),
            )
        raise
    with ctx.db.transaction() as c:
        c.execute(
            "UPDATE outreach SET subject=?, body=?, message_id=? WHERE id=?",
            (subject, body, msg["Message-ID"], outreach_id),
        )
        c.execute(
            "INSERT INTO email_log (outreach_id, to_address, message_id, result, sent_at)"
            " VALUES (?,?,?,?,?)",
            (outreach_id, contact["email"], msg["Message-ID"], "sent", now),
        )
    tracking.mark_sent(ctx, outreach_id, contact_id=int(str(contact["id"])))
    return str(msg["Message-ID"])


def run(ctx: AppContext, mailer: Mailer, *, dry_run: bool = False) -> SendResult:
    res = SendResult()
    auto = ctx.config.automation
    if not dry_run:
        if not auto.auto_send_email:
            res.skipped.append("automation.auto_send_email is off in your configuration")
            return res
        if is_paused(ctx):
            res.skipped.append("autopilot is paused")
            return res
    try:
        check_replies(ctx, mailer, res)
    except MailError as exc:
        res.errors.append(str(exc))
    budget = auto.max_emails_per_day - _sent_last_day(ctx)
    # Follow-ups first: they are owed to people already contacted.
    for row in tracking.due_follow_ups(ctx):
        if budget <= 0:
            res.skipped.append("daily email cap reached")
            break
        contact = _contact(ctx, row["contact_id"])
        if contact is None:
            continue
        inp = _inputs(ctx, int(row["application_id"]))
        e = builder.follow_up(inp, str(row["sent_at"]))
        body = personalize(e.body, contact, inp.motivation)
        problems = _verify(body, inp, contact, str(row["sent_at"])[:10])
        label = f"follow-up to {contact['name']} ({row['company']})"
        if problems:
            res.skipped.append(f"{label}: " + "; ".join(problems))
            continue
        if dry_run:
            res.sent.append(f"[dry run] {label}")
            continue
        fid = tracking.draft_follow_up(ctx, int(row["id"]))
        try:
            _deliver(ctx, mailer, fid, contact, e.subject, body, [], row.get("message_id"))
        except MailError as exc:
            res.errors.append(f"{label}: {exc}")
            continue
        res.sent.append(label)
        budget -= 1
    for app_id, contact, oid in candidates(ctx):
        if budget <= 0:
            res.skipped.append("daily email cap reached")
            break
        o = ctx.db.query_one("SELECT * FROM outreach WHERE id=?", (oid,))
        assert o is not None
        inp = _inputs(ctx, app_id)
        body = personalize(o["body"], contact, inp.motivation)
        label = f"{o['kind']} email to {contact['name']} ({inp.company.name})"
        problems = _verify(f"{o['subject']}\n\n{body}", inp, contact)
        attachments: list[Path] = []
        if "resume is attached" in body.lower():
            pdf = _resume(ctx, app_id)
            if pdf is None:
                problems.append("the email says the resume is attached but no resume.pdf exists")
            else:
                attachments.append(pdf)
        if problems:
            res.skipped.append(f"{label}: " + "; ".join(problems))
            continue
        if dry_run:
            res.sent.append(f"[dry run] {label}")
            continue
        try:
            _deliver(ctx, mailer, oid, contact, o["subject"], body, attachments, None)
        except MailError as exc:
            res.errors.append(f"{label}: {exc}")
            continue
        res.sent.append(label)
        budget -= 1
    return res


def _contact(ctx: AppContext, contact_id: object) -> dict[str, object] | None:
    if contact_id is None:
        return None
    r = ctx.db.query_one("SELECT * FROM contacts WHERE id=?", (contact_id,))
    return dict(r) if r and r["email"] else None


def check_replies(ctx: AppContext, mailer: Mailer, res: SendResult) -> None:
    rows = ctx.db.query(
        "SELECT o.id, o.sent_at, c.email, c.name FROM outreach o JOIN contacts c"
        " ON c.id=o.contact_id WHERE o.status='sent' AND c.email IS NOT NULL"
    )
    if not rows:
        return
    oldest = min(datetime.fromisoformat(r["sent_at"]) for r in rows)
    inbox = mailer.messages_since(oldest - timedelta(days=1))
    senders = {m.sender for m in inbox}
    bounced = {m.bounced_address for m in inbox if m.bounced_address}
    for r in rows:
        addr = str(r["email"]).lower()
        if addr in bounced:
            tracking.mark_outcome(ctx, int(r["id"]), "closed")
            res.replies.append(f"{r['name']}: the email bounced; marked closed")
        elif addr in senders:
            tracking.mark_outcome(ctx, int(r["id"]), "replied")
            res.replies.append(f"{r['name']} replied")
            # No follow-up after a reply.
            with ctx.db.transaction() as c:
                c.execute("DELETE FROM outreach WHERE parent_id=? AND status='draft'", (r["id"],))
