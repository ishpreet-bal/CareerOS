"""The answer bank: questions application forms ask, and the user's own answers.

A question CareerOS cannot answer from the profile is recorded as *pending*. The user
answers it once (`careeros answers set`) and every later form asking the same question
reuses that answer. Matching is deliberately strict - the same question after
normalization, or a near-identical wording - because a wrong answer is worse than asking.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from careeros.context import AppContext
from careeros.core.clock import utc_now_iso
from careeros.core.db import from_json, to_json
from careeros.text import STOPWORDS

_NOISE = re.compile(r"[*\u2731?:.()\[\]\"'\u2019\u201c\u201d]+")
#: Answer-bank key for "why do you want to work here" written for one company.
MOTIVATION_QUESTION = "Why do you want to work at this company?"
#: Token overlap needed to reuse an answer for a differently worded question.
NEAR_MATCH = 0.85


def normalize(question: str) -> str:
    q = _NOISE.sub(" ", question.lower())
    q = re.sub(r"\(?\brequired\b\)?", " ", q)
    return re.sub(r"\s+", " ", q).strip()


def _tokens(key: str) -> set[str]:
    return {t for t in re.findall(r"[a-z0-9]+", key) if t not in STOPWORDS}


def similarity(a: str, b: str) -> float:
    ta, tb = _tokens(normalize(a)), _tokens(normalize(b))
    if not ta or not tb:
        return 0.0
    return len(ta & tb) / len(ta | tb)


@dataclass
class BankAnswer:
    id: int
    question: str
    answer: str | None
    scope: str
    source: str
    options: list[str]
    seen_count: int


def _row(r: object) -> BankAnswer:
    d = dict(r)  # type: ignore[call-overload]
    return BankAnswer(
        int(d["id"]),
        d["question"],
        d["answer"],
        d["scope"],
        d["source"],
        list(from_json(d["options"], [])),
        int(d["seen_count"]),
    )


def set_answer(
    ctx: AppContext,
    question: str,
    answer: str,
    *,
    scope: str = "*",
    source: str = "user",
) -> int:
    key = normalize(question)
    now = utc_now_iso()
    with ctx.db.transaction() as c:
        c.execute(
            "INSERT INTO answer_bank (question_key, question, answer, scope, source, created_at,"
            " updated_at) VALUES (?,?,?,?,?,?,?) ON CONFLICT (question_key, scope) DO UPDATE"
            " SET answer=excluded.answer, source=excluded.source, updated_at=excluded.updated_at",
            (key, question.strip(), answer, scope, source, now, now),
        )
        row = c.execute(
            "SELECT id FROM answer_bank WHERE question_key=? AND scope=?", (key, scope)
        ).fetchone()
    return int(row["id"])


def answer_by_id(ctx: AppContext, bank_id: int, answer: str) -> None:
    with ctx.db.transaction() as c:
        cur = c.execute(
            "UPDATE answer_bank SET answer=?, source='user', updated_at=? WHERE id=?",
            (answer, utc_now_iso(), bank_id),
        )
    if cur.rowcount == 0:
        raise KeyError(f"No question {bank_id} in the answer bank")


def lookup(ctx: AppContext, question: str, *, company_id: int | None = None) -> BankAnswer | None:
    """The user's answer to ``question`` (company-specific first), or None."""
    key = normalize(question)
    scopes = ([f"company:{company_id}"] if company_id else []) + ["*"]
    for scope in scopes:
        r = ctx.db.query_one(
            "SELECT * FROM answer_bank WHERE question_key=? AND scope=? AND answer IS NOT NULL",
            (key, scope),
        )
        if r is not None:
            return _row(r)
    best: tuple[float, BankAnswer] | None = None
    for r in ctx.db.query("SELECT * FROM answer_bank WHERE answer IS NOT NULL"):
        if r["scope"] not in scopes:
            continue
        s = similarity(question, r["question"])
        if s >= NEAR_MATCH and (best is None or s > best[0]):
            best = (s, _row(r))
    return best[1] if best else None


def record_pending(
    ctx: AppContext,
    question: str,
    *,
    options: list[str] | None = None,
    job_id: int | None = None,
) -> int:
    """Remember a question the user must answer (idempotent; counts how often it is seen)."""
    key = normalize(question)
    now = utc_now_iso()
    with ctx.db.transaction() as c:
        existing = c.execute(
            "SELECT id FROM answer_bank WHERE question_key=? AND scope='*'", (key,)
        ).fetchone()
        if existing is not None:
            c.execute(
                "UPDATE answer_bank SET seen_count=seen_count+1, updated_at=? WHERE id=?",
                (now, existing["id"]),
            )
            return int(existing["id"])
        cur = c.execute(
            "INSERT INTO answer_bank (question_key, question, answer, scope, source, options,"
            " first_job_id, created_at, updated_at) VALUES (?,?,NULL,'*','pending',?,?,?,?)",
            (key, question.strip(), to_json(options or []), job_id, now, now),
        )
    assert cur.lastrowid is not None
    return cur.lastrowid


def pending(ctx: AppContext) -> list[BankAnswer]:
    return [
        _row(r)
        for r in ctx.db.query(
            "SELECT * FROM answer_bank WHERE answer IS NULL ORDER BY seen_count DESC, id"
        )
    ]


def all_answers(ctx: AppContext) -> list[BankAnswer]:
    return [_row(r) for r in ctx.db.query("SELECT * FROM answer_bank ORDER BY id")]
