"""Writing check (H1-H7), ATS keyword coverage, Jake's Resume rendering/fitting,
multi-term eligibility, and the gate on model-written letters."""

from __future__ import annotations

import shutil

import pytest
from typer.testing import CliRunner

from careeros.cli.main import app
from careeros.context import AppContext
from careeros.discovery.normalize import terms_in
from careeros.discovery.service import add_manual, assess_job
from careeros.documents import jake
from careeros.documents.keywords import coverage, posting_terms
from careeros.documents.service import prepare_deterministic
from careeros.domain.models import EligibilityVerdict, FactCategory, ProfileFact, Skill
from careeros.profile.importer import import_profile
from careeros.quality.human_style import check_text
from tests.conftest import REPO_ROOT

GOOD = (
    "Dear Northwind hiring team,\n\nI'm applying for the Firmware Intern role. Your posting "
    "asks for embedded C and FreeRTOS. I wrote C firmware for a PWM motor controller on a "
    "hobby microcontroller using FreeRTOS, and it ran on our club robot all term. That "
    "taught me to read datasheets slowly. I'd like to do that kind of work at Northwind.\n\n"
    "Thanks for reading.\n"
)
SLOP = (
    "I am writing to express my interest in this role. I am passionate about leveraging "
    "cutting-edge technology to deliver seamless solutions. My experience is a testament "
    "to my dedication — I thrive in a fast-paced environment. Not only do I write "
    "code, but I also foster collaboration, innovation, and growth."
)


# ====================================================================== writing check
def test_specific_letter_passes() -> None:
    r = check_text(GOOD, company="Northwind", posting_terms=["FreeRTOS", "embedded C"])
    assert r.passed and r.score == 100, r.issues
    assert r.metrics["burstiness"] > 0.3 and r.metrics["em_dashes"] == 0


def test_generated_style_letter_fails_with_reasons() -> None:
    r = check_text(SLOP, company="Northwind", posting_terms=["FreeRTOS"])
    rules = {i.rule for i in r.issues}
    assert {"H1", "H2", "H3", "H4", "H6"} <= rules
    assert not r.passed and r.score < 50
    assert "leverag" in r.feedback() and "passionate about" in r.feedback()


def test_bullets_mode_ignores_letter_only_rules() -> None:
    r = check_text("Built a pipeline that cut reporting time.", kind="bullets")
    assert r.passed
    assert not check_text("Spearheaded a robust and seamless platform.", kind="bullets").passed


def test_style_distance_rule() -> None:
    from careeros.profile.style import profile_from

    mine = profile_from([GOOD])
    formal = (
        "Northwind's FreeRTOS requirement corresponds to considerable multidisciplinary "
        "competencies. Consequently, the undersigned's qualifications are substantial."
    )
    r = check_text(formal, company="Northwind", posting_terms=["FreeRTOS"], style_profile=mine,
                   max_style_distance=0.3)  # fmt: skip
    assert any(i.rule == "H7" for i in r.issues)


# ====================================================================== keywords
def _facts() -> tuple[list[ProfileFact], list[Skill]]:
    f = ProfileFact(id=1, category=FactCategory.PROJECT, title="Scanner",
                    description="Built a scanner in embedded C with UART.",
                    technologies=["Embedded C", "Python"])  # fmt: skip
    return [f], [Skill(name="Python", evidence_fact_ids=[1]), Skill(name="Rust")]


def test_keyword_coverage_never_claims_gaps() -> None:
    facts, skills = _facts()
    terms = posting_terms({"required_skills": ["Python", "Rust"], "preferred_skills": ["C++"]},
                          "Embedded C Intern")  # fmt: skip
    assert terms == ["Python", "Rust", "C++", "Embedded C"]
    cov = coverage(terms, "Skills: Python", facts, skills)
    assert cov.matched == ["Python"]
    assert cov.addable == ["Embedded C"]  # backed by a fact
    assert cov.gaps == ["Rust", "C++"]  # Rust has no evidence: never claimed
    assert coverage(["JavaScript"], "Built it in JS", facts, skills).matched == ["JavaScript"]


