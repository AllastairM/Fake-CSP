"""Environment-specific configuration. Secrets stay out of source control.

Values come from environment variables, optionally loaded from a local `.env`
file that is git-ignored. Nothing in this module holds a real secret.
"""
from __future__ import annotations

import os
import secrets
from dataclasses import dataclass
from pathlib import Path


def _load_dotenv(path: Path) -> None:
    if not path.exists():
        return
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        os.environ.setdefault(key.strip(), value.strip().strip('"').strip("'"))


class ConfigError(RuntimeError):
    pass


CRM_MODES = {"fake", "http"}
AI_PROVIDERS = ("local", "off")
EMAIL_SENDERS = ("outbox", "smtp", "gmail")
SECRET_STORES = ("memory", "aws-sm")
GMAIL_SMTP = ("smtp.gmail.com", 587)
CELL_REGIONS = ("us-east-1", "eu-west-1")  # guide Phase 10: one regional cell per CRM data region (P1-AD-17)
# CSP-D-109: AWS regions that may host a staging rehearsal of a cell whose own region is not available.
REHEARSAL_HOST_REGIONS = ("us-east-2",)


@dataclass(frozen=True)
class Settings:
    env: str
    mongodb_uri: str | None
    db_name: str
    secret_key: str
    auth_mode: str  # "google" or "dev"
    google_client_id: str | None
    google_client_secret: str | None
    google_allowed_domain: str | None
    session_idle_minutes: int
    seed_on_start: bool
    allow_synthetic: bool
    default_timezone: str
    crm_mode: str  # "fake" or "http"
    crm_base_url: str | None
    crm_service_key: str | None  # per-integration service key (Authorization: Bearer)
    crm_assertion_key: str | None  # Ed25519 private key (PEM, or base64url raw seed) that signs assertions
    crm_event_secret: str | None
    log_level: str = "INFO"
    crm_assertion_kid: str = "csp-1"  # key id the CRM uses to pick the public key
    crm_event_secret_previous: str | None = None  # accepted during secret rotation
    worker_enabled: bool = False  # run the background integration worker inside the web process
    fake_crm_csp_owns: tuple[str, ...] = ()  # fake CRM only: capabilities it reports as already cut over to the CSP
    public_url: str | None = None  # the CSP's own address, for links the CRM shows back to it
    ai_provider: str = "local"  # guide Phase 6: "local" (built-in, in-process) or "off"; others need approval (OI-06)
    demo_activities: bool = False  # fake CRM only: add synthetic CS notes so intelligence has text to read
    # guide Phase 9: survey email. "outbox" keeps messages in the CSP; "smtp" needs an approved provider (CSP-D-092)
    email_sender: str = "outbox"
    smtp_host: str | None = None
    smtp_port: int = 587
    smtp_username: str | None = None
    smtp_password: str | None = None
    email_from: str | None = None
    email_provider_approved: bool = False
    # guide Phase 10: the regional cell this deployment serves; empty in development (residency recorded only)
    cell_region: str | None = None
    aws_region: str | None = None  # set by ECS; must equal cell_region
    # CSP-D-109: staging rehearsal only, synthetic data only. The AWS region hosting the cell instead of cell_region.
    rehearsal_host_region: str | None = None
    worker_expected: bool = True  # /readyz checks the worker's jobs (False for a web-only demo)
    # V2 (CSP-D-111): the global control plane (tenant registry, platform users, memberships). Defaults to the
    # MONGODB_URI cluster, in its own database.
    control_mongodb_uri: str | None = None
    control_db_name: str = "csp_control"
    # V2: the tenant that the V1 paths without a tenant (/s/<token>, /api/inapp/v1/survey, /integrations/crm/events)
    # still serve, so links and webhooks made before tenancy keep working (D-07, D-12). Empty: those paths answer 404.
    legacy_tenant_id: str | None = None
    # V2 Phase 8 (CSP-D-164): where tenants' integration credentials are kept. "memory" (development and tests,
    # refused in production) or "aws-sm" (AWS Secrets Manager in SECRET_STORE_REGION, default the cell's AWS region)
    credential_store: str = "memory"
    credential_store_region: str | None = None
    # V2 Phase 8 (CSP-D-150, CSP-D-165): Gmail, the platform's internal email provider (EMAIL_SENDER=gmail). The
    # address of the platform's dedicated account and a secret reference to its app password, never the password.
    gmail_address: str | None = None
    gmail_password_ref: str | None = None

    @property
    def is_production(self) -> bool:
        return self.env == "production"

    @property
    def uses_mock_db(self) -> bool:
        return not self.mongodb_uri


