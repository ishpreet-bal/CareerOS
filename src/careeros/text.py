"""Small, dependency-free text utilities: tokenizing, sentences, TF-IDF, a skill vocabulary.

Everything here is deterministic and offline. It is deliberately simple; it is used to
rank and check, never to invent text.
"""

from __future__ import annotations

import html
import math
import re
from collections import Counter
from collections.abc import Iterable, Sequence

STOPWORDS = frozenset(
    [
        "a",
        "about",
        "above",
        "after",
        "again",
        "against",
        "all",
        "also",
        "am",
        "an",
        "and",
        "any",
        "are",
        "as",
        "at",
        "be",
        "because",
        "been",
        "before",
        "being",
        "below",
        "between",
        "both",
        "but",
        "by",
        "can",
        "could",
        "did",
        "do",
        "does",
        "doing",
        "down",
        "during",
        "each",
        "few",
        "for",
        "from",
        "further",
        "had",
        "has",
        "have",
        "having",
        "he",
        "her",
        "here",
        "hers",
        "herself",
        "him",
        "himself",
        "his",
        "how",
        "i",
        "if",
        "in",
        "into",
        "is",
        "it",
        "its",
        "itself",
        "just",
        "let",
        "me",
        "more",
        "most",
        "my",
        "myself",
        "no",
        "nor",
        "not",
        "now",
        "of",
        "off",
        "on",
        "once",
        "only",
        "or",
        "other",
        "our",
        "ours",
        "ourselves",
        "out",
        "over",
        "own",
        "same",
        "she",
        "should",
        "so",
        "some",
        "such",
        "than",
        "that",
        "the",
        "their",
        "theirs",
        "them",
        "themselves",
        "then",
        "there",
        "these",
        "they",
        "this",
        "those",
        "through",
        "to",
        "too",
        "under",
        "until",
        "up",
        "upon",
        "us",
        "very",
        "was",
        "we",
        "were",
        "what",
        "when",
        "where",
        "which",
        "while",
        "who",
        "whom",
        "why",
        "will",
        "with",
        "would",
        "you",
        "your",
        "yours",
        "yourself",
        "yourselves",
        "etc",
        "via",
        "per",
        "using",
        "use",
        "used",
        "within",
        "across",
        "including",
        "include",
        "includes",
        "able",
        "ability",
        "strong",
        "work",
        "working",
        "team",
        "teams",
        "role",
        "roles",
        "experience",
        "experiences",
        "year",
        "years",
        "new",
        "well",
        "must",
        "may",
        "might",
        "like",
        "make",
        "making",
        "help",
        "ensure",
        "join",
        "based",
    ]
)

#: Canonical skill name -> lowercase aliases (matched on word boundaries).
SKILLS: dict[str, tuple[str, ...]] = {
    "Python": ("python",),
    "C++": ("c++", "cpp"),
    "C": ("c programming", "embedded c", " c,", " c/"),
    "C#": ("c#",),
    "Java": ("java",),
    "JavaScript": ("javascript",),
    "TypeScript": ("typescript",),
    "Go": ("golang",),
    "Rust": ("rust",),
    "SQL": ("sql",),
    "R": ("r programming",),
    "MATLAB": ("matlab",),
    "Bash": ("bash", "shell scripting"),
    "PyTorch": ("pytorch",),
    "TensorFlow": ("tensorflow",),
    "JAX": ("jax",),
    "scikit-learn": ("scikit-learn", "sklearn"),
    "NumPy": ("numpy",),
    "pandas": ("pandas",),
    "Machine learning": ("machine learning", " ml ", "ml/"),
    "Deep learning": ("deep learning", "neural network"),
    "Computer vision": ("computer vision", "opencv", "image processing"),
    "NLP": ("nlp", "natural language processing"),
    "LLMs": ("llm", "large language model"),
    "Reinforcement learning": ("reinforcement learning",),
    "Data analysis": ("data analysis", "data analytics"),
    "Statistics": ("statistics", "statistical"),
    "Spark": ("spark", "pyspark"),
    "Docker": ("docker", "container"),
    "Kubernetes": ("kubernetes", "k8s"),
    "AWS": ("aws", "amazon web services"),
    "GCP": ("gcp", "google cloud"),
    "Azure": ("azure",),
    "Linux": ("linux",),
    "Git": ("git",),
    "CI/CD": ("ci/cd", "continuous integration"),
    "React": ("react",),
    "Node.js": ("node.js", "nodejs"),
    "REST APIs": ("rest api", "restful"),
    "Distributed systems": ("distributed systems",),
    "Embedded systems": ("embedded systems", "embedded software", "firmware"),
    "Microcontrollers": ("microcontroller", "mcu", "stm32", "arduino", "esp32"),
    "RTOS": ("rtos", "freertos", "zephyr"),
    "FPGA": ("fpga",),
    "Verilog": ("verilog", "systemverilog"),
    "VHDL": ("vhdl",),
    "PCB design": ("pcb",),
    "ROS": ("ros", "ros2"),
    "Robotics": ("robotics", "robot"),
    "Signal processing": ("signal processing", "dsp"),
    "Sensors": ("sensor",),
    "CUDA": ("cuda",),
    "Testing": ("unit test", "testing", "pytest"),
}


