"""How survey invitations and reminders leave the CSP (PRD 12.3 email; guide Phase 9; CSP-D-092).

No customer email provider is approved yet, so the sender sits behind a small interface, like the AI provider:

* ``outbox`` (the default): the message is kept in `survey_messages` and marked delivered. Nothing leaves the CSP.
  In development the stored copy keeps the survey link, so a tester can open it from the send page.
* ``smtp``: sends through an SMTP server with STARTTLS and a login, using Python's standard library (no new
  package). It is refused at start-up unless ``EMAIL_PROVIDER_APPROVED=true`` and every SMTP setting is given:
  choosing a provider needs an approval decision, a data processing agreement and in-region sending.

Whatever the sender, production never keeps a usable survey link at rest: once a message has been handed over, its
stored body has the link replaced with "[survey link]". The link is a bearer token for one response.
"""
from __future__ import annotations

import smtplib
import ssl
from dataclasses import dataclass
from email.message import EmailMessage
from typing import Protocol

SENDERS = ("outbox", "smtp")


@dataclass(frozen=True)
class Message:
    to: str
    subject: str
    body: str
    message_id: str


class Rejected(Exception):
    """The recipient was refused (a bounce). Retrying will not help."""


class Sender(Protocol):
    name: str
    external: bool

    def send(self, msg: Message) -> str: ...  # returns the delivery status: "delivered" or "sent"


class OutboxSender:
    name = "outbox"
    external = False

    def send(self, msg: Message) -> str:
        if not msg.to or "@" not in msg.to:
            raise Rejected("No usable email address")
        return "delivered"  # kept in the CSP; no provider is approved (CSP-D-092)


class SmtpSender:
    name = "smtp"
    external = True

    def __init__(self, host: str, port: int, username: str, password: str, from_addr: str, timeout: int = 20,
                 smtp_class=smtplib.SMTP):
        self.host, self.port, self.username, self.password = host, port, username, password
        self.from_addr, self.timeout, self._smtp = from_addr, timeout, smtp_class

    def send(self, msg: Message) -> str:
        em = EmailMessage()
        em["From"], em["To"], em["Subject"] = self.from_addr, msg.to, msg.subject
        em["Message-ID"] = f"<{msg.message_id}@fake-csp>"
        em.set_content(msg.body)
        with self._smtp(self.host, self.port, timeout=self.timeout) as s:
            s.starttls(context=ssl.create_default_context())  # never send credentials or links in clear text
            s.login(self.username, self.password)
            try:
                s.send_message(em)
            except smtplib.SMTPRecipientsRefused as exc:
                raise Rejected("The mail server refused the address") from exc
        return "sent"


_STATE: dict = {"sender": OutboxSender(), "base_url": "http://localhost:8100", "keep_links": True}


def configure(settings) -> None:
    """Called at start-up by the web app and the worker."""
    if settings.email_sender == "smtp":
        _STATE["sender"] = SmtpSender(settings.smtp_host, settings.smtp_port, settings.smtp_username,
                                      settings.smtp_password, settings.email_from)
    else:
        _STATE["sender"] = OutboxSender()
    _STATE["base_url"] = settings.public_url or "http://localhost:8100"
    _STATE["keep_links"] = not settings.is_production


def sender() -> Sender:
    return _STATE["sender"]


def set_sender(s: Sender) -> None:  # tests
    _STATE["sender"] = s


def base_url() -> str:
    return _STATE["base_url"]


def keep_links() -> bool:
    return _STATE["keep_links"]
