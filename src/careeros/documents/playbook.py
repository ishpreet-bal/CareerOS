"""The resume and cover-letter playbook: the rules every draft is written to and graded
against (research notes: docs/research/resume-and-letter-playbook.md).

It is used three ways, so quality stays consistent from one application to the next:

1. ``RESUME_RULES`` / ``LETTER_RULES`` are given to the model, verbatim, with every
   drafting request (the "training" of the drafting agent is this written standard);
2. ``grade_bullets`` / ``grade_letter`` check every draft deterministically; a draft that
   fails is sent back with the specific problems (and retried, then escalated);
3. ``careeros apply audit`` grades every stored package, so a regression shows up.

Nothing here invents content: the rules shape how true facts are told.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field

from careeros.discovery.analysis import find_skills
from careeros.profile.style import sentences, words

PLAYBOOK_VERSION = "playbook-v1"

RESUME_RULES = """Resume rules (one page, Jake's template, internship stage):
- Each bullet: strong action verb + what you built or changed + the tools + the result or
  scope. Past tense for finished work, present tense for current roles.
- Use a number only when the cited fact has it. Never estimate. Scope words ("production",
  "facility-wide", "end to end") are fine when the fact says so.
- One or two full lines per bullet; no bullet that ends with one or two words on a line.
- Lead each entry with the bullet that best matches the posting; owning something end to
  end beats a slice of someone else's work.
- Mirror the posting's exact terms for skills you really have. No skill you cannot defend
  in an interview; no soft-skill adjectives; no first person; no "Responsible for",
  "Worked on", "Helped", "Assisted", "Various".
- Vary the opening verbs within an entry."""

LETTER_RULES = """Cover letter rules (one full page, about 350-450 words):
- Paragraph 1: the role and company by name, who you are in one plain sentence, and why
  this kind of work; no "I am writing to express my interest".
- Paragraphs 2-3: one concrete story each from your real work, with what you built, how,
  and one specific detail or number from the facts; connect each to what this posting asks
  for, using its own terms.
- Paragraph 4: how you work, in your own words.
- Last paragraph: availability (terms you can take) and a plain, direct close.
- Name the employer at least twice. Mix short and long sentences. No em dashes, no
  "not only... but also", no stock praise, no claim the facts do not support."""

_WEAK_OPENERS = (
    "responsible", "worked", "helped", "assisted", "participated", "involved", "various",
    "tasked", "duties", "i ", "my ", "was ",
)  # fmt: skip
_VERB_HINT = re.compile(r"^[A-Z][a-z]+(ed|ing|e|s|t|d|n)?\b")


@dataclass
class Grade:
    score: int
    issues: list[str] = field(default_factory=list)
    metrics: dict[str, float] = field(default_factory=dict)

    @property
    def passed(self) -> bool:
        return self.score >= 80

    def feedback(self, limit: int = 6) -> str:
        return "; ".join(self.issues[:limit])


def grade_bullets(bullets: list[str], entries: list[list[str]] | None = None) -> Grade:
    """Resume bullets (coursework lines excluded by the caller). ``entries`` groups them by
    resume entry, for the "vary opening verbs within an entry" rule."""
    issues: list[str] = []
    penalty = 0
    openers: list[str] = []
    specifics = 0
    for b in bullets:
        text = b.strip()
        low = text.lower()
        first = low.split(" ", 1)[0] if low else ""
        openers.append(first)
        if any(low.startswith(w) for w in _WEAK_OPENERS):
            issues.append(f"weak opener: {text[:50]!r} (start with what you did)")
            penalty += 10
        elif not _VERB_HINT.match(text):
            issues.append(f"does not start with an action verb: {text[:50]!r}")
            penalty += 6
        if len(text) > 235:
            issues.append(f"over two lines ({len(text)} chars): {text[:40]!r}")
            penalty += 6
        if re.search(r"\d", text) or find_skills(text):
            specifics += 1
    if bullets and specifics / len(bullets) < 0.6:
        issues.append("fewer than 60% of bullets name a tool or a number")
        penalty += 10
    for group in entries or [bullets]:
        heads = [g.strip().split(" ", 1)[0].lower() for g in group if g.strip()]
        repeats = {h for h in heads if heads.count(h) > 1}
        if repeats:
            issues.append(f"repeated opening verb within one entry: {', '.join(sorted(repeats))}")
            penalty += 4
    return Grade(
        max(0, 100 - penalty), issues, {"specific_ratio": specifics / max(1, len(bullets))}
    )


def grade_letter(
    text: str,
    *,
    company: str,
    posting_terms: list[str],
    min_words: int = 330,
    max_words: int = 470,
) -> Grade:
    body = text.split("\n\n")
    paras = [p for p in body if len(words(p)) > 12]
    n = len(words(text))
    issues: list[str] = []
    penalty = 0
    if n < min_words:
        issues.append(f"too short for a full page ({n} words; aim for {min_words}-{max_words})")
        penalty += 25  # fails on its own: the letter must fill the page
    elif n > max_words:
        issues.append(f"too long for one page ({n} words; aim for {min_words}-{max_words})")
        penalty += 15
    if len(paras) < 4:
        issues.append(
            f"only {len(paras)} substantial paragraphs (need opening, two stories, close)"
        )
        penalty += 15
    name = company.split(" (")[0].lower()
    mentions = text.lower().count(name) if name else 0
    if mentions < 2:
        issues.append(f"names {company} {mentions} time(s); name the employer at least twice")
        penalty += 10
    used = [t for t in posting_terms if t and t.lower() in text.lower()]
    if not used:
        issues.append("uses none of the posting's own terms")
        penalty += 15
    numbers = len(re.findall(r"\b\d[\d,.+%]*\b", text))
    tools = len(find_skills(text))
    if numbers + tools < 3:
        issues.append("too few concrete details (numbers, tools)")
        penalty += 10
    starts = [s.split(" ", 1)[0].lower() for s in sentences(text)]
    if starts and starts.count("i") / len(starts) > 0.45:
        issues.append("more than 45% of sentences start with 'I'")
        penalty += 6
    if not re.search(r"\b(available|availability|start)\b", text.lower()):
        issues.append("no availability (which terms you can take)")
        penalty += 6
    return Grade(
        max(0, 100 - penalty),
        issues,
        {"words": n, "paragraphs": len(paras), "employer_mentions": mentions,
         "posting_terms": len(used), "concrete_details": numbers + tools},
    )  # fmt: skip
