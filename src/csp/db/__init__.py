"""MongoDB helpers and the schema of a tenant database.

V2 (CSP-D-111..115): there is no process-wide database. The control plane (`csp.tenancy.control`) and the
tenant-region databases (`csp.tenancy.provider`) are opened from a client made by `mongo_client`, and a request or
job reaches a tenant database only through a validated tenant context. A real MongoDB is used when a URI is
configured, an in-memory `mongomock` client otherwise (development and tests only). The CSP never connects to the
CRM's database: CRM data arrives only through `csp.crm_client`.

Collections, indexes and validators of a tenant database are defined here, and applied by the schema migration
runner (`csp.db.migrations`, step 1). See docs/v2/phase-0/V1_COLLECTION_INVENTORY.md.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timezone

import mongomock
import pymongo
from pymongo.database import Database

# collection -> list of (keys, options)
INDEXES: dict[str, list[tuple[list[tuple[str, int]], dict]]] = {
    "users": [([("email", 1)], {"unique": True}), ([("crm_user_id", 1)], {"unique": True, "sparse": True})],
    "crm_users": [([("email", 1)], {"unique": True})],
    "audit_log": [([("at", -1)], {}), ([("record_id", 1)], {}), ([("actor_id", 1)], {}), ([("request_id", 1)], {})],
    # guide Phase 3: CRM integration
    "event_inbox": [([("status", 1), ("next_attempt_at", 1)], {}), ([("received_at", -1)], {}),
                    ([("expires_at", 1)], {"expireAfterSeconds": 0})],
    "event_rejections": [([("received_at", -1)], {}), ([("expires_at", 1)], {"expireAfterSeconds": 0})],
    "crm_outbox": [([("kind", 1), ("idempotency_key", 1)], {"unique": True}),
                   ([("status", 1), ("next_attempt_at", 1)], {}), ([("account_id", 1)], {})],
    "sync_runs": [([("started_at", -1)], {}), ([("object", 1), ("started_at", -1)], {})],
    "sync_errors": [([("run_id", 1)], {}), ([("expires_at", 1)], {"expireAfterSeconds": 0})],
    "integration_alerts": [([("resolved", 1), ("at", -1)], {})],
    # guide Phase 4: access grants, assignments and account work
    "access_grants": [([("crm_user_id", 1)], {}), ([("purge_at", 1)], {"expireAfterSeconds": 0})],
    "csm_assignments": [([("primary_csm_id", 1)], {}), ([("backup_csm_id", 1)], {}), ([("cs_team_id", 1)], {}),
                        ([("projection_status", 1)], {})],
    "csm_assignment_history": [([("account_id", 1), ("effective_at", -1)], {}), ([("source", 1), ("effective_at", -1)], {})],
    "cs_teams": [([("name", 1)], {"unique": True})],
    "contact_relationships": [([("account_id", 1), ("contact_id", 1)], {"unique": True})],
    "activities": [([("account_id", 1), ("occurred_at", -1)], {}), ([("user_id", 1)], {})],
    "crm_accounts": [([("record.display_name", 1)], {}), ([("record.parent_id", 1)], {})],
    "crm_contacts": [([("record.accounts.account_id", 1)], {})],
    "crm_subscriptions": [([("record.product_id", 1)], {})],
    # guide Phase 5: health scoring
    "health_models": [([("name", 1)], {"unique": True}), ([("status", 1), ("priority", 1)], {})],
    "health_model_versions": [([("model_id", 1), ("version", 1)], {"unique": True})],
    "health_scores": [([("account_id", 1), ("calculated_at", -1)], {}), ([("model_id", 1), ("model_version", 1)], {})],
    "health_current": [([("effective_status", 1)], {}), ([("model_id", 1)], {})],
    "health_queue": [([("queued_at", 1)], {}), ([("lease_until", 1)], {})],
    "health_legacy_history": [([("account_id", 1), ("at", -1)], {})],
    "health_alert_rules": [([("active", 1)], {})],
    "health_alerts": [([("account_id", 1), ("raised_at", -1)], {}), ([("recipients", 1), ("status", 1)], {}),
                      ([("rule_id", 1), ("account_id", 1), ("status", 1)], {})],
    "notifications": [([("user_id", 1), ("read_at", 1), ("at", -1)], {}),
                      ([("dedupe_key", 1)], {"unique": True, "sparse": True})],
    "workflow_events": [([("type", 1), ("at", -1)], {}), ([("account_id", 1)], {}),
                        ([("dedupe_key", 1)], {"unique": True, "sparse": True}), ([("processed_at", 1), ("at", 1)], {}),
                        ([("expires_at", 1)], {"expireAfterSeconds": 0})],
    # guide Phase 6: customer intelligence
    "intelligence_runs": [([("account_id", 1), ("processed_at", -1)], {})],
    "intelligence_insights": [([("run_id", 1)], {}), ([("account_id", 1), ("kind", 1)], {})],
    "intelligence_current": [([("status", 1)], {}), ([("overall_sentiment", 1)], {})],
    "intelligence_corrections": [([("account_id", 1), ("kind", 1), ("key", 1)], {"unique": True})],
    "intelligence_action_state": [([("account_id", 1), ("key", 1)], {"unique": True})],
    "intelligence_queue": [([("queued_at", 1)], {}), ([("lease_until", 1)], {})],
    "ai_requests": [([("account_id", 1)], {}), ([("processed_at", 1)], {"expireAfterSeconds": 30 * 24 * 3600})],
    # guide Phase 7: revenue, renewals and expansion
    "revenue_periods": [([("kind", 1), ("start", 1)], {}), ([("status", 1)], {})],
    "revenue_snapshots": [([("kind", 1), ("period", 1), ("scope", 1), ("scope_id", 1)], {"unique": True}),
                          ([("scope", 1), ("scope_id", 1)], {})],
    "revenue_adjustments": [([("account_id", 1), ("detected_at", -1)], {}), ([("applied_period", 1)], {})],
    "renewal_assessments": [([("crm_renewal_id", 1)], {"unique": True}), ([("review_date", 1)], {}),
                            ([("owner_id", 1)], {}), ([("account_id", 1)], {})],
    "renewal_assessment_history": [([("crm_renewal_id", 1), ("version", -1)], {})],
    "csqls": [([("account_id", 1)], {}), ([("status", 1)], {}),
              ([("crm_opportunity_id", 1)], {"unique": True, "sparse": True})],
    "expansion_signal_states": [([("account_id", 1)], {})],
    # guide Phase 8: playbooks, success plans and automation
    "playbook_templates": [([("name", 1)], {"unique": True}), ([("library_key", 1)], {}),
                           ([("status", 1), ("trigger.event", 1)], {})],
    "playbook_versions": [([("template_id", 1), ("version", 1)], {"unique": True})],
    "playbook_executions": [([("account_id", 1), ("status", 1)], {}), ([("status", 1), ("updated_at", -1)], {}),
                            ([("template_id", 1), ("status", 1)], {}), ([("owner_id", 1), ("status", 1)], {}),
                            ([("dedupe_key", 1)], {"unique": True, "sparse": True}),
                            ([("crm_risk_play_id", 1)], {"unique": True, "sparse": True})],
    "tasks": [([("owner_id", 1), ("status", 1), ("due_date", 1)], {}), ([("account_id", 1), ("status", 1)], {}),
              ([("source_key", 1)], {"unique": True, "sparse": True}), ([("source_ref.execution_id", 1)], {})],
    "success_plans": [([("account_id", 1)], {"unique": True})],
    "success_plan_history": [([("plan_id", 1), ("version", -1)], {})],
    "automations": [([("name", 1)], {"unique": True}), ([("status", 1), ("trigger.type", 1)], {})],
    "automation_versions": [([("automation_id", 1), ("version", 1)], {"unique": True})],
    "automation_runs": [([("dedupe_key", 1)], {"unique": True}), ([("automation_id", 1), ("created_at", -1)], {}),
                        ([("status", 1)], {})],
    "work_items": [([("status", 1), ("run_after", 1)], {}), ([("dedupe_key", 1)], {"unique": True, "sparse": True}),
                   ([("ref.execution_id", 1)], {}), ([("ref.automation_run_id", 1)], {}), ([("kind", 1)], {})],
    "email_outbox": [([("key", 1)], {"unique": True}), ([("status", 1)], {})],
    "survey_requests": [([("account_id", 1)], {}), ([("status", 1)], {})],
    "escalations": [([("account_id", 1), ("status", 1)], {})],
    # guide Phase 9: surveys and customer feedback
    "surveys": [([("name", 1)], {"unique": True}), ([("library_key", 1)], {}), ([("status", 1)], {})],
    "survey_versions": [([("survey_id", 1), ("version", 1)], {"unique": True})],
    "survey_sends": [([("survey_id", 1), ("created_at", -1)], {}), ([("created_at", -1)], {}),
                     ([("source_key", 1)], {"unique": True, "sparse": True})],
    "survey_distributions": [([("survey_id", 1), ("contact_id", 1), ("status", 1)], {}),
                             ([("contact_id", 1), ("created_at", -1)], {}), ([("account_id", 1), ("created_at", -1)], {}),
                             ([("send_id", 1)], {}), ([("status", 1), ("expires_at", 1)], {}),
                             ([("source.execution_id", 1)], {})],
    "survey_tokens": [([("distribution_id", 1)], {})],
    "survey_messages": [([("distribution_id", 1)], {}), ([("send_id", 1)], {}), ([("created_at", -1)], {}),
                        ([("status", 1)], {})],
    "survey_responses": [([("survey_id", 1), ("submitted_at", -1)], {}), ([("account_id", 1), ("submitted_at", -1)], {}),
                         ([("execution_id", 1)], {}), ([("submitted_at", -1)], {})],
    "survey_apps": [([("name", 1)], {"unique": True})],
    "survey_placements": [([("app_id", 1), ("context", 1)], {})],
    "survey_api_nonces": [([("expires_at", 1)], {"expireAfterSeconds": 0})],
    # guide Phase 10: reports
    "saved_views": [([("owner_id", 1), ("target", 1), ("name", 1)], {"unique": True}), ([("target", 1), ("shared", 1)], {})],
}


def _integration_indexes() -> None:
    from ..integration.cache import INDEXES as CACHE_INDEXES
    for coll, specs in CACHE_INDEXES.items():
        have = INDEXES.setdefault(coll, [])
        have.extend(spec for spec in specs if spec not in have)

# Minimal $jsonSchema validators applied on a real MongoDB (mongomock ignores them).
VALIDATORS: dict[str, dict] = {
    "users": {"$jsonSchema": {"bsonType": "object", "required": ["_id", "email", "name", "role", "active"],
                              "properties": {"email": {"bsonType": "string"}, "active": {"bsonType": "bool"},
                                             "is_admin": {"bsonType": "bool"}}}},
    "audit_log": {"$jsonSchema": {"bsonType": "object", "required": ["_id", "at", "actor_id", "action", "object"]}},
}


def new_id(prefix: str) -> str:
    """Immutable internal identifier: never a name or email."""
    return f"{prefix}_{uuid.uuid4().hex[:12]}"


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


def as_utc(value: datetime | None) -> datetime | None:
    if value is None:
        return None
    return value if value.tzinfo else value.replace(tzinfo=timezone.utc)


def mongo_client(uri: str | None):
    """A MongoDB client for `uri`, or an in-memory mock client when there is none (development and tests)."""
    if uri:
        return pymongo.MongoClient(uri, tz_aware=True)
    return mongomock.MongoClient(tz_aware=True)


def is_real(db: Database) -> bool:
    return not isinstance(db.client, mongomock.MongoClient)


def ensure_schema(db: Database, real: bool) -> None:
    _integration_indexes()
    for coll, specs in INDEXES.items():
        for keys, opts in specs:
            db[coll].create_index(keys, **opts)
    if real:
        existing = set(db.list_collection_names())
        for coll, validator in VALIDATORS.items():
            if coll not in existing:
                db.create_collection(coll)
            db.command("collMod", coll, validator=validator, validationLevel="moderate")
