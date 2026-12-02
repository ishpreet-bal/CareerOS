"""ATS keyword coverage (research notes: docs/research/writing-and-screening.md).

Applicant tracking systems first parse the resume (single-column text parses best), then
match the posting's terms - exactly or semantically depending on the system - and
recruiters search them. What helps: the posting's own words for skills you really have,
in both the skills line and the bullets that prove them. What does not: stuffing terms
you cannot back up (semantic matchers ignore it; interviewers do not).

``coverage`` sorts every posting term into:
  * ``matched``   - in the document already;
  * ``addable``   - not in the document, but backed by a profile fact or an evidenced
                    skill: the tailoring step should surface it;
  * ``gaps``      - not backed by anything you have: never claimed, reported to you.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from careeros.discovery.analysis import find_skills
from careeros.domain.models import ProfileFact, Skill

_ALIASES = {
    "javascript": ("js",),
    "typescript": ("ts",),
    "postgresql": ("postgres",),
    "c++": ("cpp",),
    "c#": ("csharp", ".net"),
    "machine learning": ("ml",),
    "llm": ("large language model", "large language models", "llms"),
}


def _present(term: str, text: str) -> bool:
    low = text.lower()
    for t in (term.lower(), *_ALIASES.get(term.lower(), ())):
        if re.search(r"(?<![\w+#])" + re.escape(t) + r"(?![\w+#])", low):
            return True
    return False


@dataclass
class Coverage:
    terms: list[str]
    matched: list[str] = field(default_factory=list)
    addable: list[str] = field(default_factory=list)
    gaps: list[str] = field(default_factory=list)

    @property
    def ratio(self) -> float:
        return len(self.matched) / len(self.terms) if self.terms else 1.0

    def lines(self) -> list[str]:
        return [
            f"Keyword coverage: {len(self.matched)}/{len(self.terms)} ({self.ratio:.0%})",
            "  in the document: " + (", ".join(self.matched) or "-"),
            "  you have but the document does not show: " + (", ".join(self.addable) or "-"),
            "  not backed by your profile (never claimed): " + (", ".join(self.gaps) or "-"),
        ]


def posting_terms(analysis: dict[str, Any], title: str) -> list[str]:
    """Required and preferred skills, plus skills named in the title, de-duplicated."""
    out: list[str] = []
    for t in [*analysis.get("required_skills", []), *analysis.get("preferred_skills", []),
              *find_skills(title)]:  # fmt: skip
        if t not in out:
            out.append(t)
    return out


def evidence_text(facts: list[ProfileFact], skills: list[Skill]) -> str:
    parts = [f"{f.title} {f.description} {' '.join(f.technologies)}" for f in facts]
    parts += [s.name for s in skills if s.evidence_fact_ids]
    return "\n".join(parts)


def coverage(
    terms: list[str], document: str, facts: list[ProfileFact], skills: list[Skill]
) -> Coverage:
    backing = evidence_text(facts, skills)
    cov = Coverage(terms=list(terms))
    for t in terms:
        if _present(t, document):
            cov.matched.append(t)
        elif _present(t, backing):
            cov.addable.append(t)
        else:
            cov.gaps.append(t)
    return cov
