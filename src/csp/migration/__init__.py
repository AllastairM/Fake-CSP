"""V2 Phase 2: move a V1 database into a V2 tenant (migration plan, docs/v2/phase-0/V1_TO_V2_MIGRATION_PLAN.md).

`plan` says where each V1 collection goes, `v1` copies and switches, `reconcile` checks the result. Run from the
command line with `python -m csp.migration`; never from a web request (CSP-D-115).
"""
