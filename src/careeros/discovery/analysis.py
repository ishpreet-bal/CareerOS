"""Deterministic job analysis (M6): skills, degree, graduation window, work-authorization
requirements, responsibilities. Every field is extracted by rules from the posting text,
so it can be quoted back; nothing is inferred by a model here."""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from typing import Any

#: Technology vocabulary (lower-case canonical form -> display name). Extend freely.
SKILLS: dict[str, str] = {
    s.lower(): s
    for s in [
        "Python", "Java", "C", "C++", "C#", "Go", "Rust", "JavaScript", "TypeScript", "Kotlin",
        "Swift", "Scala", "R", "MATLAB", "SQL", "Bash", "Verilog", "VHDL", "Assembly",
        "PyTorch", "TensorFlow", "JAX", "Keras", "scikit-learn", "NumPy", "pandas", "Spark",
        "Hadoop", "Kafka", "Airflow", "dbt", "Hugging Face", "LangChain", "OpenCV", "ROS",
        "CUDA", "Triton", "ONNX", "LLM", "NLP", "Computer Vision", "Reinforcement Learning",
        "Deep Learning", "Machine Learning", "Statistics", "React", "Node.js", "Django",
        "Flask", "FastAPI", "Spring", "GraphQL", "REST", "gRPC", "Docker", "Kubernetes",
        "Terraform", "AWS", "GCP", "Azure", "Linux", "Git", "CI/CD", "PostgreSQL", "MySQL",
        "MongoDB", "Redis", "Elasticsearch", "FreeRTOS", "Zephyr", "RTOS", "Embedded C",
        "Microcontrollers", "ARM", "STM32", "FPGA", "PCB", "I2C", "SPI", "UART", "CAN",
        "Firmware", "Distributed Systems", "Operating Systems", "Data Structures",
        "Algorithms", "Unit Testing", "Testing",
        "Power Apps", "Power Automate", "Dataverse", "Azure SQL", "Supabase", "Prisma",
        "Drizzle", "Expo", "React Native", "Next.js", "Playwright", "Vitest", "Stripe",
        "Flask", "Raspberry Pi", "Anthropic API", "Claude API", "Excel", "Matplotlib",
        "SystemVerilog", "SQLite", "LaTeX", "GitHub Actions", "Vercel", "Clerk",
        "Tailwind CSS", "OpenAI API", "RAG", "Agents", "Tool Use",
    ]
}  # fmt: skip
_SPECIAL = {"c": r"(?<![\w+#])c(?![\w+#])", "r": r"(?<![\w])r(?![\w&])", "go": r"\bgo(?:lang)?\b"}

_PREFERRED_HDR = re.compile(
    r"(nice to have|preferred|bonus|plus|desired|good to have|would be great)", re.I
)
_REQUIRED_HDR = re.compile(
    r"(requirements|qualifications|what you.ll need|must have|you have|about you|"
    r"who you are|minimum)",
    re.I,
)
_RESP_HDR = re.compile(r"(responsibilit|what you.ll do|the role|you will|day to day)", re.I)
_MONTHS = {
    m: i
    for i, m in enumerate(
        ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"],
        start=1,
    )
}
_DATE = r"(?:(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.?\s+)?(20\d\d)"


#: Skills that are also everyday words: matched case-sensitively, in their proper form
#: ("I can extend" is not CAN bus; "Spring 2028" is a term, not the framework).
_CASED = {
    "can": r"(?<![\w])CAN(?![\w])",
    "arm": r"(?<![\w])ARM(?![\w])",
    "spring": r"(?<![\w])Spring(?![\w])(?!\s*(?:term\s*)?'?\d)",
}


def _skill_pattern(key: str) -> re.Pattern[str]:
    if key in _CASED:
        return re.compile(_CASED[key])
    if key in _SPECIAL:
        return re.compile(_SPECIAL[key], re.I)
    return re.compile(r"(?<![\w])" + re.escape(key) + r"(?![\w])", re.I)


_SKILL_RES = {k: _skill_pattern(k) for k in SKILLS}


def find_skills(text: str) -> list[str]:
    found = [SKILLS[k] for k, rx in _SKILL_RES.items() if rx.search(text)]
    # "C" alone is very noisy in prose ("Section C"): require a programming context.
    if "C" in found and not re.search(r"\b(c/c\+\+|c,|c and|in c\b|c programming)", text, re.I):
        found.remove("C")
    if "R" in found and not re.search(r"\b(r programming|in r\b|r,|r/|, r\b)", text, re.I):
        found.remove("R")
    return sorted(set(found))


def sections(text: str) -> list[tuple[str, list[str]]]:
    """Split text into (heading, lines). A heading is a short line ending with ':', or a
    short line naming a known section ("Requirements", "Nice to have", ...)."""
    out: list[tuple[str, list[str]]] = [("", [])]
    for raw in text.splitlines():
        line = raw.strip().lstrip("-*\u2022\u00b7 ").strip()
        if not line:
            continue
        words = len(line.split())
        known = any(rx.match(line) for rx in (_PREFERRED_HDR, _REQUIRED_HDR, _RESP_HDR))
        if (words <= 7 and line.endswith(":")) or (words <= 5 and known and line[-1:] not in ".!?"):
            out.append((line.rstrip(":"), []))
        else:
            out[-1][1].append(line)
    return out