def load_settings() -> Settings:
    _load_dotenv(Path.cwd() / ".env")
    env = os.environ.get("CSP_ENV", "development").lower()
    google_id = os.environ.get("GOOGLE_CLIENT_ID") or None
    auth_mode = os.environ.get("AUTH_MODE") or ("google" if google_id else "dev")
    secret = os.environ.get("SECRET_KEY")
    settings = Settings(
        env=env,
        mongodb_uri=os.environ.get("MONGODB_URI") or None,
        db_name=os.environ.get("MONGODB_DB", "fake_csp"),
        secret_key=secret or secrets.token_urlsafe(32),
        auth_mode=auth_mode,
        google_client_id=google_id,
        google_client_secret=os.environ.get("GOOGLE_CLIENT_SECRET") or None,
        google_allowed_domain=os.environ.get("GOOGLE_ALLOWED_DOMAIN") or None,
        session_idle_minutes=int(os.environ.get("SESSION_IDLE_MINUTES", "30")),
        seed_on_start=os.environ.get("SEED_ON_START", "true" if env != "production" else "false").lower() == "true",
        allow_synthetic=os.environ.get("CSP_ALLOW_SYNTHETIC", "false").lower() == "true",
        default_timezone=os.environ.get("DEFAULT_TIMEZONE", "America/New_York"),
        crm_mode=(os.environ.get("CRM_MODE") or "fake").lower(),
        crm_base_url=(os.environ.get("CRM_BASE_URL") or "").rstrip("/") or None,
        crm_service_key=os.environ.get("CRM_SERVICE_KEY") or None,
        crm_assertion_key=os.environ.get("CRM_ASSERTION_PRIVATE_KEY") or None,
        crm_event_secret=os.environ.get("CRM_EVENT_SECRET") or None,
        log_level=(os.environ.get("LOG_LEVEL") or "INFO").upper(),
        crm_assertion_kid=os.environ.get("CRM_ASSERTION_KEY_ID") or "csp-1",
        crm_event_secret_previous=os.environ.get("CRM_EVENT_SECRET_PREVIOUS") or None,
        worker_enabled=os.environ.get("WORKER_ENABLED", "false").lower() == "true",
        fake_crm_csp_owns=tuple(x.strip() for x in (os.environ.get("FAKE_CRM_CSP_OWNS") or "").split(",") if x.strip()),
        public_url=(os.environ.get("CSP_PUBLIC_URL") or "").rstrip("/") or None,
        ai_provider=(os.environ.get("AI_PROVIDER") or "local").lower(),
        demo_activities=os.environ.get("CSP_DEMO_ACTIVITIES", "true" if env != "production" else "false").lower()
        == "true",
        email_sender=(os.environ.get("EMAIL_SENDER") or "outbox").lower(),
        smtp_host=os.environ.get("SMTP_HOST") or None,
        smtp_port=int(os.environ.get("SMTP_PORT") or "587"),
        smtp_username=os.environ.get("SMTP_USERNAME") or None,
        smtp_password=os.environ.get("SMTP_PASSWORD") or None,
        email_from=os.environ.get("EMAIL_FROM") or None,
        email_provider_approved=os.environ.get("EMAIL_PROVIDER_APPROVED", "false").lower() == "true",
        cell_region=os.environ.get("CSP_CELL_REGION") or None,
        aws_region=os.environ.get("AWS_REGION") or None,
        rehearsal_host_region=os.environ.get("CSP_REHEARSAL_HOST_REGION") or None,
        worker_expected=os.environ.get("CSP_WORKER_EXPECTED", "true").lower() == "true",
        control_mongodb_uri=os.environ.get("CONTROL_MONGODB_URI") or None,
        control_db_name=os.environ.get("CSP_CONTROL_DB") or "csp_control",
        legacy_tenant_id=os.environ.get("CSP_LEGACY_TENANT") or None,
        credential_store=(os.environ.get("SECRET_STORE") or ("aws-sm" if env == "production" else "memory")).lower(),
        credential_store_region=os.environ.get("SECRET_STORE_REGION") or None,
        gmail_address=os.environ.get("GMAIL_ADDRESS") or None,
        gmail_password_ref=os.environ.get("GMAIL_APP_PASSWORD_REF") or None,
    )
    validate(settings, secret_provided=bool(secret))
    return settings


