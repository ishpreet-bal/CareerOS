"""ADR 0010: deciding what goes in each form field (pure logic; nothing is guessed)."""

from __future__ import annotations

from pathlib import Path

import pytest

from careeros.apply.fields import (
    FormField,
    Knowledge,
    choose_option,
    resolve,
    suggestion_for,
)
from careeros.domain.models import WorkAuthStatus


def k(**kw: object) -> Knowledge:
    base: dict[str, object] = dict(
        first_name="Jordan",
        last_name="Sample",
        full_name="Jordan Sample",
        email="jordan.sample@example.com",
        phone="555-0100",
        location="Toronto, ON",
        links=["https://www.linkedin.com/in/example", "https://github.com/example"],
        school="Example Polytechnic University",
        degree="B.Eng. Computer Engineering",
        graduation_date="2028-04",
        auth={"CA": WorkAuthStatus.CITIZEN},
        job_countries=["CA"],
        resume_path=Path("/tmp/resume.pdf"),
    )
    base.update(kw)
    return Knowledge(**base)  # type: ignore[arg-type]


def val(label: str, kind: str = "text", options: list[str] | None = None, **kw: object) -> object:
    got = resolve(FormField("x", label, kind, True, options or []), k(**kw))  # type: ignore[arg-type]
    return None if got is None else got.value


def test_identity_and_links_come_from_the_profile() -> None:
    assert val("First Name*") == "Jordan"
    assert val("Last Name") == "Sample"
    assert val("Legal Name") == "Jordan Sample"
    assert val("Email", "email") == "jordan.sample@example.com"
    assert val("LinkedIn Profile") == "https://www.linkedin.com/in/example"
    assert val("GitHub URL") == "https://github.com/example"
    assert val("Portfolio URL") is None  # only LinkedIn/GitHub links: nothing to give


def test_graduation_formats() -> None:
    assert val("What is your graduation date?") == "April 2028"
    assert val("Expected graduation year", "select", ["2027", "2028"]) == "2028"
    assert val("Intended graduation month", "select", ["March", "April"]) == "April"


@pytest.mark.parametrize(
    ("status", "authorized", "sponsor"),
    [
        (WorkAuthStatus.CITIZEN, "Yes", "No"),
        (WorkAuthStatus.PERMANENT_RESIDENT, "Yes", "No"),
        (WorkAuthStatus.REQUIRES_SPONSORSHIP, "No", "Yes"),
        (WorkAuthStatus.NOT_AUTHORIZED, "No", None),
        (WorkAuthStatus.AUTHORIZED, "Yes", None),  # may still need sponsorship later: ask
    ],
)
def test_work_authorization_answers_only_from_confirmed_status(
    status: WorkAuthStatus, authorized: str, sponsor: str | None
) -> None:
    auth = {"CA": status}
    assert val("Are you legally authorized to work in Canada?", auth=auth) == authorized
    q = "Will you now or in the future require visa sponsorship?"
    assert val(q, auth=auth) == sponsor


def test_unknown_country_is_never_assumed() -> None:
    # A3: nothing stated for the US, so nothing is answered.
    assert val("Are you authorized to work in the United States?") is None
    # The question does not name a country and the job has none: ask.
    q = "Are you authorized to work in the country you are applying?"
    assert val(q, job_countries=[]) is None
    # Words that merely contain "us" are not the United States.
    q = "Will you require sponsorship for employment visa status (e.g. H-1B)?"
    assert val(q, job_countries=[]) is None
    assert val("Tell us whether you are authorized to work here", job_countries=[]) is None


def test_eeo_is_declined_unless_the_user_chose_an_answer() -> None:
    opts = ["Male", "Female", "Decline to self-identify"]
    assert val("Gender", "select", opts) == "Decline to self-identify"
    assert val("Gender", "select", opts, eeo={"gender": "Female"}) == "Female"
    # No decline option and nothing stated: left for the user.
    assert val("Veteran status", "select", ["I am a veteran", "I am not a veteran"]) is None


def test_documents_and_motivation() -> None:
    assert val("Resume/CV", "file") == Path("/tmp/resume.pdf")
    assert val("Autofill from resume", "file") is None
    assert val("Cover letter", "file") is None  # no marker-free letter
    assert val("Why do you want to join us?", "textarea") is None
    assert val("Why do you want to join us?", "textarea", motivation="Because.") == "Because."


def test_salary_and_essays_are_never_invented() -> None:
    assert val("What are your salary expectations?") is None
    assert val("Describe a time you failed", "textarea") is None


def test_answer_bank_wins_and_must_fit_the_options() -> None:
    f = FormField("x", "Are you fluent in French?*", "combobox", True, ["Yes", "No"])
    assert resolve(f, k(), lambda q: "No").value == "No"  # type: ignore[union-attr]
    assert resolve(f, k(), lambda q: "Un peu") is None  # not an option: ask, never coerce


def test_choose_option_matching() -> None:
    assert choose_option("Yes", ["Yes, I consent", "No, I do not"]) == "Yes, I consent"
    assert choose_option("No", ["Yes", "No"]) == "No"
    assert choose_option("Other (School Not Listed)", ["MIT", "Other - School Not Listed"]) == (
        "Other - School Not Listed"
    )
    assert choose_option("decline", ["A", "I don't wish to answer"]) == "I don't wish to answer"
    assert choose_option("Toronto", ["Toronto A", "Toronto B"]) is None  # ambiguous


def test_type_ahead_suggestions_must_clearly_match() -> None:
    shown = ["Toronto, Ontario, Canada", "Toronto, Ohio, United States"]
    assert suggestion_for("Toronto, ON", shown) == "Toronto, Ontario, Canada"
    assert suggestion_for("Toronto", shown) is None
    # The real bug this guards: an unrelated first suggestion must not be accepted.
    assert suggestion_for("Example Polytechnic University", ["Escuela Politecnica"]) is None


def test_single_checkbox_needs_an_explicit_yes() -> None:
    f = FormField("x", "I agree to the privacy notice", "checkbox", True)
    assert resolve(f, k(), lambda q: "Yes").value == "yes"  # type: ignore[union-attr]
    assert resolve(f, k()) is None
