# Test plan

All tests run with `python -m pytest` against mongomock, the CSP seed and the fake CRM client. CI also runs ruff, pip-audit and a build check.

| File | Covers |
|---|---|
| `tests/test_config.py` | Production refuses unsafe settings (dev sign-in, mock DB, generated secret, unapproved seed, fake CRM, non-https CRM URL, missing event secret). HTTP CRM mode needs URL, service key and assertion key. Log level validated. Development defaults are safe |
| `tests/test_auth.py` | Anonymous redirect and 401; dev sign-in with CSRF; missing CSRF rejected; inactive users refused; open redirects blocked; logout audited; idle timeout; Google routes refuse when not configured; dev sign-in disabled in Google mode |
| `tests/test_logging_and_google.py` | Request ids on responses and audit entries; bad incoming ids replaced; JSON log lines with allow-listed fields only. Google callback with a stubbed token exchange: verified email signs in and links the CRM user; unverified email, wrong Workspace domain and unprovisioned users refused |
| `tests/test_identity.py` | Seed starts unlinked; sign-in links by email and caches the directory; every seeded user except the admin matches one active CRM user; case-insensitive; inactive and ambiguous emails not matched; lost match clears the link; CRM outage keeps it |
| `tests/test_security.py` | The ROLE_MAPPING permission matrix (spot checks per object, CRM-owned fields never writable); matrix shape; record-level write scope (`W`, `WT`, `WA`); denials audited; admin-only pages; secrets never rendered; audit redaction; security headers |
| `tests/test_crm_client.py` | CSM scope including child sites; hidden records are 404; no-access roles; access grant; commercial redaction; support sees no renewals; acting identity checks (unknown, email mismatch, wrong context); directory is integration-only; paging, search, `updated_since`; restricted fields stripped; HTTP stub sends no plain user header; the same rules on pages |
| `tests/test_contracts.py` | OpenAPI and event schemas valid. Every fixture response, for five acting users, matches contract 1.0.0-draft (accounts, contacts, renewals, subscriptions, usage, users, access grant, meta). Pre-cutover health shape. Health summary write and change-event examples, valid and invalid. No restricted field in any contract. Service key plus assertion on every call; no `X-Acting-User`. Exactly three writes, each with `Idempotency-Key` |
| `tests/test_seed_and_pages.py` | Seed is synthetic, idempotent, versioned and covers every role. Navigation shows exactly the permitted modules for eight users, and each module page returns 200 or 403 to match. Module pages name their phase. All ten Customer 360 tabs. Owner names from the cached directory. 404 for unknown accounts. Bad cursors ignored. `/healthz` ok and 503 when the database is down |

## Not covered yet

- **A live Google round trip.** It needs real Google credentials in a configured environment. The tests stub only the token exchange; the callback logic itself runs.
- **A real MongoDB.** Tests use mongomock. Validators and index creation on a real server are exercised when the app first starts against `MONGODB_URI`.
- **The real CRM API.** Built in guide Phase 3. Then the contract tests run against it as well as the fake.
