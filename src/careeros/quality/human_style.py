"""Writing-quality check for application documents: "does this read like a specific
person wrote it for this job?" (research notes: docs/research/writing-and-screening.md).

Deterministic and explainable. It looks for the patterns that make generated text easy
to spot and that recruiters report as red flags, not for a detector score:

H1  vocabulary that surged in LLM output (Kobak et al., Science Advances 2025) and
    puffery listed by Wikipedia's "Signs of AI writing" (delve, showcase, underscore,
    testament, pivotal, tapestry, ...);
H2  stock application phrases ("I am writing to express my interest", "passionate
    about", "fast-paced environment", "I am confident that", ...);
H3  formulaic constructions: "not only ... but also", "not just X, but Y", stacked
    triplets ("X, Y, and Z" lists more than twice);
H4  em dashes (formulaic in generated text; a comma, colon or full stop reads plainer);
H5  uniform rhythm: sentence lengths that barely vary (low "burstiness");
H6  generic letters: no mention of the employer, or nothing taken from the posting;
H7  distance from the candidate's own writing style (stylometric profile, M5).

No checker can guarantee how a third-party AI detector will score a text - those tools
disagree with each other and misfire on plain, formal writing (Liang et al., 2023). The
goal is writing that is specific, true and in the candidate's own voice.
"""

from __future__ import annotations

import re
import statistics
from dataclasses import dataclass, field

from careeros.profile.style import distance, sentences, words

#: H1 - LLM-surge vocabulary and puffery (lower-case stems; matched as word prefixes).
# fmt: off
AI_VOCABULARY = (
    "delve", "showcas", "underscor", "testament", "tapestry", "pivotal", "intricate",
    "meticulous", "commendable", "realm", "landscape of", "ever-evolving", "multifaceted",
    "seamless", "synerg", "leverag", "harness", "unlock", "elevat", "foster", "embark",
    "navigat the", "spearhead", "cutting-edge", "game-chang", "groundbreaking",
    "transformative", "invaluable", "holistic", "robust and", "dynamic team", "vibrant",
    "paramount", "furthermore", "moreover", "additionally,", "in conclusion",
    "plays a vital role", "plays a crucial role", "plays a pivotal role", "key role",
    "stands as", "serves as a",
)
#: H2 - stock application phrases.
STOCK_PHRASES = (
    "i am writing to express", "i am writing to apply", "express my interest",
    "i am excited to apply", "i am thrilled", "passionate about", "my passion for",
    "fast-paced environment", "team player", "hit the ground running", "detail-oriented",
    "i am confident that", "i believe i would be a great fit", "perfect fit",
    "unique opportunity", "valuable asset", "thank you for your time and consideration",
    "look forward to the opportunity to", "align perfectly", "aligns perfectly",
    "esteemed", "honed my skills", "wealth of experience", "proven track record",
    "strong foundation in", "eager to contribute",
)
# fmt: on
_NOT_ONLY = re.compile(r"\bnot only\b.{0,80}\bbut( also)?\b|\bnot just\b[^.]{0,60},? but\b", re.I)
_TRIPLET = re.compile(r"\b\w+(?: \w+)?, \w+(?: \w+)?,? and \w+", re.I)
_EM_DASH = re.compile(r"—|\s--\s")


@dataclass(frozen=True)
class Issue:
    rule: str
    message: str
    fix: str

    def __str__(self) -> str:
        return f"{self.rule}: {self.message} ({self.fix})"


@dataclass
class StyleReport:
    score: int
    issues: list[Issue] = field(default_factory=list)
    metrics: dict[str, float] = field(default_factory=dict)

    @property
    def passed(self) -> bool:
        return self.score >= PASS_SCORE and not any(i.rule in BLOCKING for i in self.issues)

    def feedback(self, limit: int = 6) -> str:
        return "; ".join(str(i) for i in self.issues[:limit])


PASS_SCORE = 80
#: Issues that fail a draft whatever the score.
BLOCKING = frozenset({"H1", "H2", "H6"})
_WEIGHTS = {"H1": 12, "H2": 12, "H3": 8, "H4": 6, "H5": 10, "H6": 20, "H7": 10}


def _hits(text: str, needles: tuple[str, ...]) -> list[str]:
    low = " " + " ".join(text.lower().split()) + " "
    found = []
    for n in needles:
        pattern = r"(?<![a-z])" + re.escape(n)
        if re.search(pattern, low):
            found.append(n.strip())
    return found


def check_text(
    text: str,
    *,
    kind: str = "letter",
    company: str | None = None,
    posting_terms: list[str] | None = None,
    style_profile: dict[str, float] | None = None,
    max_style_distance: float = 0.45,
) -> StyleReport:
    """``kind``: ``letter`` / ``answer`` (prose: all rules) or ``bullets`` (resume lines:
    vocabulary, stock phrases and em dashes only)."""
    issues: list[Issue] = []
    metrics: dict[str, float] = {}
    vocab = _hits(text, AI_VOCABULARY)
    if vocab:
        issues.append(
            Issue(
                "H1",
                f"overused AI-associated words: {', '.join(vocab[:6])}",
                "say it plainly with an ordinary verb or a concrete detail",
            )
        )
    stock = _hits(text, STOCK_PHRASES)
    if stock:
        issues.append(
            Issue(
                "H2",
                f"stock phrases: {', '.join(stock[:5])}",
                "replace with something only you could say about this job",
            )
        )
    dashes = len(_EM_DASH.findall(text))
    metrics["em_dashes"] = dashes
    if dashes:
        issues.append(Issue("H4", f"{dashes} em dash(es)", "use a comma, colon or full stop"))
    if kind != "bullets":
        if _NOT_ONLY.search(text):
            issues.append(
                Issue("H3", "'not only/not just ... but' construction", "state the point directly")
            )
        triplets = len(_TRIPLET.findall(text))
        metrics["triplets"] = triplets
        if triplets > 2:
            issues.append(Issue("H3", f"{triplets} three-item lists", "keep one; cut the rest"))
        lengths = [len(words(s)) for s in sentences(text) if words(s)]
        if len(lengths) >= 4:
            cv = statistics.pstdev(lengths) / max(1.0, statistics.fmean(lengths))
            metrics["burstiness"] = round(cv, 3)
            if cv < 0.30:
                issues.append(
                    Issue(
                        "H5",
                        f"sentence lengths barely vary (cv {cv:.2f})",
                        "mix a few short sentences with longer ones",
                    )
                )
        if kind == "letter":
            low = text.lower()
            named = bool(company) and (company or "").lower().split(" (")[0] in low
            used = [t for t in posting_terms or [] if t and t.lower() in low]
            metrics["posting_terms_used"] = len(used)
            if not named or not used:
                what = [] if named else ["the employer's name"]
                what += [] if used else ["a detail taken from the posting"]
                issues.append(
                    Issue(
                        "H6", "generic: missing " + " and ".join(what), "show you read this posting"
                    )
                )
        if style_profile:
            d = distance(style_profile, text)
            metrics["style_distance"] = d
            if d > max_style_distance:
                issues.append(
                    Issue(
                        "H7",
                        f"style distance {d} from your own writing",
                        "write closer to your samples' sentence length and tone",
                    )
                )
    penalty = sum(_WEIGHTS[i.rule] for i in issues)
    return StyleReport(score=max(0, 100 - penalty), issues=issues, metrics=metrics)
