# Contributing

## Workflow
1. Create a short-lived branch from `main`: `feature/<topic>` or `fix/<topic>`.
2. Make the change with tests. Keep PRs focused.
3. Run the checks locally:
   ```powershell
   .venv\Scripts\python -m ruff check src tests
   .venv\Scripts\python -m pytest
   ```
4. Open a pull request into `main` using the template. Name the guide phase and any DECISIONS.md or Phase 1 decision id (P1-AD-xx) or issue.
5. Merge only after CI passes, at least one independent approval, code-owner approval for sensitive areas (see `.github/CODEOWNERS`) and resolved conversations.

Direct pushes to `main` are not allowed. Configure a ruleset or branch protection on `main` that requires PRs, 1 approval, passing `CI / Lint, test and audit`, code-owner review, conversation resolution and dismissal of stale approvals.

## Definition of done
- Behaviour matches the approved phase plan, or the deviation is recorded in `docs/DECISIONS.md`.
- Anything that crosses the CRM boundary goes through `csp.crm_client` and is covered by a contract test.
- Tests cover the change, including authorization and data-leakage tests for security-relevant paths.
- Permissions are enforced through `csp.security` for both the UI and the API.
- No sensitive values are written to logs, audit entries, or exports.
- Docs and `RELEASE_NOTES.md` are updated when user-visible behaviour changes.

## Data rules
Use synthetic data only. Screenshots, fixtures, logs and issue descriptions must not contain PHI, real customer or employee data, or secrets. CRM fixture data is exported from the Fake-CRM synthetic seed only (`scripts/export_crm_fixture.py`).

## Releases and rollback
- There is no deployment yet; production readiness is guide Phase 10.
- Tag releases as `vMAJOR.MINOR.PATCH` and summarise changes in `RELEASE_NOTES.md`.
- Rollback: redeploy the previous tag. Schema changes stay backward compatible for one release (validators in `moderate` mode first), so a rollback never needs a data restore.
- Contract changes: additive only within `/api/service/v1`; breaking changes need a new version and a decision record.
