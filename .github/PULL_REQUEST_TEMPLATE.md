## Purpose
<!-- What does this change do and why? -->

## Phase / decision
<!-- Guide phase and decision ids (e.g. Phase 2, P1-AD-01, CSP-D-003) and issue link -->

## Risk
- [ ] Low  - [ ] Medium  - [ ] High
<!-- What could break? Who is affected? -->

## Database / contract changes
<!-- New collections, fields or indexes; any change under contracts/ (CRM API or events). "None" if none. -->
<!-- A contract change needs a matching Fake-CRM PR or an explicit note that the CRM side is not built yet. -->

## Security and privacy impact
- [ ] Touches authentication, authorization or audit
- [ ] Touches data read from the CRM, or what the CSP writes back to it
- [ ] Touches restricted CRM data classes (PHI, support content, call content, quota, engineering notes)
- [ ] Touches secrets, service credentials or event signing
- [ ] No real customer data, PHI, secrets or exports are included in this PR (code, fixtures, screenshots, logs)

## Test evidence
<!-- Tests added/updated and their result. Include authorization and contract tests where relevant. -->

## Rollback plan
<!-- How to deploy and how to roll back safely. -->

## Reviewer checklist
- [ ] CI is green (lint, tests, contract tests, dependency audit)
- [ ] CRM data is read only through `src/csp/crm_client/`, never from the CRM database
- [ ] Sensitive values are not written to logs, audit entries or exports
- [ ] Docs updated (README, docs/, RELEASE_NOTES.md) where behaviour changed