def html_to_text(raw: str | None) -> str:
    """Strip tags and entities from posting HTML; keep paragraph and list breaks."""
    if not raw:
        return ""
    text = html.unescape(raw)
    text = html.unescape(text)  # some boards double-escape
    text = re.sub(r"(?i)<\s*(br|/p|/li|/h[1-6]|/div)\s*/?>", "\n", text)
    text = re.sub(r"(?i)<\s*li[^>]*>", "\n- ", text)
    text = re.sub(r"<[^>]+>", " ", text)
    text = re.sub(r"[ \t\r\f\v]+", " ", text)
    text = re.sub(r"\n\s*\n+", "\n\n", text)
    return text.strip()


def tokens(text: str) -> list[str]:
    """Lowercase content words (keeps c++, c#, node.js style tokens)."""
    words = re.findall(r"[a-z][a-z0-9+#./-]*[a-z0-9+#]|[a-z]", text.lower())
    return [w for w in words if w not in STOPWORDS and len(w) > 1]


def sentences(text: str) -> list[str]:
    """Split prose into sentences (and list items)."""
    parts: list[str] = []
    for block in re.split(r"\n+", text):
        block = block.strip().lstrip("-*• ").strip()
        if not block:
            continue
        for s in re.split(r"(?<=[.!?])\s+(?=[A-Z0-9\"'(\[])", block):
            s = s.strip()
            if s:
                parts.append(s)
    return parts


def find_skills(text: str) -> list[str]:
    """Canonical skills mentioned in ``text`` (in vocabulary order)."""
    low = f" {text.lower()} "
    found = []
    for name, aliases in SKILLS.items():
        for alias in aliases:
            if alias.startswith(" ") or alias.endswith((" ", ",", "/")):
                hit = alias in low
            else:
                hit = re.search(rf"(?<![a-z0-9]){re.escape(alias)}(?![a-z0-9+#])", low) is not None
            if hit:
                found.append(name)
                break
    return found


class TfIdf:
    """TF-IDF vectors over a fixed corpus; cosine similarity between texts."""

    def __init__(self, corpus: Iterable[str]) -> None:
        docs = [set(tokens(d)) for d in corpus]
        self.n = max(1, len(docs))
        df: Counter[str] = Counter()
        for d in docs:
            df.update(d)
        self.idf = {t: math.log((1 + self.n) / (1 + c)) + 1.0 for t, c in df.items()}

    def vector(self, text: str) -> dict[str, float]:
        counts = Counter(tokens(text))
        default = math.log(1 + self.n) + 1.0
        vec = {t: (1 + math.log(c)) * self.idf.get(t, default) for t, c in counts.items()}
        norm = math.sqrt(sum(v * v for v in vec.values())) or 1.0
        return {t: v / norm for t, v in vec.items()}

    @staticmethod
    def cosine(a: dict[str, float], b: dict[str, float]) -> float:
        if len(a) > len(b):
            a, b = b, a
        return sum(v * b.get(t, 0.0) for t, v in a.items())

    def similarity(self, x: str, y: str) -> float:
        return self.cosine(self.vector(x), self.vector(y))


def top_terms(text: str, n: int = 15, exclude: Sequence[str] = ()) -> list[str]:
    skip = {e.lower() for e in exclude}
    counts = Counter(t for t in tokens(text) if t not in skip and not t.isdigit())
    return [t for t, _ in counts.most_common(n)]


def slug(text: str, limit: int = 40) -> str:
    s = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return s[:limit].strip("-") or "item"
