"""Deterministic stylometrics (M5) and style distance (M8).

Features are cheap, explainable statistics of a text - no model, no network. A *style
profile* is the mean feature vector of the candidate's writing samples; a draft's *style
distance* is a normalized, scale-free distance from that profile (0 = identical style,
larger = further). ``DISTANCE_SCALES`` set how much variation in each feature counts as
"one unit" so no single feature dominates.
"""

from __future__ import annotations

import math
import re
from collections.abc import Iterable

#: A sentence ends at . ! ? followed by whitespace and a capital/quote/digit (so "0.87"
#: and "e.g. this" do not split).
_SENT_SPLIT = re.compile(r"(?<=[.!?])[\"')\]]*\s+(?=[A-Z0-9\"'(\[])")
_WORD_RE = re.compile(r"[A-Za-z][A-Za-z'\-]*")
FUNCTION_WORDS = (
    "the",
    "and",
    "of",
    "to",
    "a",
    "in",
    "that",
    "is",
    "for",
    "with",
    "on",
    "as",
    "but",
    "which",
    "this",
)
FIRST_PERSON = frozenset({"i", "me", "my", "mine", "myself", "we", "our", "us"})
HEDGES = frozenset({"perhaps", "maybe", "might", "somewhat", "fairly", "quite", "rather"})
INTENSIFIERS = frozenset({"very", "extremely", "really", "highly", "incredibly", "truly"})

#: One "unit" of difference per feature (rough typical spread across writers).
DISTANCE_SCALES: dict[str, float] = {
    "avg_sentence_words": 8.0,
    "sentence_words_sd": 6.0,
    "avg_word_chars": 0.8,
    "type_token_ratio": 0.15,
    "long_word_rate": 0.08,
    "first_person_rate": 0.04,
    "contraction_rate": 0.02,
    "hedge_rate": 0.01,
    "intensifier_rate": 0.01,
    "comma_per_sentence": 1.0,
    "semicolon_per_sentence": 0.2,
    "dash_per_sentence": 0.3,
    "question_rate": 0.1,
    "exclaim_rate": 0.1,
    "function_word_rate": 0.08,
}


def sentences(text: str) -> list[str]:
    return [s.strip() for s in _SENT_SPLIT.split(" ".join(text.split())) if s.strip()]


def words(text: str) -> list[str]:
    return _WORD_RE.findall(text)


def features(text: str) -> dict[str, float]:
    """Stylometric features of one text. Empty text yields all zeros."""
    sents = sentences(text)
    toks = words(text)
    n_s, n_w = max(1, len(sents)), max(1, len(toks))
    lower = [w.lower() for w in toks]
    per_sent = [len(words(s)) for s in sents] or [0]
    mean = sum(per_sent) / len(per_sent)
    sd = math.sqrt(sum((x - mean) ** 2 for x in per_sent) / len(per_sent))
    window = lower[:400]  # TTR depends on length; compare like with like
    return {
        "avg_sentence_words": round(mean, 4),
        "sentence_words_sd": round(sd, 4),
        "avg_word_chars": round(sum(len(w) for w in toks) / n_w, 4),
        "type_token_ratio": round(len(set(window)) / max(1, len(window)), 4),
        "long_word_rate": round(sum(1 for w in toks if len(w) >= 9) / n_w, 4),
        "first_person_rate": round(sum(1 for w in lower if w in FIRST_PERSON) / n_w, 4),
        "contraction_rate": round(sum(1 for w in toks if "'" in w) / n_w, 4),
        "hedge_rate": round(sum(1 for w in lower if w in HEDGES) / n_w, 4),
        "intensifier_rate": round(sum(1 for w in lower if w in INTENSIFIERS) / n_w, 4),
        "comma_per_sentence": round(text.count(",") / n_s, 4),
        "semicolon_per_sentence": round(text.count(";") / n_s, 4),
        "dash_per_sentence": round((text.count(" - ") + text.count("—")) / n_s, 4),
        "question_rate": round(sum(1 for s in sents if s.endswith("?")) / n_s, 4),
        "exclaim_rate": round(sum(1 for s in sents if s.endswith("!")) / n_s, 4),
        "function_word_rate": round(sum(1 for w in lower if w in FUNCTION_WORDS) / n_w, 4),
    }


def profile_from(texts: Iterable[str]) -> dict[str, float]:
    """Mean feature vector over writing samples (weighted equally per sample)."""
    vecs = [features(t) for t in texts if t.strip()]
    if not vecs:
        return {}
    return {k: round(sum(v[k] for v in vecs) / len(vecs), 4) for k in DISTANCE_SCALES}


def distance(profile: dict[str, float], text: str) -> float:
    """Root-mean-square of scaled feature differences between ``text`` and ``profile``.
    Roughly: < 0.25 close, 0.25-0.5 noticeable, > 0.5 a different voice."""
    if not profile:
        return 0.0
    f = features(text)
    diffs = [((f[k] - profile.get(k, f[k])) / scale) ** 2 for k, scale in DISTANCE_SCALES.items()]
    return round(math.sqrt(sum(diffs) / len(diffs)) / 2, 4)


def explain(profile: dict[str, float], text: str, top: int = 3) -> list[str]:
    """The features that differ most, as short human-readable notes."""
    f = features(text)
    scored = sorted((abs(f[k] - profile.get(k, f[k])) / s, k) for k, s in DISTANCE_SCALES.items())[
        ::-1
    ]
    out = []
    for gap, k in scored[:top]:
        if gap < 0.5:
            break
        direction = "higher" if f[k] > profile.get(k, 0.0) else "lower"
        out.append(f"{k} is {direction} than your samples ({f[k]} vs {profile.get(k)})")
    return out
