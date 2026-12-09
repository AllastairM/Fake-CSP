# Test plan

All tests run with `python -m pytest` against mongomock, the CSP seed and the fake CRM client. CI also runs ruff, pip-audit and a build check.

| File | Covers |
|---|---|
| `tests/test_config.py` | Production refuses dev sign-in, the mock DB, a generated secret, unapproved seed, the fake CRM, a non-https CRM URL and a missing event secret. HTTP CRM mode needs a URL and token. Development defaults are safe |
| `tests/test_auth.py` | Anonymous redirect and 401; dev sign-in with CSRF; missing CSRF rejected; inactive users refused; open redirects blocked; logout audited; idle timeout; Google routes refuse when not configured; dev sign-in disabled in Google mode |
| `tests/test_security.py` | The CSP permission matrix; seeded roles are defined; denials audited; admin-only pages; secrets never rendered; audit redaction; security headers |
| `tests/test_crm_client.py` | CSM scope including child sites; cross-CSM access refused; roles with no access see nothing; commercial redaction; support sees no renewals; unlinked and unknown users; paging, search and `updated_since`; restricted fields stripped; HTTP stub; the same rules reach the pages (403 from the CRM, audited as `crm_denied`; "Hidden by CRM", unlinked admin, 503 in HTTP mode) |
| `tests/test_contracts.py` | The OpenAPI and event schemas are valid. Every fixture response, for four different acting users, matches its schema. Health write-back and change-event examples. No restricted CRM field anywhere in the contracts. Every operation requires `X-Acting-User` and the service token |
| `tests/test_seed_and_pages.py` | Seed is synthetic, idempotent and versioned. Linked users match CRM users by id and email. One admin, not linked to the CRM. Core pages for six roles. Account tabs. 404 for unknown accounts. Bad cursors are ignored. `/healthz` |

## Not covered yet

- **Google OIDC round trip.** It needs real Google credentials; the callback logic mirrors Fake-CRM's tested code.
- **The real CRM API.** It doesn't exist until phase 2. When it does, run the contract tests against it as well as the fake.
- **Browser checks.** Done by hand for phase 1: every page, as several roles.
