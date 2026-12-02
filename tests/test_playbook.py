"""The resume/cover-letter playbook: deterministic grading, the rules given to the model,
full-page letters, the letter PDF, and ``careeros apply audit``."""

from __future__ import annotations

from pathlib import Path

import pytest

from careeros.documents import jake
from careeros.documents.playbook import (
    LETTER_RULES,
    RESUME_RULES,
    grade_bullets,
    grade_letter,
)
from careeros.documents.workers import CoverLetterWorker, ResumeTailorWorker
from careeros.domain.models import CandidateProfile
from careeros.llm.contracts import OutputSchema
from careeros.workers.base import OutputValidationError, StepContext

GOOD_BULLETS = [
    "Built a Power Apps quality system on Dataverse used across the plant floor",
    "Automated weekly scrap reports with Python and Power Automate, replacing a manual export",
    "Designed an Azure SQL schema for 12 production lines",
]

STORY_A = (
    "At Magna, I built the quality-tracking apps that operators use on the plant floor, in "
    "Power Apps on top of Dataverse. The old process was paper forms typed into Excel at the "
    "end of each shift, so problems showed up a day late. I moved the forms onto tablets, "
    "wrote the Power Automate flows that route a failed check to the right supervisor, and "
    "kept the data in one place so the weekly reports build themselves."
)
STORY_B = (
    "For a microprocessors course, I programmed a TI MSP432 in embedded C to sweep a "
    "time-of-flight sensor through 360 degrees and stream readings over UART to Python, "
    "where they become 3D point clouds. Keeping the motor and the sensor in step took more "
    "care than the math did, because a reading taken while the motor is still moving lands "
    "at the wrong angle and quietly ruins the scan."
)


def full_letter(company: str = "Northwind") -> str:
    return "\n\n".join(
        [
            f"Dear {company} hiring team,",
            f"I'm applying for the Automation Engineering Intern role at {company}. I study "
            "Computer Engineering at McMaster University. Most of what I build starts with "
            "someone doing the same manual task every day and ends with software that does "
            "it for them.",
            STORY_A,
            STORY_B,
            "At a 36-hour hackathon, my team built a wearable on a Raspberry Pi that buzzes "
            "when it detects a gait freeze. I wrote the detection loop and the Flask backend "
            "that pushes each event to the phone app, and spent most of the night tuning one "
            "threshold so standing still would not count as a freeze.",
            "What I like most is the part after the demo, when people start using the tool "
            "and the real problems show up. Fixing those is where the work gets good. "
            "Clear notes matter to me too, so the next person can pick the work up without "
            "having to ask me where everything lives or why it was built that way.",
            "I'm available for internship and co-op terms from Summer 2027 through Winter "
            f"2029. I'd be glad to talk about how I could help the team at {company}. My "
            "resume has the details.",
            "Thanks for reading,\nTest Person",
        ]
    )


def test_grade_bullets_flags_weak_and_repeated_openers() -> None:
    assert grade_bullets(GOOD_BULLETS).passed
    weak = grade_bullets(["Responsible for various reports", "Helped the team with tasks"])
    assert not weak.passed
    assert any("weak opener" in i for i in weak.issues)
    assert any("tool or a number" in i for i in weak.issues)
    # Same opener in one entry is flagged; across entries it is fine.
    same = ["Built a Python tool for reports", "Built a React dashboard for operators"]
    assert any("repeated" in i for i in grade_bullets(same).issues)
    assert not any("repeated" in i for i in grade_bullets(same, [same[:1], same[1:]]).issues)
    assert any("over two lines" in i for i in grade_bullets(["Built " + "x " * 130]).issues)


def test_grade_letter_needs_a_full_page_with_stories_and_availability() -> None:
    good = grade_letter(full_letter(), company="Northwind", posting_terms=["Automation"])
    assert good.passed, good.issues
    assert 330 <= good.metrics["words"] <= 470 and good.metrics["paragraphs"] >= 4
    short = grade_letter(
        "Dear team,\n\nI'm applying for the role. I like software.\n\nThanks,\nTest",
        company="Northwind",
        posting_terms=["Automation"],
    )
    assert not short.passed
    text = " ".join(short.issues)
    assert "too short" in text and "availability" in text and "posting's own terms" in text
    long = grade_letter(
        full_letter() + "\n\n" + STORY_A + " " + STORY_B,
        company="Northwind",
        posting_terms=["Automation"],
    )
    assert any("too long" in i for i in long.issues)


def _step(task: str, params: dict[str, object]) -> StepContext:
    return StepContext(
        step_id=task,
        task_type=task,
        title=task,
        instructions="",
        params=params,
        deps={},
        output_schema=OutputSchema(),
    )


def test_model_prompts_carry_the_playbook() -> None:
    params = {"job_title": "Automation Intern", "company": "Northwind", "facts": []}
    letter_prompt = CoverLetterWorker().build_request(_step("draft_cover_letter", params)).prompt
    resume_prompt = ResumeTailorWorker().build_request(_step("tailor_resume", params)).prompt
    assert LETTER_RULES in letter_prompt and RESUME_RULES not in letter_prompt
    assert RESUME_RULES in resume_prompt and LETTER_RULES not in resume_prompt


def test_cover_letter_worker_rejects_a_short_draft() -> None:
    worker = CoverLetterWorker()
    step = _step(
        "draft_cover_letter",
        {"job_title": "Automation Intern", "company": "Northwind", "facts": [], "skills": []},
    )
    short = "Dear Northwind hiring team,\n\nI'm applying for the Automation Intern role.\n"
    with pytest.raises(OutputValidationError):
        worker.parse(step, {"output": {"letter": short, "fact_ids": []}, "confidence": 0.9})


def test_letter_pdf_fits_one_page(tmp_path: Path) -> None:
    if not jake.pdflatex_available():
        pytest.skip("pdflatex not installed")
    profile = CandidateProfile(
        full_name="Test Person", email="t@example.com", links=["https://example.com"]
    )
    pages = jake.letter_pdf(profile, full_letter(), "December 2, 2026", tmp_path / "l.pdf")
    assert pages == 1


def test_availability_names_the_posting_term() -> None:
    from careeros.documents.builder import availability_sentence, posting_terms_named

    p = CandidateProfile(
        full_name="T", preferences={"terms": ["Summer 2027", "Fall 2027", "Winter 2028"]}
    )
    assert posting_terms_named("Intern - Summer 2027 (Fall '27 ok)") == [
        "Summer 2027",
        "Fall 2027",
    ]
    one = availability_sentence(p, "Software Intern, Summer 2027")
    assert "Summer 2027 term" in one and "extend into Fall 2027" in one
    assert "Winter 2028" not in availability_sentence(p, "Intern (Winter 2028)").split("term")[1]
    assert "starting Summer 2027" in availability_sentence(p, "Software Intern")


def test_letter_pdf_fills_the_page(tmp_path: Path) -> None:
    if not jake.pdflatex_available():
        pytest.skip("pdflatex not installed")
    profile = CandidateProfile(full_name="Test Person", email="t@example.com")
    out = tmp_path / "l.pdf"
    assert jake.letter_pdf(profile, full_letter(), "December 2, 2026", out) == 1
    measured = jake.text_bottom(out)
    if measured is None:
        pytest.skip("pdftotext not installed")
    last, height = measured
    assert height - last < 1.6 * 72  # text reaches close to the bottom margin (0.8in)
