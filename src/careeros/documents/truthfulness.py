"""Truthfulness checker (M8, architecture section 4.2).

A document may only claim what the candidate's profile facts say. Checks, all
deterministic:

T1  every resume bullet / answer cites at least one fact id;
T2  every cited id is an active fact of the profile;
T3  every number in a candidate claim appears in a cited fact (text, metrics or dates);
T4  every technology/skill named in a candidate claim appears in a cited fact or is an
    evidenced skill of the candidate;
T5  in letters, a "candidate claim" is a first-person sentence; other sentences may
    refer to the job or employer, and their numbers must appear in the job posting, the
    verified research or a cited fact.

A violation is a reason to revise the draft, never to "fix" the facts.
"""

from __future__ import annotations

import re
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from careeros.discovery.analysis import find_skills
from careeros.profile.style import sentences

_NUM = re.compile(r"(?<![\w.])\d+(?:[.,]\d+)?(?![\w])")
_FIRST_PERSON = re.compile(r"\b(i|i'm|i've|i'd|my|me|myself|we|our)\b", re.I)


@dataclass(frozen=True)
class GroundingFact:
    id: int
    text: str
    technologies: tuple[str, ...] = ()

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> GroundingFact:
        return cls(int(d["id"]), str(d["text"]), tuple(str(t) for t in d.get("technologies", [])))


@dataclass(frozen=True)
class Violation:
    statement: str
    rule: str
    problem: str

    def __str__(self) -> str:
        return f"{self.rule}: {self.problem} in {self.statement[:80]!r}"


def _numbers(text: str) -> set[str]:
    return {n.replace(",", "") for n in _NUM.findall(text)}


def _norm(text: str) -> str:
    return " ".join(text.lower().split())


def check_claim(
    text: str,
    fact_ids: Iterable[Any],
    facts: dict[int, GroundingFact],
    skills: Iterable[str] = (),
    *,
    require_citation: bool = True,
) -> list[Violation]:
    out: list[Violation] = []
    ids: list[int] = []
    for raw in fact_ids:
        try:
            ids.append(int(raw))
        except (TypeError, ValueError):
            out.append(Violation(text, "T2", f"fact id {raw!r} is not a number"))
    if require_citation and not ids:
        return [*out, Violation(text, "T1", "cites no profile fact")]
    unknown = [i for i in ids if i not in facts]
    out += [Violation(text, "T2", f"cites unknown or retired fact {i}") for i in unknown]
    cited = [facts[i] for i in ids if i in facts]
    support = _norm(" ".join(f.text + " " + " ".join(f.technologies) for f in cited))
    support_numbers = _numbers(support)
    for n in sorted(_numbers(text) - support_numbers):
        out.append(Violation(text, "T3", f"number {n} is not in the cited facts"))
    evidenced = {s.lower() for s in skills}
    for s in find_skills(text):
        if s.lower() not in support and s.lower() not in evidenced:
            out.append(Violation(text, "T4", f"skill {s} is not in the cited facts"))
    return out


def check_bullets(
    bullets: list[Any], facts: dict[int, GroundingFact], skills: Iterable[str] = ()
) -> list[Violation]:
    """Resume bullets: ``[{"text": ..., "fact_ids": [...]}, ...]``."""
    out: list[Violation] = []
    skills = list(skills)
    for b in bullets:
        if not isinstance(b, dict) or not isinstance(b.get("text"), str):
            out.append(Violation(str(b), "T1", "bullet must be {text, fact_ids}"))
            continue
        out += check_claim(b["text"], b.get("fact_ids") or [], facts, skills)
    return out


def check_letter(
    letter: str,
    fact_ids: Iterable[Any],
    facts: dict[int, GroundingFact],
    skills: Iterable[str] = (),
    context: str = "",
    title: str = "",
) -> list[Violation]:
    """Cover letters and free-text answers (T5). ``title`` (job title and employer name)
    may be named in first-person sentences ("I am applying for the X role at Y")."""
    out: list[Violation] = []
    ids = list(fact_ids)
    skills = [*skills, *find_skills(title)]
    context_numbers = _numbers(context)
    title_numbers = _numbers(title)
    for sent in sentences(letter):
        if _FIRST_PERSON.search(sent):
            out += [
                v
                for v in check_claim(sent, ids, facts, skills, require_citation=True)
                if not (v.rule == "T3" and v.problem.split()[1] in title_numbers)
            ]
        else:
            cited = " ".join(
                facts[int(i)].text for i in ids if str(i).isdigit() and int(i) in facts
            )
            allowed = context_numbers | _numbers(cited)
            for n in sorted(_numbers(sent) - allowed):
                out.append(Violation(sent, "T5", f"number {n} is not in any held source"))
    return out
