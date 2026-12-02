"""Resume lines and project grouping, hanging-line detection, and letters composed from
the candidate's own paragraphs (picked by the posting's themes)."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest
import yaml

from careeros.context import AppContext
from careeros.discovery.service import add_manual
from careeros.documents import jake
from careeros.documents.builder import build_answers, build_letter, theme_weights
from careeros.documents.service import prepare_deterministic
from careeros.profile.importer import import_profile
from careeros.quality.human_style import check_text
from tests.conftest import REPO_ROOT

PARAS = [
    {
        "key": "hw",
        "themes": ["embedded", "fpga"],
        "facts": ["proj-motor"],
        "text": "I wrote C firmware for a PWM motor controller on a hobby microcontroller using "
        "FreeRTOS, for my robotics club.",
    },
    {
        "key": "ml",
        "themes": ["ai", "llm"],
        "facts": ["proj-anomaly"],
        "text": "I built an anomaly-detection model for simulated sensor data that reached an F1 "
        "score of 0.87, in Python and PyTorch.",
    },
]


@pytest.fixture
def world(ctx: AppContext, tmp_path: Path) -> AppContext:
    src = REPO_ROOT / "examples" / "profile"
    data = yaml.safe_load((src / "profile.example.yaml").read_text())
    data["profile"]["preferences"]["letter_paragraphs"] = PARAS
    data["profile"]["preferences"]["letter_intros"] = {"embedded": "I like hardware work."}
    for f in data["facts"]:
        if f["key"] == "proj-anomaly":
            f["entry"] = "Sensor ML"
            f["resume_bullet"] = "Built a sensor anomaly detector in PyTorch reaching an F1 of 0.87"
    data["facts"].append(
        {
            "key": "proj-anomaly-2",
            "category": "project",
            "entry": "Sensor ML",
            "title": "Sensor ML data",
            "description": "Wrote the Python data pipeline that feeds the anomaly detector.",
            "technologies": ["Python"],
        }
    )
    shutil.copy(src / "sample-essay.md", tmp_path / "sample-essay.md")
    (tmp_path / "p.yaml").write_text(yaml.safe_dump(data))
    import_profile(ctx, tmp_path / "p.yaml")
    return ctx


def test_resume_lines_and_grouped_projects(world: AppContext) -> None:
    p = world.personal.get_profile()
    assert p is not None
    facts = world.personal.list_facts()
    r = jake.build(p, facts, world.personal.list_skills(), {f.id or 0: 1.0 for f in facts}, [])
    names = [e.title for e in r.projects]
    assert "Sensor ML" in names and "Sensor ML data" not in names
    entry = next(e for e in r.projects if e.title == "Sensor ML")
    texts = [b[2] for b in entry.bullets]
    assert (
        len(texts) == 2
        and "Built a sensor anomaly detector in PyTorch reaching an F1 of 0.87" in texts
    )


def test_drop_keeps_one_bullet_per_entry(world: AppContext) -> None:
    p = world.personal.get_profile()
    assert p is not None
    facts = world.personal.list_facts()
    r = jake.build(p, facts, world.personal.list_skills(), {f.id or 0: 1.0 for f in facts}, [])
    while r.drop_least_relevant():
        pass
    assert all(len(e.bullets) >= 1 for e in r.experience + r.projects)


@pytest.mark.skipif(shutil.which("pdflatex") is None, reason="pdflatex not installed")
def test_hanging_line_detection(tmp_path: Path) -> None:
    from careeros.domain.models import CandidateProfile

    long = "word " * 26 + "end."  # wraps with a short tail
    e = jake.Entry("Role", "Org", "Here", "2026", [(1.0, 1, long.strip())])
    r = jake.JakeResume(CandidateProfile(full_name="Test"), [], [e], [], {})
    pages = jake.compile_pdf(r.render(), tmp_path / "x.pdf")
    assert pages == 1
    hanging = jake.hanging_lines(tmp_path / "x.pdf")
    tight = jake.JakeResume(
        CandidateProfile(full_name="Test"),
        [],
        [jake.Entry("Role", "Org", "Here", "2026", [(1.0, 1, "short line")])],
        [],
        {},
    )
    jake.compile_pdf(tight.render(), tmp_path / "y.pdf")
    assert jake.hanging_lines(tmp_path / "y.pdf") == []
    assert isinstance(hanging, list)


def test_letter_uses_the_paragraph_that_fits_the_posting(world: AppContext) -> None:
    p = world.personal.get_profile()
    assert p is not None
    facts = world.personal.list_facts()
    hw, _ = build_letter(p, facts, "Embedded Firmware Intern", "Northwind", {})
    ml, _ = build_letter(p, facts, "Machine Learning Intern", "Northwind", {})
    assert hw.index("C firmware") < hw.index("anomaly") and "I like hardware work." in hw
    assert ml.index("anomaly") < ml.index("C firmware")
    for text in (hw, ml):
        r = check_text(text, company="Northwind", posting_terms=["Firmware", "Machine"])
        assert r.passed, r.issues
    # Listing boilerplate ("data") never outweighs the title.
    w = theme_weights("Embedded Firmware Intern", {"keywords": ["listing", "data"]})
    assert "data" not in w and w["embedded"] > 0
    answers = build_answers(facts, "Machine Learning Intern", "Northwind", {}, p)
    assert len(answers) == 2 and all(a["answer"] for a in answers)


def test_package_with_paragraph_letter_is_truthful(world: AppContext) -> None:
    job, _ = add_manual(
        world,
        company="Northwind (synthetic)",
        title="Firmware Intern - Summer 2027",
        text="Requirements:\n- C and FreeRTOS",
        location="Toronto, ON",
    )
    pkg = prepare_deterministic(world, job.id or 0)  # raises if any claim is unsupported
    assert "C firmware" in pkg.letter_md and pkg.letter_style and pkg.letter_style.passed


def test_apply_audit_grades_stored_packages(world: AppContext) -> None:
    from typer.testing import CliRunner

    from careeros.cli.main import app

    job, _ = add_manual(
        world,
        company="Northwind (synthetic)",
        title="Firmware Intern - Summer 2027",
        text="Requirements:\n- C and FreeRTOS",
        location="Toronto, ON",
    )
    prepare_deterministic(world, job.id or 0)
    out = CliRunner().invoke(app, ["apply", "audit"])
    assert out.exit_code == 0, out.output
    assert f"#{job.id} Firmware Intern" in out.output
    assert "1 package(s) audited against playbook-v1" in out.output


def test_project_dates_all_or_none(world: AppContext) -> None:
    p = world.personal.get_profile()
    assert p is not None
    facts = world.personal.list_facts()
    r = jake.build(p, facts, world.personal.list_skills(), {f.id or 0: 1.0 for f in facts}, [])
    dated = [bool(e.dates) for e in r.projects]
    assert all(dated) or not any(dated)
