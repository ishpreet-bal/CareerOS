"""SMTP/IMAP client for the user's own mailbox (standard library only).

Credentials come only from environment variables at run time (``CAREEROS_SMTP_USER``,
``CAREEROS_SMTP_PASSWORD``; for Gmail an *app password*). They are never written to the
database, configuration, logs or the repository. This module and ``jobs/sources.py`` are
the only modules allowed network imports (tests/test_no_real_execution.py).
"""

from __future__ import annotations

import email
import imaplib
import mimetypes
import os
import re
import smtplib
import ssl
from dataclasses import dataclass
from datetime import datetime
from email.message import EmailMessage
from email.utils import formataddr, make_msgid, parseaddr
from pathlib import Path
from typing import Protocol

from careeros.core.config import AutomationConfig
from careeros.core.errors import CareerOSError

ENV_USER = "CAREEROS_SMTP_USER"
ENV_PASSWORD = "CAREEROS_SMTP_PASSWORD"  # noqa: S105 - the variable's name, not a secret


class MailError(CareerOSError):
    pass


@dataclass(frozen=True)
class Incoming:
    sender: str
    subject: str
    date: str
    bounced_address: str | None = None


class Mailer(Protocol):
    def send(self, msg: EmailMessage) -> None: ...
    def messages_since(self, since: datetime) -> list[Incoming]: ...


def build_message(
    *,
    from_addr: str,
    from_name: str,
    to: str,
    subject: str,
    body: str,
    attachments: list[Path] | None = None,
    in_reply_to: str | None = None,
) -> EmailMessage:
    msg = EmailMessage()
    msg["From"] = formataddr((from_name, from_addr))
    msg["To"] = to
    msg["Subject"] = subject
    domain = from_addr.rsplit("@", 1)[-1] if "@" in from_addr else None
    msg["Message-ID"] = make_msgid(domain=domain)
    if in_reply_to:
        msg["In-Reply-To"] = in_reply_to
        msg["References"] = in_reply_to
    msg.set_content(body)
    for path in attachments or []:
        ctype = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        main, sub = ctype.split("/", 1)
        msg.add_attachment(path.read_bytes(), maintype=main, subtype=sub, filename=path.name)
    return msg


class SmtpMailer:
    """The user's mailbox. Connects only when used."""

    def __init__(self, cfg: AutomationConfig, user: str, password: str) -> None:
        self.cfg, self.user, self._password = cfg, user, password

    @classmethod
    def from_env(cls, cfg: AutomationConfig, default_user: str | None) -> SmtpMailer:
        user = os.environ.get(ENV_USER) or default_user
        password = os.environ.get(ENV_PASSWORD)
        if not user or not password:
            raise MailError(
                f"Set {ENV_PASSWORD} (for Gmail: an app password from your Google account's "
                f"security page) and, if it differs from your profile email, {ENV_USER}."
            )
        return cls(cfg, user, password)

    def send(self, msg: EmailMessage) -> None:
        ctx = ssl.create_default_context()
        try:
            with smtplib.SMTP_SSL(
                self.cfg.smtp_host, self.cfg.smtp_port, context=ctx, timeout=30
            ) as s:
                s.login(self.user, self._password)
                s.send_message(msg)
        except (smtplib.SMTPException, OSError) as exc:
            raise MailError(f"Sending failed: {exc}") from exc

    def messages_since(self, since: datetime) -> list[Incoming]:
        ctx = ssl.create_default_context()
        out: list[Incoming] = []
        try:
            with imaplib.IMAP4_SSL(self.cfg.imap_host, self.cfg.imap_port, ssl_context=ctx) as m:
                m.login(self.user, self._password)
                m.select("INBOX", readonly=True)
                typ, data = m.search(None, "SINCE", since.strftime("%d-%b-%Y"))
                if typ != "OK":
                    return out
                for num in (data[0] or b"").split()[-500:]:
                    typ, parts = m.fetch(num.decode(), "(BODY.PEEK[])")
                    raw = next((p[1] for p in parts if isinstance(p, tuple)), None)
                    if typ == "OK" and isinstance(raw, bytes):
                        out.append(parse_incoming(raw))
        except (imaplib.IMAP4.error, OSError) as exc:
            raise MailError(f"Reading the inbox failed: {exc}") from exc
        return out


_BOUNCE_FROM = re.compile(r"(?i)mailer-daemon|postmaster|mail delivery")
_FINAL_RCPT = re.compile(r"(?im)^(?:final|original)-recipient:\s*rfc822;\s*(\S+@\S+)")
_ADDR = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")


def parse_incoming(raw: bytes) -> Incoming:
    msg = email.message_from_bytes(raw)
    sender = parseaddr(str(msg.get("From", "")))[1].lower()
    subject = str(msg.get("Subject", ""))
    bounced = None
    if _BOUNCE_FROM.search(str(msg.get("From", ""))) or "undeliver" in subject.lower():
        text = raw.decode("utf-8", errors="replace")
        m = _FINAL_RCPT.search(text)
        bounced = (m.group(1) if m else (_ADDR.findall(text) or [None])[-1]) or None
        bounced = bounced.lower().strip("<>;") if bounced else None
    return Incoming(sender, subject, str(msg.get("Date", "")), bounced)
