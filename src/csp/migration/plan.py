"""Where every V1 collection goes in V2 (migration plan §5; collection inventory §2; CSP-D-112, CSP-D-113, CSP-D-116).

Placements:

* ``ACCOUNT``: the record belongs to one account and goes to the tenant-region database of that account's
  `data_region` (CSP-D-112). A record whose account cannot be found takes the collection's fallback: ``HOME`` for
  operational and history records, ``UNROUTABLE`` for business records (the migration then refuses to finish).
* ``EVERY``: a copy in every tenant-region database: configuration and its published versions (CSP-D-113), people
  (CSP-D-116), the CRM catalogue and directory (global by P1-AD-17), worker schedules and sync checkpoints.
* ``HOME``: the tenant's home region only: the audit trail and aggregates above account level (D-11).
* ``SPLIT``: handled field by field (`users`, `meta`).
* ``REBUILD``: not copied; the V2 worker and sign-in rebuild it from the tenant's CRM.
* ``DROP``: not copied (survey replay nonces).

A V1 **cell** database (V1 with `CSP_CELL_REGION`) already holds one region's data only, so everything in it goes to
that region's database (`users` to every region), and any record that resolves to another region is a finding.
"""
from __future__ import annotations

from collections.abc import Callable

ACCOUNT, EVERY, HOME, SPLIT, REBUILD, DROP = "account", "every", "home", "split", "rebuild", "drop"
UNROUTABLE = "unroutable"

# action: copy | drain (a queue: must be quiet at the freeze, then copied) | reset (copy, clear leases)
#         | split | rebuild | drop
PLAN: dict[str, tuple[str, str, str | None]] = {
    # collection: (placement, action, fallback for ACCOUNT records with no resolvable account)
    "access_grants": (REBUILD, "rebuild", None),
    "activities": (ACCOUNT, "copy", UNROUTABLE),
    "ai_requests": (ACCOUNT, "copy", HOME),
    "audit_log": (HOME, "copy", None),
    "automation_runs": (ACCOUNT, "copy", HOME),
    "automation_versions": (EVERY, "copy", None),
    "automations": (EVERY, "copy", None),
    "contact_relationships": (ACCOUNT, "copy", UNROUTABLE),
    "crm_accounts": (ACCOUNT, "copy", UNROUTABLE),
    "crm_arr_movements": (ACCOUNT, "copy", UNROUTABLE),
    "crm_contacts": (ACCOUNT, "copy", UNROUTABLE),  # one copy per region of its accounts, links minimised
    "crm_contracts": (ACCOUNT, "copy", UNROUTABLE),
    "crm_hierarchy_edges": (ACCOUNT, "copy", UNROUTABLE),
    "crm_onboarding_projects": (ACCOUNT, "copy", UNROUTABLE),
    "crm_opportunities": (ACCOUNT, "copy", UNROUTABLE),
    "crm_outbox": (ACCOUNT, "drain", UNROUTABLE),
    "crm_products": (EVERY, "copy", None),  # product catalogue: global (P1-AD-17)
    "crm_renewals": (ACCOUNT, "copy", UNROUTABLE),
    "crm_subscriptions": (ACCOUNT, "copy", UNROUTABLE),
    "crm_support_summaries": (ACCOUNT, "copy", UNROUTABLE),
    "crm_usage": (ACCOUNT, "copy", UNROUTABLE),
    "crm_user_records": (EVERY, "copy", None),  # CRM user directory: global (P1-AD-17)
    "crm_users": (REBUILD, "rebuild", None),
    "cs_teams": (EVERY, "copy", None),
    "csm_assignment_history": (ACCOUNT, "copy", UNROUTABLE),
    "csm_assignments": (ACCOUNT, "copy", UNROUTABLE),
    "csqls": (ACCOUNT, "copy", UNROUTABLE),
    "email_outbox": (ACCOUNT, "drain", UNROUTABLE),
    "escalations": (ACCOUNT, "copy", UNROUTABLE),
    "event_inbox": (ACCOUNT, "drain", HOME),
    "event_rejections": (ACCOUNT, "copy", HOME),
    "expansion_signal_states": (ACCOUNT, "copy", UNROUTABLE),
    "health_alert_rules": (EVERY, "copy", None),
    "health_alerts": (ACCOUNT, "copy", UNROUTABLE),
    "health_current": (ACCOUNT, "copy", UNROUTABLE),
    "health_legacy_history": (ACCOUNT, "copy", UNROUTABLE),
    "health_model_versions": (EVERY, "copy", None),
    "health_models": (EVERY, "copy", None),
    "health_queue": (ACCOUNT, "drain", UNROUTABLE),
    "health_scores": (ACCOUNT, "copy", UNROUTABLE),
    "integration_alerts": (ACCOUNT, "copy", HOME),
    "intelligence_action_state": (ACCOUNT, "copy", UNROUTABLE),
    "intelligence_corrections": (ACCOUNT, "copy", UNROUTABLE),
    "intelligence_current": (ACCOUNT, "copy", UNROUTABLE),
    "intelligence_insights": (ACCOUNT, "copy", UNROUTABLE),
    "intelligence_queue": (ACCOUNT, "drain", UNROUTABLE),
    "intelligence_runs": (ACCOUNT, "copy", UNROUTABLE),
    "intelligence_settings": (EVERY, "copy", None),
    "jobs": (EVERY, "reset", None),
    "meta": (SPLIT, "split", None),
    "notifications": (ACCOUNT, "copy", HOME),
    "playbook_executions": (ACCOUNT, "copy", UNROUTABLE),
    "playbook_templates": (EVERY, "copy", None),
    "playbook_versions": (EVERY, "copy", None),
    "projection_versions": (ACCOUNT, "copy", UNROUTABLE),
    "renewal_assessment_history": (ACCOUNT, "copy", UNROUTABLE),
    "renewal_assessments": (ACCOUNT, "copy", UNROUTABLE),
    "residency_foreign_accounts": (REBUILD, "rebuild", None),  # rebuilt per region from the account map
    "revenue_adjustments": (ACCOUNT, "copy", UNROUTABLE),
    "revenue_periods": (HOME, "copy", None),  # tenant-wide closed periods (D-11)
    "revenue_settings": (EVERY, "copy", None),
    "revenue_snapshots": (ACCOUNT, "copy", HOME),  # account scope by account; portfolio aggregates home (D-11)
    "revenue_state": (EVERY, "copy", None),
    "saved_views": (EVERY, "copy", None),
    "success_plan_history": (ACCOUNT, "copy", UNROUTABLE),
    "success_plans": (ACCOUNT, "copy", UNROUTABLE),
    "survey_api_nonces": (DROP, "drop", None),
    "survey_apps": (EVERY, "copy", None),  # the development demo app is dropped
    "survey_distributions": (ACCOUNT, "copy", HOME),  # "anyone" links: home (D-06)
    "survey_messages": (ACCOUNT, "copy", UNROUTABLE),
    "survey_placements": (EVERY, "copy", None),
    "survey_requests": (ACCOUNT, "copy", UNROUTABLE),
    "survey_responses": (ACCOUNT, "copy", HOME),  # fully anonymous responses: home (D-06)
    "survey_sends": (ACCOUNT, "copy", HOME),  # one copy per region it reached
    "survey_tokens": (ACCOUNT, "copy", HOME),  # by its distribution
    "survey_versions": (EVERY, "copy", None),
    "survey_questions": (HOME, "copy", None),  # V2 Phase 6 question library: authoring data, home region
    "survey_publications": (DROP, "drop", None),
    "survey_projection_state": (ACCOUNT, "copy", HOME),  # V2 Phase 10: results by account; survey headers home
    "health_publications": (DROP, "drop", None),  # V2 Phase 7 delivery queue: nothing to deliver from one V1 db
    "health_simulations": (DROP, "drop", None),  # V2 Phase 7: V1 kept no simulations
    "integrations": (DROP, "drop", None),  # V2 Phase 8: V1 had no tenant providers; its SMTP setting is the platform's
    "surveys": (EVERY, "copy", None),
    "sync_checkpoints": (EVERY, "copy", None),
    "sync_errors": (HOME, "copy", None),
    "sync_runs": (HOME, "copy", None),
    "tasks": (ACCOUNT, "copy", UNROUTABLE),
    "user_preferences": (EVERY, "copy", None),
    "users": (SPLIT, "split", None),
    "work_items": (ACCOUNT, "drain", HOME),
    "workflow_events": (ACCOUNT, "drain", HOME),
}

