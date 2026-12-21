"""How survey invitations and reminders leave the CSP (PRD 12.3 email; CSP-D-092, CSP-D-150, CSP-D-165).

Senders sit behind one small interface, like the AI providers. Which sender a message uses is decided when it is
sent, per tenant (`sender_for`):

1. **The tenant's own provider**, when its administrator has connected one and made it active (V2 Phase 8,
   `services/integrations.py`): SMTP, Amazon SES, Microsoft 365 (Graph) or SendGrid. Its credentials come from the
   secret store, bound to that tenant, and are resolved only for a send or a connection test.
2. Otherwise **the platform sender** (`EMAIL_SENDER`):
   * ``outbox`` (the default): the message is kept in `survey_messages` and marked delivered. Nothing leaves the
     CSP. In development the stored copy keeps the survey link, so a tester can open it from the send page.
   * ``gmail``: the platform's internal provider (CSP-D-150), a dedicated Gmail account over smtp.gmail.com with an
     app password from the secret store. Needs ``EMAIL_PROVIDER_APPROVED=true``.
   * ``smtp``: V1's SMTP sender with the operator's settings. Needs ``EMAIL_PROVIDER_APPROVED=true``.

Every sender carries the tenant's branding: its sender name as the From display name and its reply-to address.
A tenant's own provider sends from the tenant's own From address; the platform senders from the platform's.

**Failing safe.** A provider that cannot be reached, refuses the login or answers with a server error raises
`DeliveryFailed`: the message stays queued and the work queue retries it with backoff, and the failure shows on the
message and on the tenant's integrations page. Only a refused recipient (`Rejected`) ends a message. A tenant whose
own provider fails is never switched to another sender silently. Errors carry a short reason, never a credential,
a response body or a header.

Whatever the sender, production never keeps a usable survey link at rest: once a message has been handed over, its
stored body has the link replaced with "[survey link]". The link is a bearer token for one response.
"""
from __future__ import annotations

import smtplib
import ssl
from dataclasses import dataclass
from email.message import EmailMessage
from email.utils import formataddr
from typing import Protocol

import httpx

SENDERS = ("outbox", "smtp", "gmail")
TIMEOUT = 20


@dataclass(frozen=True)
class Message:
    to: str
    subject: str
    body: str
    message_id: str
    from_name: str = ""  # the tenant's sender name (display name only)
    reply_to: str = ""  # the tenant's reply-to address


class Rejected(Exception):
    """The recipient was refused (a bounce). Retrying will not help."""


class DeliveryFailed(Exception):
    """The provider could not take the message now (unreachable, login refused, server error). The message stays
    queued and is retried. The text is a short reason, never a credential or a provider response."""


class Sender(Protocol):
    name: str
    external: bool

    def send(self, msg: Message) -> str: ...  # returns the delivery status: "delivered" or "sent"


def _check_to(msg: Message) -> None:
    if not msg.to or "@" not in msg.to:
        raise Rejected("No usable email address")


class OutboxSender:
    name = "outbox"
    label = "Outbox (kept in the CSP; nothing is sent)"
    external = False

    def send(self, msg: Message) -> str:
        _check_to(msg)
        return "delivered"  # kept in the CSP; no provider is approved (CSP-D-092)

    def check(self) -> None:
        return None


class SmtpSender:
    name = "smtp"
    label = "SMTP"
    external = True

    def __init__(self, host: str, port: int, username: str, password: str, from_addr: str, timeout: int = TIMEOUT,
                 smtp_class=smtplib.SMTP, name: str | None = None):
        self.host, self.port, self.username, self.password = host, port, username, password
        self.from_addr, self.timeout, self._smtp = from_addr, timeout, smtp_class
        if name:
            self.name = name

    def send(self, msg: Message) -> str:
        _check_to(msg)
        em = EmailMessage()
        em["From"] = formataddr((msg.from_name, self.from_addr)) if msg.from_name else self.from_addr
        em["To"], em["Subject"] = msg.to, msg.subject
        if msg.reply_to:
            em["Reply-To"] = msg.reply_to
        em["Message-ID"] = f"<{msg.message_id}@fake-csp>"
        em.set_content(msg.body)
        try:
            with self._smtp(self.host, self.port, timeout=self.timeout) as s:
                s.starttls(context=ssl.create_default_context())  # never send credentials or links in clear text
                s.login(self.username, self.password)
                try:
                    s.send_message(em)
                except smtplib.SMTPRecipientsRefused as exc:
                    raise Rejected("The mail server refused the address") from exc
        except Rejected:
            raise
        except smtplib.SMTPAuthenticationError:
            raise DeliveryFailed("The mail server refused the login") from None
        except (smtplib.SMTPException, OSError) as exc:
            raise DeliveryFailed(f"The mail server could not be reached ({type(exc).__name__})") from None
        return "sent"

    def check(self) -> None:
        """Connect, start TLS and log in; send nothing."""
        try:
            with self._smtp(self.host, self.port, timeout=self.timeout) as s:
                s.starttls(context=ssl.create_default_context())
                s.login(self.username, self.password)
                s.noop()
        except smtplib.SMTPAuthenticationError:
            raise DeliveryFailed("The mail server refused the login") from None
        except (smtplib.SMTPException, OSError) as exc:
            raise DeliveryFailed(f"The mail server could not be reached ({type(exc).__name__})") from None


