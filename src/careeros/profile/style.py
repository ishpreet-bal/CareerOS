"""Stylometric style profile (M5) and style distance (M8). Deterministic, $0.

Features: sentence-length mean/spread, word length, vocabulary richness, function-word
rates, punctuation habits, passive-voice ratio, first-person rate, contraction rate.
Distance is the mean of per-feature differences, each scaled to 0..1.
"""

from __future__ import annotations

import re
import statistics
from typing import Any

from careeros.text import sentences

FUNCTION_WORDS = (
    "the", "and", "of", "to", "a", "in", "that", "is", "for", "it", "with", "as", "on",
    "but", "this", "by", "which", "so", "also", "because", "however", "while", "my", "we",
)  # fmt: skip

#: Feature -> scale used to normalize the absolute difference into 0..1.
_SCALES: dict[str, float] = {
    "sentence_len_mean": 15.0,
    "sentence_len_sd": 10.0,
    "word_len_mean": 2.0,
    "type_token_ratio": 0.4,
    "commas_per_sentence": 2.0,
    "semicolons_per_sentence": 0.3,
    "dashes_per_sentence": 0.5,
    "exclaims_per_sentence": 0.3,
    "questions_per_sentence": 0.3,
    "passive_ratio": 0.4,
    "first_person_rate": 0.08,
    "contraction_rate": 0.04,
}


def features(text: str) -> dict[str, Any]:
    sents = [s for s in sentences(text) if re.search(r"[A-Za-z]", s)]
    words = re.findall(r"[A-Za-z']+", text)
    n_s = max(1, len(sents))
    n_w = max(1, len(words))
    lens = [len(re.findall(r"[A-Za-z']+", s)) for s in sents] or [0]
    low = [w.lower() for w in words]
    window = low[:2000]
    passive = sum(
        1
        for s in sents
        if re.search(r"\b(is|are|was|were|been|being|be)\s+(\w+ly\s+)?\w+(ed|en)\b", s.lower())
    )
    fw = {w: round(low.count(w) / n_w, 4) for w in FUNCTION_WORDS}
    return {
        "sentence_len_mean": round(statistics.fmean(lens), 3),
        "sentence_len_sd": round(statistics.pstdev(lens), 3) if len(lens) > 1 else 0.0,
        "word_len_mean": round(statistics.fmean(len(w) for w in words), 3) if words else 0.0,
        "type_token_ratio": round(len(set(window)) / max(1, len(window)), 4),
        "commas_per_sentence": round(text.count(",") / n_s, 3),
        "semicolons_per_sentence": round(text.count(";") / n_s, 3),
        "dashes_per_sentence": round(len(re.findall(r" [-\u2013\u2014] |\u2014", text)) / n_s, 3),
        "exclaims_per_sentence": round(text.count("!") / n_s, 3),
        "questions_per_sentence": round(text.count("?") / n_s, 3),
        "passive_ratio": round(passive / n_s, 3),
        "first_person_rate": round(sum(w in ("i", "me", "my", "mine") for w in low) / n_w, 4),
        "contraction_rate": round(sum("'" in w for w in words) / n_w, 4),
        "function_words": fw,
        "sentences": len(sents),
        "words": len(words),
    }


def distance(profile: dict[str, Any], text: str) -> dict[str, Any]:
    """Style distance of ``text`` from a style ``profile`` (0 = same, 1 = very different)."""
    f = features(text)
    parts: dict[str, float] = {}
    for name, scale in _SCALES.items():
        parts[name] = round(
            min(1.0, abs(float(f[name]) - float(profile.get(name, 0.0))) / scale), 3
        )
    pf = profile.get("function_words", {})
    fw_diff = sum(abs(f["function_words"][w] - float(pf.get(w, 0.0))) for w in FUNCTION_WORDS)
    parts["function_words"] = round(min(1.0, fw_diff / 0.15), 3)
    score = round(sum(parts.values()) / len(parts), 3)
    worst = sorted(parts.items(), key=lambda kv: -kv[1])[:3]
    notes = []
    if f["sentence_len_mean"] > profile.get("sentence_len_mean", 0) + 6:
        notes.append("sentences are much longer than in your samples")
    elif f["sentence_len_mean"] + 6 < profile.get("sentence_len_mean", 0):
        notes.append("sentences are much shorter than in your samples")
    if f["contraction_rate"] < 0.002 < profile.get("contraction_rate", 0):
        notes.append("your samples use contractions; this draft does not")
    if f["passive_ratio"] > profile.get("passive_ratio", 0) + 0.2:
        notes.append("more passive voice than you usually write")
    return {"distance": score, "largest_differences": dict(worst), "notes": notes}


def build_profile(texts: list[str]) -> dict[str, Any]:
    """A style profile from writing samples (features of the combined text)."""
    joined = "\n\n".join(t.strip() for t in texts if t.strip())
    return features(joined)