# meta documents that are never migrated: the demo app's private key, per-database results, build markers and
# anything provisioning writes. The `seed` marker is kept (it stops a later seed run re-adding the synthetic users;
# deviation from plan §5, recorded in the Phase 2 report).
META_DROP = ("survey_inapp_demo", "residency_check", "v1_baseline", "tenant", "crm_connection")
# Collections the account id is the `_id` of
ID_IS_ACCOUNT = ("crm_accounts", "csm_assignments", "health_current", "intelligence_current", "crm_usage",
                 "health_queue", "intelligence_queue")
# Collections whose documents are changed on the way (so their hash differs from the source)
TRANSFORMED = ("jobs", "crm_contacts", "users", "meta")


def account_ids(coll: str, doc: dict, lookups: Callable[[str, str], list[str]]) -> list[str]:
    """The accounts a source document belongs to (empty: none can be found). `lookups(kind, id)` resolves a
    distribution, send or execution id to its accounts."""
    if coll in ID_IS_ACCOUNT:
        return [doc["_id"]]
    if coll == "crm_contacts":
        return [link["account_id"] for link in (doc.get("record") or {}).get("accounts") or []
                if link.get("account_id")]
    if coll == "projection_versions":
        kind, _, ref = str(doc["_id"]).partition(":")
        if kind == "survey_result":  # V2 Phase 10: keyed by the invitation or response, not the account
            return lookups("distribution" if ref.startswith("sdi_") else "response", ref)
        return [ref] if ref else []
    if coll == "revenue_snapshots":
        return [doc["scope_id"]] if doc.get("scope") == "account" and doc.get("scope_id") else []
    if coll == "survey_sends":
        return list(doc.get("account_ids") or []) or lookups("send", doc["_id"])
    if doc.get("account_id"):
        return [doc["account_id"]]
    for kind, key in (("distribution", "distribution_id"), ("execution", "execution_id"), ("send", "send_id")):
        if doc.get(key):
            found = lookups(kind, doc[key])
            if found:
                return found
    return []


def home_only(coll: str, doc: dict) -> bool:
    """Account-placed records that belong to no account by design: a survey header's projection counter and outbox
    entries (V2 Phase 10), which go with the surveys to the home region."""
    if coll == "projection_versions":
        return str(doc["_id"]).startswith("survey:")
    return coll == "crm_outbox" and doc.get("kind") == "survey"


def check_plan(collections: list[str]) -> list[str]:
    """Collections the source has that this plan does not cover (each must be added before migrating)."""
    return sorted(c for c in collections if c not in PLAN and not c.startswith("system."))