# ====================================================================== Jake's resume
@pytest.fixture
def world(ctx: AppContext) -> AppContext:
    import_profile(ctx, REPO_ROOT / "examples" / "profile" / "profile.example.yaml")
    return ctx


def test_jake_render_escapes_and_orders(world: AppContext) -> None:
    p = world.personal.get_profile()
    assert p is not None
    facts = world.personal.list_facts()
    r = jake.build(p, facts, world.personal.list_skills(), {f.id or 0: 1.0 for f in facts},
                   ["PyTorch"])  # fmt: skip
    src = r.render()
    assert r"\documentclass[letterpaper,11pt]{article}" in src and r"\pdfgentounicode=1" in src
    assert r"\section{Education}" in src and r"\section{Projects}" in src
    assert "Alex Example" in src and r"F1 score of 0.87" in src
    assert jake.tex("50% & $5_x#") == r"50\% \& \$5\_x\#"
    assert "PyTorch" in r.text()


@pytest.mark.skipif(shutil.which("pdflatex") is None, reason="pdflatex not installed")
def test_jake_compiles_to_one_page(world: AppContext, tmp_path: object) -> None:
    job, _ = add_manual(
        world,
        company="Northwind (synthetic)",
        title="ML Intern - Summer 2027",
        text="Requirements:\n- Python and PyTorch",
        location="Toronto, ON",
    )
    pkg = prepare_deterministic(world, job.id or 0)
    assert pkg.resume_pages == 1 and pkg.resume_pdf is not None and pkg.resume_pdf.exists()
    assert (pkg.export_dir / "resume.tex").exists()
    report = (pkg.export_dir / "report.md").read_text()
    assert "Keyword coverage" in report and "writing check" in report
    assert pkg.letter_style is not None and pkg.letter_style.passed, pkg.letter_style.issues
    assert pkg.keywords is not None and pkg.keywords.ratio == 1.0


def test_template_letters_pass_the_writing_check(world: AppContext) -> None:
    for title, text in (
        ("Firmware Intern", "Requirements:\n- C and FreeRTOS"),
        ("Data Intern", "Requirements:\n- SQL and Python"),
        ("Frontend Intern", "Requirements:\n- React and TypeScript"),
    ):
        job, _ = add_manual(world, company="Contoso (synthetic)", title=title, text=text,
                            location="Toronto, ON")  # fmt: skip
        pkg = prepare_deterministic(world, job.id or 0)
        assert pkg.letter_style is not None and pkg.letter_style.passed, pkg.letter_style.issues


# ====================================================================== terms
def test_any_offered_term_matches(world: AppContext) -> None:
    assert terms_in("Summer 2027, Fall '27", None, "Winter 2028") == [
        "Summer 2027", "Fall 2027", "Winter 2028"]  # fmt: skip
    job, _ = add_manual(world, company="X", title="SWE Intern", location="Toronto, ON",
                        text="Terms: Spring 2026, Fall 2027.")  # fmt: skip
    _, results = assess_job(world, job.id or 0)
    term = next(r for r in results if r.rule == "term")
    assert term.outcome == "pass" and "Fall 2027" in term.reason
    job2, _ = add_manual(world, company="Y", title="SWE Intern", location="Toronto, ON",
                         text="Terms: Summer 2026.")  # fmt: skip
    a, _ = assess_job(world, job2.id or 0)
    assert a.verdict is EligibilityVerdict.INELIGIBLE and "term" in a.blocking_criteria


# ====================================================================== CLI
def test_check_and_batch_cli(world: AppContext, tmp_path: object) -> None:
    from pathlib import Path

    f = Path(str(tmp_path)) / "letter.txt"
    f.write_text(SLOP)
    out = CliRunner().invoke(app, ["apply", "check", str(f)]).output
    assert "NEEDS WORK" in out and "H2" in out
    add_manual(world, company="Contoso (synthetic)", title="Python Intern - Summer 2027",
               text="Requirements:\n- Python", location="Toronto, ON")  # fmt: skip
    CliRunner().invoke(app, ["jobs", "match"])
    res = CliRunner().invoke(app, ["apply", "batch", "--top", "1", "--deterministic"])
    assert res.exit_code == 0 and "Prepared 1 package(s)" in res.output, res.output
