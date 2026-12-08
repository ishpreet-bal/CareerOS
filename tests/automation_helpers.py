"""Fakes and setup for the ADR 0010 automation tests (synthetic data only)."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from email.message import EmailMessage
from pathlib import Path
from typing import Any

from careeros.apply.fields import Fill, FormField
from careeros.context import AppContext
from careeros.jobs.sources import parse_manual
from careeros.mail.mailer import Incoming
from careeros.pipeline import run
from tests.product_helpers import base_profile, postings_data, write_profile

MOTIVATION = "I want to build dependable tools that help engineers trust their sensor data."


def automation(ctx: AppContext, **kw: Any) -> None:
    """Turn automation settings on for this context (as the user would in their config)."""
    base = {"auto_submit": True, "auto_send_email": True, "headless": True}
    ctx.config = ctx.config.model_copy(
        update={"automation": ctx.config.automation.model_copy(update={**base, **kw})}
    )


def profile_with_application(tmp: Path, **application: Any) -> Path:
    data = base_profile()
    data["profile"]["phone"] = "555-0100"
    data["application"] = {"motivation": MOTIVATION, "country": "Canada", **application}
    return write_profile(tmp, data)


def board_postings() -> list[dict[str, Any]]:
    """The synthetic postings, hosted on a supported board URL."""
    out = []
    for i, p in enumerate(postings_data()):
        p = dict(p)
        p["url"] = f"https://jobs.lever.co/example{i}/0000000{i}"
        out.append(p)
    return out


def setup(ctx: AppContext, tmp: Path, **application: Any) -> list[int]:
    """Import the synthetic profile + postings and prepare packages. Returns app ids."""
    from careeros.profile.importer import import_profile

    import_profile(ctx, profile_with_application(tmp, **application))
    res = run(ctx, postings=parse_manual(board_postings()))
    return [p.application_id for p in res.packages]


STANDARD_FORM = [
    FormField("f0", "Full name*", "text", True),
    FormField("f1", "Email*", "email", True),
    FormField("f2", "Phone", "tel", False),
    FormField("f3", "Resume/CV*", "file", True, name="resume"),
    FormField("f4", "Cover letter", "file", False, name="cover_letter"),
    FormField("f5", "Are you legally authorized to work in Canada?*", "radio", True, ["Yes", "No"]),
    FormField("f6", "Gender", "select", False, ["Male", "Female", "Decline to self-identify"]),
    FormField("f7", "Send me marketing emails about future opportunities", "checkbox", False),
]


@dataclass
class FakeDriver:
    form: list[FormField] = field(default_factory=lambda: list(STANDARD_FORM))
    confirm_after_submit: str | None = "Thank you for applying"
    challenge: bool = False
    page_errors: list[str] = field(default_factory=list)
    has_submit: bool = True
    fail_fill: set[str] = field(default_factory=set)
    user_finishes: str | None = None  # what wait_for_user returns (a visible browser)
    opened: list[str] = field(default_factory=list)
    filled: dict[str, Any] = field(default_factory=dict)
    submitted: bool = False
    closed: bool = False
    pdfs: list[Path] = field(default_factory=list)

    def open(self, url: str) -> None:
        self.opened.append(url)

    def fields(self) -> list[FormField]:
        return self.form

    def fill(self, f: FormField, fill: Fill) -> bool:
        if f.key in self.fail_fill:
            return False
        self.filled[f.label] = fill.value
        return True

    def submit(self) -> bool:
        self.submitted = self.has_submit
        return self.has_submit

    def challenge_visible(self) -> bool:
        return self.submitted and self.challenge

    def confirmation(self) -> str | None:
        if self.submitted and not self.challenge and not self.page_errors:
            return self.confirm_after_submit
        return None

    def errors(self) -> list[str]:
        return self.page_errors if self.submitted else []

    def screenshot(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"png")

    def render_pdf(self, html: str, path: Path) -> None:
        path.write_bytes(b"%PDF-1.4 synthetic")
        self.pdfs.append(path)

    def wait_for_user(self, seconds: float) -> str | None:
        return self.user_finishes

    def close(self) -> None:
        self.closed = True


@dataclass
class FakeMailer:
    inbox: list[Incoming] = field(default_factory=list)
    sent: list[EmailMessage] = field(default_factory=list)
    fail: bool = False
    user: str = "jordan.sample@example.com"

    def send(self, msg: EmailMessage) -> None:
        from careeros.mail.mailer import MailError

        if self.fail:
            raise MailError("SMTP refused")
        self.sent.append(msg)

    def messages_since(self, since: datetime) -> list[Incoming]:
        return list(self.inbox)
