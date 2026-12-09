# Security Policy

## Reporting a vulnerability
Please report vulnerabilities **privately** through GitHub's private vulnerability reporting (Security tab → "Report a vulnerability"). Do not open a public issue, and never include PHI, customer data or secrets in a report.

We aim to acknowledge reports within 2 business days. Target remediation times by severity:

| Severity | Target |
| --- | --- |
| Critical | 7 days |
| High | 30 days |
| Medium | 90 days |
| Low | Next planned release |

## Supported versions
Only the latest release on `main` is supported.

## Repository protections (to enable in GitHub settings)
- Private repository
- Ruleset/branch protection on `main` (see CONTRIBUTING.md)
- Dependency graph, Dependabot alerts and security updates (`.github/dependabot.yml`)
- Secret scanning with push protection
- Code scanning (CodeQL) where available on the plan
- GitHub Actions: read-only default `GITHUB_TOKEN`, actions pinned to commit SHAs, no secrets exposed to workflows triggered from forks

The application security model (roles, data classes, audit, environments) is described in [docs/SECURITY.md](docs/SECURITY.md).