def validate(s: Settings, secret_provided: bool = True) -> None:
    """Refuse unsafe combinations before the app starts."""
    if s.auth_mode not in {"google", "dev"}:
        raise ConfigError("AUTH_MODE must be 'google' or 'dev'")
    if s.auth_mode == "google" and not (s.google_client_id and s.google_client_secret):
        raise ConfigError("AUTH_MODE=google requires GOOGLE_CLIENT_ID and GOOGLE_CLIENT_SECRET")
    if s.crm_mode not in CRM_MODES:
        raise ConfigError("CRM_MODE must be 'fake' or 'http'")
    if s.crm_mode == "http" and not (s.crm_base_url and s.crm_service_key and s.crm_assertion_key):
        raise ConfigError("CRM_MODE=http requires CRM_BASE_URL, CRM_SERVICE_KEY and CRM_ASSERTION_PRIVATE_KEY")
    if s.crm_mode == "http" and s.crm_assertion_key:
        from .crm_client.http import load_signing_key
        try:
            load_signing_key(s.crm_assertion_key)
        except ValueError as exc:
            raise ConfigError(f"CRM_ASSERTION_PRIVATE_KEY is not a usable Ed25519 key: {exc}") from None
    unknown = set(s.fake_crm_csp_owns) - {"csm_assignment", "health", "success_plans", "risk_plays"}
    if unknown:
        raise ConfigError(f"FAKE_CRM_CSP_OWNS has unknown capabilities: {', '.join(sorted(unknown))}")
    if s.ai_provider not in AI_PROVIDERS:
        raise ConfigError(f"AI_PROVIDER must be one of {', '.join(AI_PROVIDERS)}; other providers need approval (OI-06)")
    if s.fake_crm_csp_owns and s.crm_mode != "fake":
        raise ConfigError("FAKE_CRM_CSP_OWNS only applies to CRM_MODE=fake; the real CRM's flags are set in the CRM")
    if s.email_sender not in EMAIL_SENDERS:
        raise ConfigError(f"EMAIL_SENDER must be one of {', '.join(EMAIL_SENDERS)}")
    if s.email_sender == "smtp":
        if not s.email_provider_approved:
            raise ConfigError("EMAIL_SENDER=smtp sends customer email and needs an approved provider "
                              "(set EMAIL_PROVIDER_APPROVED only after approval; CSP-D-092)")
        if not (s.smtp_host and s.smtp_username and s.smtp_password and s.email_from):
            raise ConfigError("EMAIL_SENDER=smtp requires SMTP_HOST, SMTP_USERNAME, SMTP_PASSWORD and EMAIL_FROM")
        if not (s.public_url or "").startswith("https://") and s.is_production:
            raise ConfigError("Survey email in production requires an https:// CSP_PUBLIC_URL for its links")
    if s.email_sender == "gmail":
        from .tenancy import secrets as _secrets
        if not s.email_provider_approved:
            raise ConfigError("EMAIL_SENDER=gmail sends customer email and needs an approved provider "
                              "(set EMAIL_PROVIDER_APPROVED only after approval; CSP-D-092)")
        if not (s.gmail_address and "@" in s.gmail_address and _secrets.valid_ref(s.gmail_password_ref)
                and not _secrets.tenant_of_ref(s.gmail_password_ref)):
            raise ConfigError("EMAIL_SENDER=gmail requires GMAIL_ADDRESS and GMAIL_APP_PASSWORD_REF, a reference such "
                              "as env:NAME or aws-sm:fake-csp/platform/NAME (never the password itself)")
        if not (s.public_url or "").startswith("https://") and s.is_production:
            raise ConfigError("Survey email in production requires an https:// CSP_PUBLIC_URL for its links")
    if s.credential_store not in SECRET_STORES:
        raise ConfigError(f"SECRET_STORE must be one of {', '.join(SECRET_STORES)}")
    if s.credential_store == "aws-sm" and not (s.credential_store_region or s.aws_region):
        raise ConfigError("SECRET_STORE=aws-sm needs SECRET_STORE_REGION (or AWS_REGION): secrets stay in one region")
    if s.log_level not in {"DEBUG", "INFO", "WARNING", "ERROR"}:
        raise ConfigError("LOG_LEVEL must be DEBUG, INFO, WARNING or ERROR")
    if s.cell_region and s.cell_region not in CELL_REGIONS:
        raise ConfigError(f"CSP_CELL_REGION must be one of {', '.join(CELL_REGIONS)}")
    if s.rehearsal_host_region:
        if s.is_production:
            raise ConfigError("CSP_REHEARSAL_HOST_REGION is for staging rehearsals with synthetic data; "
                              "production runs only in its own cell region")
        if s.rehearsal_host_region not in REHEARSAL_HOST_REGIONS:
            raise ConfigError(f"CSP_REHEARSAL_HOST_REGION must be one of {', '.join(REHEARSAL_HOST_REGIONS)}")
        if not s.cell_region:
            raise ConfigError("CSP_REHEARSAL_HOST_REGION needs CSP_CELL_REGION: it names the cell being rehearsed")
    host_region = s.rehearsal_host_region or s.cell_region
    if s.cell_region and s.aws_region and s.aws_region != host_region:
        raise ConfigError(f"This deployment runs in {s.aws_region} but CSP_CELL_REGION is {s.cell_region}: "
                          "customer data must be stored and processed in its own region")
    if s.is_production:
        if not s.cell_region:
            raise ConfigError("Production requires CSP_CELL_REGION (us-east-1 or eu-west-1): one cell per data region")
        if s.auth_mode != "google":
            raise ConfigError("Production requires Google authentication; dev sign-in is disabled")
        if s.credential_store != "aws-sm":
            raise ConfigError("Production requires SECRET_STORE=aws-sm: tenant credentials are never kept in memory")
        if not s.mongodb_uri:
            raise ConfigError("Production requires MONGODB_URI; the in-memory mock database is dev/test only")
        if not secret_provided:
            raise ConfigError("Production requires SECRET_KEY from the secrets manager")
        if s.seed_on_start and not s.allow_synthetic:
            raise ConfigError("Synthetic seed data is blocked in production (set CSP_ALLOW_SYNTHETIC only with approval)")
        if s.crm_mode != "http":
            raise ConfigError("Production requires CRM_MODE=http; the fake CRM client serves synthetic fixtures only")
        if not (s.crm_base_url or "").startswith("https://"):
            raise ConfigError("Production requires an https:// CRM_BASE_URL")
        if not s.crm_event_secret:
            raise ConfigError("Production requires CRM_EVENT_SECRET to verify CRM change events")
        if s.demo_activities:
            raise ConfigError("CSP_DEMO_ACTIVITIES adds synthetic notes and is for development only")