def _ym(month: str | None, year: str, *, end: bool) -> str:
    m = _MONTHS.get((month or "")[:3].lower(), 12 if end else 1)
    return f"{year}-{m:02d}"


def graduation_window(text: str) -> str | None:
    """'YYYY-MM..YYYY-MM' when the posting states a graduation window, else None."""
    low = text.lower()
    rng = re.search(
        r"graduat\w*[^.\n]{0,60}?between\s+" + _DATE + r"\s+(?:and|-|to)\s+" + _DATE, low
    )
    if rng:
        start = _ym(rng.group(1), rng.group(2), end=False)
        return f"{start}..{_ym(rng.group(3), rng.group(4), end=True)}"
    single = re.search(r"graduat\w*[^.\n]{0,40}?\b(?:in|by|of|date of)\s+" + _DATE, low)
    if single:
        start = _ym(single.group(1), single.group(2), end=False)
        if single.group(1):
            return f"{start}..{start}"
        return f"{single.group(2)}-01..{single.group(2)}-12"
    cls = re.search(r"class of (20\d\d)", low)
    if cls:
        return f"{cls.group(1)}-01..{cls.group(1)}-12"
    return None


def degree_requirement(text: str, title: str = "") -> str | None:
    """Lowest degree level the posting accepts (bachelor < master < phd), or None."""
    listed = re.search(r"Degrees: ([^.\n]+)\.", text)  # SimplifyJobs listing data
    if listed:
        got = listed.group(1).lower()
        if "bachelor" in got or "associate" in got:
            return "bachelor"
        if "master" in got or "mba" in got:
            return "master"
        if "phd" in got:
            return "phd"
    if re.search(r"(?<![a-z])ph\.?d(?![a-z])", title.lower()):
        return "phd"
    low = text.lower()
    if re.search(r"\b(ph\.?d|doctora)", low) and re.search(
        r"(pursuing|enrolled).{0,30}ph\.?d", low
    ):
        return "phd"
    if re.search(
        r"(pursuing|enrolled in|currently).{0,40}(master|m\.?sc|m\.s\.)", low
    ) and not re.search(r"bachelor|undergrad", low):
        return "master"
    if re.search(r"bachelor|undergrad|b\.?sc|b\.s\.|b\.eng|degree in|pursuing a degree", low):
        return "bachelor"
    return None


def work_auth_requirements(text: str) -> dict[str, Any]:
    low = " ".join(text.lower().split())
    countries: set[str] = set()
    for m in re.finditer(
        r"(authori[sz]ed|eligib\w+|legal right) to work in (the )?([a-z. ]{2,20})", low
    ):
        place = m.group(3)
        if "canada" in place:
            countries.add("CA")
        if re.search(r"\b(us|u\.s|united states|usa)\b", place):
            countries.add("US")
    sponsorship = "unknown"
    if re.search(
        r"(not|unable to|cannot|can't|won't|will not|do not|does not)\s+(provide |offer )?"
        r"(visa )?sponsor|without (the need for )?(visa )?sponsorship|no (visa )?sponsorship",
        low,
    ):
        sponsorship = "not_available"
    elif re.search(r"(visa )?sponsorship (is )?(available|provided|offered)|will sponsor", low):
        sponsorship = "available"
    citizenship = bool(
        re.search(r"(must|required to) be an? (us |u\.s\. |canadian )?citizen", low)
        or "security clearance" in low
        or "itar" in low
    )
    return {
        "requires_authorization_in": sorted(countries),
        "sponsorship": sponsorship,
        "citizenship_required": citizenship,
    }


@dataclass
class JobAnalysis:
    required_skills: list[str] = field(default_factory=list)
    preferred_skills: list[str] = field(default_factory=list)
    keywords: list[str] = field(default_factory=list)
    degree_requirements: str | None = None
    graduation_window: str | None = None
    work_auth_requirements: dict[str, Any] = field(default_factory=dict)
    responsibilities: list[str] = field(default_factory=list)
    seniority: str | None = None
    method: str = "deterministic"

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


def analyze(title: str, text: str) -> JobAnalysis:
    required: set[str] = set()
    preferred: set[str] = set()
    responsibilities: list[str] = []
    for heading, lines in sections(text):
        body = "\n".join(lines)
        if _PREFERRED_HDR.search(heading):
            preferred.update(find_skills(body))
        elif _REQUIRED_HDR.search(heading):
            required.update(find_skills(body))
        elif _RESP_HDR.search(heading):
            responsibilities.extend(lines[:10])
        for line in lines:  # inline "Nice to have: X" sentences
            if _PREFERRED_HDR.search(line[:40]):
                preferred.update(find_skills(line))
    all_skills = set(find_skills(title + "\n" + text))
    if not required:
        required = all_skills - preferred
    preferred -= required
    seniority = "intern" if re.search(r"intern|co-?op|student", title, re.I) else None
    if seniority is None and re.search(r"\b(senior|staff|principal|lead)\b", title, re.I):
        seniority = "senior"
    from careeros.workers.generic import ExtractKeywordsWorker  # local: avoid import cycle

    kw = ExtractKeywordsWorker.keywords(title + " " + text, 12)
    return JobAnalysis(
        required_skills=sorted(required),
        preferred_skills=sorted(preferred),
        keywords=kw,
        degree_requirements=degree_requirement(text, title),
        graduation_window=graduation_window(text),
        work_auth_requirements=work_auth_requirements(text),
        responsibilities=responsibilities,
        seniority=seniority,
    )