def gmail_sender(address: str, app_password: str, smtp_class=None) -> SmtpSender:
    """The platform's internal provider (CSP-D-150): its dedicated Gmail account over smtp.gmail.com."""
    from ..config import GMAIL_SMTP
    s = SmtpSender(GMAIL_SMTP[0], GMAIL_SMTP[1], address, app_password, address,
                   smtp_class=smtp_class or smtplib.SMTP, name="gmail")
    s.label = "Gmail (the platform's internal provider)"
    return s


def _http_failure(resp: httpx.Response, what: str) -> None:
    if resp.status_code < 300:
        return
    if resp.status_code in (401, 403):
        raise DeliveryFailed(f"{what} refused the credentials ({resp.status_code})")
    raise DeliveryFailed(f"{what} answered {resp.status_code}")


class SesSender:
    """Amazon SES (API v2) with the tenant's own access key, in the region the tenant chose."""
    name = "ses"
    label = "Amazon SES"
    external = True

    def __init__(self, region: str, access_key_id: str, secret_access_key: str, from_addr: str, client=None):
        if client is None:
            import boto3
            from botocore.config import Config
            client = boto3.client("sesv2", region_name=region, aws_access_key_id=access_key_id,
                                  aws_secret_access_key=secret_access_key,
                                  config=Config(connect_timeout=TIMEOUT, read_timeout=TIMEOUT, retries={"max_attempts": 1}))
        self.region, self.from_addr, self._ses = region, from_addr, client

    def _call(self, fn, **kw):
        from botocore.exceptions import BotoCoreError, ClientError
        try:
            return fn(**kw)
        except ClientError as exc:
            code = exc.response.get("Error", {}).get("Code", "Error")
            if code == "MessageRejected":
                raise Rejected("Amazon SES refused the message") from None
            raise DeliveryFailed(f"Amazon SES answered {code}") from None
        except BotoCoreError as exc:
            raise DeliveryFailed(f"Amazon SES could not be reached ({type(exc).__name__})") from None

    def send(self, msg: Message) -> str:
        _check_to(msg)
        self._call(self._ses.send_email,
                   FromEmailAddress=formataddr((msg.from_name, self.from_addr)) if msg.from_name else self.from_addr,
                   Destination={"ToAddresses": [msg.to]},
                   ReplyToAddresses=[msg.reply_to] if msg.reply_to else [],
                   Content={"Simple": {"Subject": {"Data": msg.subject, "Charset": "UTF-8"},
                                       "Body": {"Text": {"Data": msg.body, "Charset": "UTF-8"}}}})
        return "sent"

    def check(self) -> None:
        self._call(self._ses.get_account)


class GraphSender:
    """Microsoft 365 through Microsoft Graph `sendMail`, with an app registration (client credentials) of the
    tenant's Entra ID directory, sending as one mailbox."""
    name = "m365"
    label = "Microsoft 365 (Graph)"
    external = True
    LOGIN = "https://login.microsoftonline.com"
    GRAPH = "https://graph.microsoft.com/v1.0"

    def __init__(self, directory_id: str, client_id: str, client_secret: str, from_addr: str,
                 http: httpx.Client | None = None):
        self.directory_id, self.client_id, self.client_secret = directory_id, client_id, client_secret
        self.from_addr = from_addr
        self._http = http or httpx.Client(timeout=TIMEOUT)

    def _token(self) -> str:
        try:
            r = self._http.post(f"{self.LOGIN}/{self.directory_id}/oauth2/v2.0/token",
                                data={"grant_type": "client_credentials", "client_id": self.client_id,
                                      "client_secret": self.client_secret,
                                      "scope": "https://graph.microsoft.com/.default"})
        except httpx.HTTPError as exc:
            raise DeliveryFailed(f"Microsoft sign-in could not be reached ({type(exc).__name__})") from None
        _http_failure(r, "Microsoft sign-in")
        token = (r.json() or {}).get("access_token")
        if not token:
            raise DeliveryFailed("Microsoft sign-in returned no token")
        return token

    def send(self, msg: Message) -> str:
        _check_to(msg)
        body = {"message": {"subject": msg.subject, "body": {"contentType": "Text", "content": msg.body},
                            "toRecipients": [{"emailAddress": {"address": msg.to}}],
                            "from": {"emailAddress": {"address": self.from_addr, "name": msg.from_name or None}},
                            "replyTo": [{"emailAddress": {"address": msg.reply_to}}] if msg.reply_to else []},
                "saveToSentItems": False}
        try:
            r = self._http.post(f"{self.GRAPH}/users/{self.from_addr}/sendMail", json=body,
                                headers={"Authorization": f"Bearer {self._token()}"})
        except httpx.HTTPError as exc:
            raise DeliveryFailed(f"Microsoft Graph could not be reached ({type(exc).__name__})") from None
        _http_failure(r, "Microsoft Graph")
        return "sent"

    def check(self) -> None:
        self._token()


