"""ADR 0010: the real browser driver against a local synthetic form (no network).

Skipped when Playwright or a Chromium build is not installed (CI does not install them).
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import pytest

from careeros.apply.fields import Knowledge, resolve
from careeros.domain.models import WorkAuthStatus

playwright = pytest.importorskip("playwright.sync_api")

FORM = Path(__file__).resolve().parent / "fixtures" / "forms" / "board_form.html"
_CANDIDATES = [
    os.environ.get("CAREEROS_TEST_CHROMIUM"),
    "/opt/pw-browsers/chromium-1243/chrome-linux64/chrome",
]


def _executable() -> str | None:
    return next((c for c in _CANDIDATES if c and Path(c).is_file()), None)


@pytest.fixture
def driver() -> Any:
    from careeros.apply.browser import PlaywrightDriver

    try:
        d = PlaywrightDriver(headless=True, executable=_executable())
    except Exception as exc:  # no browser build available
        pytest.skip(f"Chromium not available: {exc}")
    yield d
    d.close()


def _knowledge(tmp: Path) -> Knowledge:
    resume = tmp / "resume.pdf"
    resume.write_bytes(b"%PDF-1.4 synthetic")
    return Knowledge(
        first_name="Jordan",
        last_name="Sample",
        full_name="Jordan Sample",
        email="jordan.sample@example.com",
        location="Toronto, ON",
        auth={"CA": WorkAuthStatus.CITIZEN},
        job_countries=["CA"],
        willing_to_relocate=True,
        resume_path=resume,
    )


def test_reads_fills_submits_and_sees_confirmation(driver: Any, tmp_path: Path) -> None:
    driver.open(FORM.as_uri())
    fields = {f.label: f for f in driver.fields()}
    assert fields["Full name ✱"].required
    auth = fields["Are you legally authorized to work in Canada? ✱"]
    assert auth.kind == "radio" and auth.options == ["Yes", "No"] and auth.required
    gender = fields["Gender"]
    assert gender.kind == "select" and "Decline to self-identify" in gender.options
    relocate = fields["Are you willing to relocate?"]
    assert relocate.kind == "radio" and relocate.required  # Yes/No buttons, required by class
    assert fields["Location (City) *"].kind == "combobox"

    k = _knowledge(tmp_path)
    for f in fields.values():
        got = resolve(f, k)
        if got is not None and "marketing" not in f.label:
            assert driver.fill(f, got), f.label
    driver.screenshot(tmp_path / "filled.png")
    assert driver.submit()
    assert driver.confirmation() and "Thank you for applying" in driver.confirmation()
    sent = driver.page.evaluate("window.submitted")
    assert sent["name"] == "Jordan Sample" and sent["auth"] == "yes"
    assert sent["gender"] == "Decline to self-identify"
    assert sent["city"] == "Toronto, Ontario, Canada"  # not the unrelated suggestion
    assert sent["relocate"] is True and "marketing" not in sent


def test_unrelated_type_ahead_suggestion_is_rejected(driver: Any, tmp_path: Path) -> None:
    driver.open(FORM.as_uri())
    city = next(f for f in driver.fields() if f.kind == "combobox")
    from careeros.apply.fields import Fill

    assert not driver.fill(city, Fill("Example Polytechnic University", "test"))
    assert driver.page.input_value("#city") == ""


def test_challenge_is_detected_not_bypassed(driver: Any) -> None:
    driver.open(FORM.as_uri() + "#captcha")
    driver.fields()
    driver.page.evaluate("document.getElementById('app').noValidate = true")
    driver.submit()
    driver.page.wait_for_timeout(300)
    assert driver.challenge_visible()
    assert driver.confirmation() is None


def test_resume_pdf_rendering(driver: Any, tmp_path: Path) -> None:
    from careeros.apply.knowledge import markdown_to_html

    out = tmp_path / "resume.pdf"
    driver.render_pdf(markdown_to_html("# Jordan Sample\n\n## Skills\n\n- Python", "R"), out)
    assert out.read_bytes().startswith(b"%PDF")
