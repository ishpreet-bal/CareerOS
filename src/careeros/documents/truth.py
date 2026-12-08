"""Truthfulness checker (M8, architecture §4.2). Deterministic, $0.

A draft passes only if every checkable statement is backed by what CareerOS holds:

* numbers (including years and percentages) must appear in the allowed sources;
* named technologies/skills and other proper nouns must appear in the allowed sources;
* first-person accomplishment sentences ("I built ...") must closely match a profile fact.

Allowed sources: the candidate's profile facts and profile fields, the posting, cited
research facts, and the fixed wording of CareerOS's own templates. ``[[...]]`` markers are
places the user must fill in; they are reported, never treated as claims.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from careeros.text import STOPWORDS, find_skills, sentences

PLACEHOLDER = re.compile(r"\[\[[^\]]+\]\]")
_WORD_NUMBER = re.compile(
    r"(?i)\b(two|three|four|five|six|seven|eight|nine|ten|eleven|twelve|fifteen|twenty"
    r"|thirty|fifty|hundred|thousand|million|dozens?|several|multiple)\s+"
    r"(years?|months?|weeks?|people|engineers|students|members|users|customers|projects"
    r"|teams?|companies|clients|times|x)\b"
)
_NUMBER = re.compile(r"(?<![\w.])\d+(?:[.,]\d+)?%?(?![\w])")
_CAP = re.compile(r"\b([A-Z][a-zA-Z0-9+#.&-]*(?:\s+[A-Z][a-zA-Z0-9+#.&-]*)*)")
_ACCOMPLISH = re.compile(
    r"(?i)\b(I|we)\s+(have\s+)?(built|developed|led|designed|created|implemented|trained|wrote"
    r"|deployed|managed|won|published|improved|reduced|increased|achieved|optimized"
    r"|optimised|launched|shipped|automated|engineered|architected|analyzed|analysed"
    r"|researched|taught|mentored|organized|organised|founded|programmed|integrated"
    r"|tested|prototyped|modeled|modelled|maintained|contributed|collaborated|worked)\b"
)
_FIRST_PERSON = re.compile(r"(?i)\b(i|i'm|i've|i'd|my|me|mine)\b")
#: Capitalized words CareerOS's templates use, and other words that are never claims.
SAFE_WORDS = frozenset(
    [
        "I",
        "I'm",
        "I've",
        "I'd",
        "Dear",
        "Hi",
        "Hello",
        "Hiring",
        "Team",
        "Manager",
        "Thank",
        "Thanks",
        "Best",
        "Regards",
        "Sincerely",
        "Kind",
        "Warm",
        "Would",
        "Could",
        "My",
        "The",
        "This",
        "That",
        "In",
        "At",
        "As",
        "On",
        "For",
        "With",
        "From",
        "To",
        "Subject",
        "Re",
        "Resume",
        "Cover",
        "Letter",
        "Education",
        "Experience",
        "Projects",
        "Skills",
        "Awards",
        "Activities",
        "Publications",
        "Technologies",
        "Present",
        "Monday",
        "Tuesday",
        "Wednesday",
        "Thursday",
        "Friday",
        "Saturday",
        "Sunday",
        "January",
        "February",
        "March",
        "April",
        "May",
        "June",
        "July",
        "August",
        "September",
        "October",
        "November",
        "December",
        "Jan",
        "Feb",
        "Mar",
        "Apr",
        "Jun",
        "Jul",
        "Aug",
        "Sep",
        "Sept",
        "Oct",
        "Nov",
        "Dec",
        "Summer",
        "Fall",
        "Winter",
        "Spring",
        "Autumn",
        "Yes",
        "No",
        "Not",
        "Also",
        "Currently",
        "Thank-you",
        "LinkedIn",
        "Looking",
        "Please",
        "Following",
        "Since",
        "While",
        "Recently",
        "Earlier",
        "Over",
        "During",
        "Before",
        "After",
        "Thanks,",
        "Best,",
        "Regards,",
        "Sincerely,",
        "Email",
        "Phone",
        "Links",
        "Location",
        "Answer",
        "Question",
        "Notes",
        "Why",
        "Tell",
        "Are",
        "Will",
        "What",
        "Expected",
        "Available",
        "Describe",
        "Graduation",
        "Start",
        "Term",
        "Q",
        "A",
        "Internship",
        "Intern",
        "Co-op",
        "Co-Op",
        "Role",
        "Position",
        "Application",
    ]
)


@dataclass
class TruthReport:
    supported_sentences: int = 0
    issues: list[dict[str, str]] = field(default_factory=list)
    placeholders: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.issues

    def as_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "supported_sentences": self.supported_sentences,
            "unsupported": self.issues,
            "placeholders_to_fill": self.placeholders,
        }


@dataclass
class Corpus:
    """Everything a draft is allowed to state."""

    fact_texts: dict[int, str]
    #: The candidate's own profile fields and skills (with the facts: "about me").
    profile_texts: list[str]
    #: Posting, company, cited research: may be named, never claimed as the candidate's.
    other_texts: list[str]
    #: Role titles and organisation names: they name things, they are not claims.
    names: list[str] = field(default_factory=list)

    def __post_init__(self) -> None:
        mine = [*self.fact_texts.values(), *self.profile_texts]
        self._mine = " \n ".join(mine).lower()
        self._blob = " \n ".join([*mine, *self.other_texts]).lower()
        self._fact_tokens = {fid: _content(t) for fid, t in self.fact_texts.items()}

    def contains(self, phrase: str, *, mine_only: bool = False) -> bool:
        p = phrase.lower().strip(" .,;:")
        if not p:
            return True
        blob = self._mine if mine_only else self._blob
        if re.search(rf"(?<![a-z0-9]){re.escape(p)}(?![a-z0-9])", blob):
            return True
        # Multi-word names: every word must be present.
        words = [w for w in re.split(r"\s+", p) if w]
        return len(words) > 1 and all(self.contains(w, mine_only=mine_only) for w in words)

    def best_fact(self, sentence: str) -> tuple[int | None, float]:
        toks = _content(sentence)
        if not toks:
            return None, 1.0
        best: tuple[int | None, float] = (None, 0.0)
        for fid, ft in self._fact_tokens.items():
            if not ft:
                continue
            overlap = len(toks & ft) / len(toks)
            if overlap > best[1]:
                best = (fid, overlap)
        return best


def _content(text: str) -> set[str]:
    words = re.findall(r"[a-z0-9][a-z0-9+#.-]*", text.lower())
    return {
        w.rstrip(".")
        for w in words
        if w not in STOPWORDS
        and w not in {"i", "my", "me", "at", "as", "role", "position", "team", "the"}
        and len(w) > 1
    }


def check(text: str, corpus: Corpus, *, accomplishment_threshold: float = 0.6) -> TruthReport:
    report = TruthReport(placeholders=PLACEHOLDER.findall(text))
    body = PLACEHOLDER.sub(" ", text)
    for raw in sentences(body):
        s = raw.strip()
        if not s or s.startswith("#") or s.startswith("<!--"):
            continue
        s_clean = re.sub(r"[*_`>]", "", s)
        problems: list[str] = []
        claims = s_clean
        for name in sorted(corpus.names, key=len, reverse=True):
            if name:
                claims = re.sub(re.escape(name), " ", claims, flags=re.I)
        # A first-person sentence speaks about the candidate: its numbers and skills must
        # come from the candidate's own facts, not from the posting.
        mine = bool(_FIRST_PERSON.search(s_clean))
        where = "your facts" if mine else "your facts or the posting"
        for n in _NUMBER.findall(claims):
            if not corpus.contains(n, mine_only=mine) and not corpus.contains(
                n.rstrip("%"), mine_only=mine
            ):
                problems.append(f"number '{n}' is not in {where}")
        for m in _WORD_NUMBER.finditer(claims):
            if not corpus.contains(m.group(0), mine_only=mine):
                problems.append(f"quantity '{m.group(0)}' is not in {where}")
        for skill in find_skills(claims):
            if not corpus.contains(skill, mine_only=mine) and not any(
                corpus.contains(a.strip(" ,/"), mine_only=mine) for a in _aliases(skill)
            ):
                problems.append(f"skill '{skill}' is not in {where}")
        for m in _CAP.finditer(s_clean):
            name = m.group(1).strip(" .,;:")
            first = m.start() == 0 or s_clean[: m.start()].rstrip().endswith((":", "-", "—"))
            words = [w for w in name.split() if w not in SAFE_WORDS]
            if not words:
                continue
            if first and len(name.split()) == 1:
                continue  # sentence-initial capital
            phrase = " ".join(words)
            if not corpus.contains(phrase):
                problems.append(f"name '{phrase}' is not in your facts, the posting or research")
        if _ACCOMPLISH.search(s_clean):
            _, overlap = corpus.best_fact(s_clean)
            if overlap < accomplishment_threshold:
                problems.append(
                    "accomplishment does not match any profile fact closely "
                    f"(best overlap {overlap:.0%})"
                )
        if problems:
            report.issues.append({"sentence": s, "problem": "; ".join(dict.fromkeys(problems))})
        else:
            report.supported_sentences += 1
    return report


def _aliases(skill: str) -> tuple[str, ...]:
    from careeros.text import SKILLS

    return SKILLS.get(skill, ())