class SendGridSender:
    name = "sendgrid"
    label = "SendGrid"
    external = True
    API = "https://api.sendgrid.com/v3"

    def __init__(self, api_key: str, from_addr: str, http: httpx.Client | None = None):
        self.api_key, self.from_addr = api_key, from_addr
        self._http = http or httpx.Client(timeout=TIMEOUT)

    def _headers(self) -> dict:
        return {"Authorization": f"Bearer {self.api_key}"}

    def send(self, msg: Message) -> str:
        _check_to(msg)
        frm = {"email": self.from_addr, **({"name": msg.from_name} if msg.from_name else {})}
        body = {"personalizations": [{"to": [{"email": msg.to}]}], "from": frm, "subject": msg.subject,
                "content": [{"type": "text/plain", "value": msg.body}],
                **({"reply_to": {"email": msg.reply_to}} if msg.reply_to else {})}
        try:
            r = self._http.post(f"{self.API}/mail/send", json=body, headers=self._headers())
        except httpx.HTTPError as exc:
            raise DeliveryFailed(f"SendGrid could not be reached ({type(exc).__name__})") from None
        _http_failure(r, "SendGrid")
        return "sent"

    def check(self) -> None:
        try:
            r = self._http.get(f"{self.API}/scopes", headers=self._headers())
        except httpx.HTTPError as exc:
            raise DeliveryFailed(f"SendGrid could not be reached ({type(exc).__name__})") from None
        _http_failure(r, "SendGrid")


# ---- the platform sender and the choice per tenant ---------------------------------------------------------------

_STATE: dict = {"sender": OutboxSender(), "base_url": "http://localhost:8100", "keep_links": True}


def configure(settings) -> None:
    """Called at start-up by the web app and the worker."""
    if settings.email_sender == "smtp":
        _STATE["sender"] = SmtpSender(settings.smtp_host, settings.smtp_port, settings.smtp_username,
                                      settings.smtp_password, settings.email_from)
    elif settings.email_sender == "gmail":
        _STATE["sender"] = _LazyGmail(settings.gmail_address, settings.gmail_password_ref)
    else:
        _STATE["sender"] = OutboxSender()
    _STATE["base_url"] = settings.public_url or "http://localhost:8100"
    _STATE["keep_links"] = not settings.is_production


class _LazyGmail:
    """The Gmail sender, reading its app password from the secret store at each send, so a rotated password is
    used at once and a missing one fails safe (the message stays queued)."""
    name = "gmail"
    label = "Gmail (the platform's internal provider)"
    external = True

    def __init__(self, address: str, password_ref: str):
        self.address, self.password_ref = address, password_ref

    def _sender(self) -> SmtpSender:
        from ..tenancy import secrets
        try:
            return gmail_sender(self.address, secrets.resolve(self.password_ref))
        except secrets.SecretError:
            raise DeliveryFailed("The platform's Gmail password is not in the secret store") from None

    def send(self, msg: Message) -> str:
        return self._sender().send(msg)

    def check(self) -> None:
        self._sender().check()


def sender() -> Sender:
    """The platform sender (for tenants that connect no provider of their own)."""
    return _STATE["sender"]


def set_sender(s: Sender) -> None:  # tests
    _STATE["sender"] = s


def sender_for(db) -> tuple[Sender, dict | None]:
    """The sender for a message of the tenant whose database is `db`, and the integration it belongs to (None
    for the platform sender). Raises DeliveryFailed when the tenant's active provider cannot be built (its
    credentials are missing): the message waits, it never falls back to another sender."""
    from . import integrations
    active = integrations.active_email(db)
    if active is None:
        return sender(), None
    return integrations.build_email_sender(db, active), active


def describe(db) -> dict:
    """What the tenant's survey email goes through now, for pages: {"name", "label", "own", "integration"}."""
    from . import integrations
    active = integrations.active_email(db)
    if active is not None:
        t = integrations.TYPES[active["type"]]
        return {"name": active["type"], "label": f"{t.label}: {active['name']}", "own": True, "external": True,
                "integration": integrations.public(active)}
    s = sender()
    return {"name": s.name, "label": getattr(s, "label", s.name), "own": False, "external": s.external,
            "integration": None}


def base_url() -> str:
    return _STATE["base_url"]


def keep_links() -> bool:
    return _STATE["keep_links"]
