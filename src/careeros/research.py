"""Bounded, cached employer research (M7). Deterministic and $0.

Sources CareerOS actually holds: the company's postings, the company record, and notes the
user adds (or imports through the manual bridge, each with a source URL). Every research
fact carries its ``source_ref``; nothing is invented. A research brief is cached per
(company, topic) until it expires, so repeated research on a company costs nothing and
does not re-read anything.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import timedelta
from typing import Any

from careeros.context import AppContext
from careeros.core.clock import utc_now
from careeros.core.db import from_json, to_json
from careeros.text import sentences

TOPIC = "overview"
MAX_FACTS = 8
_ABOUT = re.compile(
    r"(?i)\b(we are|we're|our mission|our team|founded|headquartered|we build|we make"
    r"|we develop|we help|is a (leading )?(company|startup|team)|our (product|platform|customers))"
)


@dataclass
class Brief:
    company_id: int
    facts: list[dict[str, str]] = field(default_factory=list)  # {text, source_ref}
    cached: bool = False
    researched_at: str = ""
    expires_at: str = ""


def _load(ctx: AppContext, company_id: int) -> dict[str, Any] | None:
    r = ctx.db.query_one(
        "SELECT * FROM company_research WHERE company_id=? AND topic=?", (company_id, TOPIC)
    )
    return dict(r) if r is not None else None


def research(ctx: AppContext, company_id: int, *, refresh: bool = False) -> Brief:
    now = utc_now()
    row = _load(ctx, company_id)
    if row is not None and not refresh and row["expires_at"] > now.isoformat():
        return Brief(
            company_id, from_json(row["facts"], []), True, row["researched_at"], row["expires_at"]
        )
    company = ctx.companies.get(company_id)
    facts: list[dict[str, str]] = []
    seen: set[str] = set()
    # User notes first (they chose them), then about-us sentences from postings.
    for f in user_notes(ctx, company_id):
        if f["text"].lower() not in seen:
            seen.add(f["text"].lower())
            facts.append(f)
    name = company.name.lower()
    for job in ctx.db.query(
        "SELECT id, description_raw FROM jobs WHERE company_id=? ORDER BY id", (company_id,)
    ):
        for s in sentences(job["description_raw"] or ""):
            if len(facts) >= MAX_FACTS:
                break
            if not (20 < len(s) < 300):
                continue
            about = _ABOUT.search(s) or (name and name.split()[0] in s.lower() and " is " in s)
            if about and s.lower() not in seen:
                seen.add(s.lower())
                facts.append({"text": s, "source_ref": f"job:{job['id']}"})
    ttl = timedelta(days=ctx.config.search.research_ttl_days)
    researched, expires = now.isoformat(), (now + ttl).isoformat()
    with ctx.db.transaction() as c:
        c.execute(
            "INSERT INTO company_research (company_id, topic, summary, facts, sources,"
            " confidence, depth, researched_at, expires_at) VALUES (?,?,?,?,?,?,?,?,?)"
            " ON CONFLICT(company_id, topic) DO UPDATE SET summary=excluded.summary,"
            " facts=excluded.facts, sources=excluded.sources, confidence=excluded.confidence,"
            " depth=excluded.depth, researched_at=excluded.researched_at,"
            " expires_at=excluded.expires_at",
            (
                company_id,
                TOPIC,
                " ".join(f["text"] for f in facts[:2]) or None,
                to_json(facts),
                to_json(sorted({f["source_ref"] for f in facts})),
                0.8 if facts else 0.0,
                1,
                researched,
                expires,
            ),
        )
    return Brief(company_id, facts, False, researched, expires)


def user_notes(ctx: AppContext, company_id: int) -> list[dict[str, str]]:
    r = ctx.db.query_one(
        "SELECT facts FROM company_research WHERE company_id=? AND topic='user_notes'",
        (company_id,),
    )
    return list(from_json(r["facts"], [])) if r else []


def add_note(ctx: AppContext, company_id: int, text: str, source: str) -> None:
    """Record a fact the user found (with where they found it). Invalidates the brief."""
    if not source.strip():
        raise ValueError("a research note needs a source (URL or where you read it)")
    notes = user_notes(ctx, company_id)
    notes.append({"text": text.strip(), "source_ref": source.strip()})
    now = utc_now().isoformat()
    with ctx.db.transaction() as c:
        c.execute(
            "INSERT INTO company_research (company_id, topic, facts, sources, researched_at,"
            " expires_at) VALUES (?,?,?,?,?,?) ON CONFLICT(company_id, topic) DO UPDATE SET"
            " facts=excluded.facts, sources=excluded.sources, researched_at=excluded.researched_at",
            (
                company_id,
                "user_notes",
                to_json(notes),
                to_json(sorted({n["source_ref"] for n in notes})),
                now,
                "9999-12-31",
            ),
        )
        c.execute(
            "UPDATE company_research SET expires_at=? WHERE company_id=? AND topic=?",
            (now, company_id, TOPIC),
        )
