# Release notes

## 0.1.0: Phase 1 skeleton (unreleased)

**New**
- **App:** FastAPI app with server-rendered pages: Home, Accounts, the Account page, Settings & users, and Audit log.
- **Sign-in:**
  - Google OIDC, or development sign-in with seeded synthetic users.
  - Sessions have an idle timeout, and every form is CSRF-protected.
  - Login and logout are audited.
- **Roles:**
  - CSP roles and object permissions for CSP-owned data.
  - Admin is a separate flag.
  - Denials are audited.
- **CRM boundary** (`csp.crm_client`):
  - Every call is made as the signed-in user's CRM identity.
  - A fake client serves a synthetic fixture exported from the Fake-CRM seed, applying the CRM's read rules.
  - An HTTP client stub is ready for phase 3.
- **Account page:**
  - CRM summary, usage, renewals, contacts and subscriptions.
  - Placeholders for Health, Success plan, Playbooks and Timeline.
- **Draft contracts:**
  - The CRM service API (OpenAPI 3.1).
  - The CRM change-event schema.
  - The health write-back schema.
- **Repository tooling:**
  - Tooling: CI (ruff, pytest, pip-audit, build check), Dependabot, CODEOWNERS, PR and issue templates.
  - Docs: CONTRIBUTING, SECURITY, CLAUDE.md, and the docs in `docs/`.

**Known limits**
- No live CRM connection; data is a synthetic fixture as of 2026-12-08.
- In-memory database by default; it resets on restart.
- Health shown is the CRM's own score. The CSP takes over health in phase 4.
- No deployment yet (phase 5).
