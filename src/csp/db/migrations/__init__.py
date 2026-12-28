"""Schema migration runner for tenant databases (CSP-D-115).

Each step is numbered, idempotent and recorded in the database it changed (`schema_migrations`: step, name,
checksum, started, finished, outcome). A step that started but did not finish is run again: steps must be safe to
repeat. The runner is called by tenant provisioning and by an operator command
(`python -m csp.db.migrations <tenant id>`), never by a web request.

Step 1 is the V1 baseline: every index and validator V1 created at start-up (`csp.db.ensure_schema`). Later steps
are appended to `STEPS`; a released step is never edited, because its checksum is compared on every run.
"""
from __future__ import annotations

import hashlib
import inspect
from collections.abc import Callable
from dataclasses import dataclass

from pymongo.database import Database

from .. import ensure_schema, is_real, utcnow


class MigrationError(RuntimeError):
    pass


@dataclass(frozen=True)
class Step:
    number: int
    name: str
    apply: Callable[[Database], None]

    @property
    def checksum(self) -> str:
        """Hash of the step's code. A changed released step is refused rather than silently re-applied."""
        return hashlib.sha256(f"{self.number}:{self.name}:{inspect.getsource(self.apply)}".encode()).hexdigest()


def _v1_baseline(db: Database) -> None:
    ensure_schema(db, real=is_real(db))


def _migrations_index(db: Database) -> None:
    db.schema_migrations.create_index([("finished_at", -1)])


def _config_lifecycle(db: Database) -> None:
    """V2 Phase 3: the configuration lifecycle collections (CSP-D-129). Each configuration's first version is
    made on first use, from the V1 settings if the database has them (so a tenant migrated after this step still
    starts from its V1 settings)."""
    from ...config_studio.lifecycle import ensure_schema as config_schema
    config_schema(db)


def _sync_checkpoint_region(db: Database) -> None:
    """Contract 1.4.0 (CSP-D-125): a sync checkpoint records the region its cursor and watermark were made for.
    Every checkpoint written before then was made for every region (`region: None`): `csp.integration.sync`
    keeps such a watermark in a regional cell and drops such a cursor, which the CRM would refuse there."""
    db.sync_checkpoints.update_many({"region": {"$exists": False}}, {"$set": {"region": None}})


def _dashboards(db: Database) -> None:
    """V2 Phase 4 (CSP-D-135, CSP-D-137): listing dashboards (instances of a multi-instance configuration type) and
    the aggregate-only documents behind combined cross-region figures. Indexes only; no data is changed."""
    from ...config_studio.lifecycle import ensure_instance_schema
    from ...services.region_aggregates import ensure_schema as aggregates_schema
    ensure_instance_schema(db)
    aggregates_schema(db)


def _prompt_studio(db: Database) -> None:
    """V2 Phase 5 (CSP-D-139, CSP-D-142): AI requests now name the capabilities they served, and the prompts page
    counts them by capability and status. Index only; each prompt's first version is made on first use, like the
    other configuration types."""
    db.ai_requests.create_index([("capabilities", 1), ("processed_at", -1)])


def _survey_studio(db: Database) -> None:
    """V2 Phase 6 (CSP-D-144, CSP-D-146): the question library and the queue of survey changes still to reach the
    tenant's other regions. Index only. Versions published earlier keep their stored content: they have no
    branching, eligibility or schedule, which reads as none (every customer account, no schedule)."""
    db.survey_questions.create_index([("status", 1), ("text", 1)])
    db.survey_questions.create_index([("starter_key", 1)], sparse=True)
    db.survey_publications.create_index([("done", 1), ("created_at", 1)])
    db.survey_publications.create_index([("survey_id", 1), ("done", 1)])


def _health_studio(db: Database) -> None:
    """V2 Phase 7 (CSP-D-160, CSP-D-163): which accounts a model scores moves into its draft, so it is published with
    the rules; models get a change counter and the id of their live version; company size joins the scope fields.
    Published versions and stored scores are not touched: a version without a scope keeps the model's scope, and
    `model_version_id` is recorded on scores from now on only."""
    fields = ("lifecycle_stages", "industries", "regions", "product_ids", "employee_bands")
    for m in db.health_models.find({}):
        a = m.get("assignment") or {}
        sets: dict = {}
        if "employee_bands" not in a:
            sets["assignment.employee_bands"] = []
        draft = m.get("draft") or {}
        if "scope" not in draft:
            sets["draft.scope"] = {f: list(a.get(f) or []) for f in fields}
            sets["draft.priority"] = int(m.get("priority") or 100)
            sets["draft.is_default"] = bool(m.get("is_default"))
        if "rev" not in m:
            sets["rev"] = 0
        if "current_version_id" not in m:
            v = db.health_model_versions.find_one({"model_id": m["_id"], "version": m.get("current_version")},
                                                  {"_id": 1}) if m.get("current_version") else None
            sets["current_version_id"] = v["_id"] if v else None
        if sets:
            db.health_models.update_one({"_id": m["_id"]}, {"$set": sets})
    db.health_publications.create_index([("done", 1), ("created_at", 1)])
    db.health_publications.create_index([("model_id", 1), ("done", 1)])
    db.health_simulations.create_index([("model_id", 1), ("ran_at", -1)])


def _tenant_integrations(db: Database) -> None:
    """V2 Phase 8 (CSP-D-164 to CSP-D-168): the tenant's own email providers and AI engines. A new collection, index
    only; survey messages queued before this step keep the sender they were written with and are sent by whichever
    sender is in force when they go."""
    db.integrations.create_index([("kind", 1), ("status", 1), ("active", 1)])


def _roles_automations_playbooks(db: Database) -> None:
    """V2 Phase 9 (CSP-D-171, CSP-D-177). Sales leaves the CSP: tenant users who still have the `sales` role are
    deactivated and keep `removed_role` for the record (their memberships are disabled by the control plane,
    `ControlPlane.retire_unknown_roles`). Automations gain `else_actions` (if/else), `last_slot` (schedules) and
    run fields (`branch`, `test`); runs recorded before this step keep their actions and read as the "then" branch.
    Published automation versions are not rewritten: a version without `else_actions` has none."""
    now = utcnow()
    db.users.update_many({"role": "sales"}, {"$set": {"active": False, "role": None, "removed_role": "sales",
                                                      "deactivated_at": now, "deactivated_reason": "sales_removed"}})
    db.automations.update_many({"else_actions": {"$exists": False}}, {"$set": {"else_actions": []}})
    db.automations.update_many({"last_slot": {"$exists": False}}, {"$set": {"last_slot": None}})
    db.automation_runs.update_many({"branch": {"$exists": False}, "matched": True}, {"$set": {"branch": "then"}})
    db.automation_runs.update_many({"test": {"$exists": False}}, {"$set": {"test": False}})
    db.automation_runs.create_index([("automation_id", 1), ("test", 1), ("created_at", -1)])
    db.automations.create_index([("status", 1), ("trigger.type", 1)])
    db.playbook_executions.create_index([("test", 1), ("status", 1)])



def _survey_projection(db: Database) -> None:
    """V2 Phase 10 (CSP-D-173, CSP-D-188): survey results to the CRM. Outbox entries gain `record_id` (the CRM path id
    of a survey projection; None for the account write-backs queued before this step), and
    `survey_projection_state` keeps each projected record's last sent fingerprint, version and delivery status."""
    db.crm_outbox.update_many({"record_id": {"$exists": False}}, {"$set": {"record_id": None}})
    db.crm_outbox.create_index([("kind", 1), ("record_id", 1)])
    db.survey_projection_state.create_index([("survey_id", 1)])
    db.survey_projection_state.create_index([("kind", 1)])


def _data_management(db: Database) -> None:
    """V2 Phase 11 (CSP-D-178, CSP-D-180, CSP-D-190 to CSP-D-195). Prospects, partners and other accounts that are not
    sites leave the CRM cache (`cache.drop_not_kept`): their records and their contacts' links become tombstones with
    no content. Data management adds `survey_contacts` (a contact's survey preference, one per CRM contact),
    `data_imports` (CSV imports with their per-row results), the history index on `audit_log`, and the integration's
    stable id (`external_id`, unique per object where given) on tasks, activities and success plans. Records stored
    before this step have no `archived_at` and count as not archived; tasks and activities without a `version` get
    version 1, so every later change increments it whatever made it (a page, an automation, the API)."""
    from ...integration.cache import drop_not_kept
    drop_not_kept(db)
    db.audit_log.create_index([("object", 1), ("record_id", 1), ("at", -1)])
    db.survey_contacts.create_index([("contact_id", 1)], unique=True)
    db.survey_contacts.create_index([("do_not_survey", 1)])
    db.data_imports.create_index([("object", 1), ("created_at", -1)])
    for coll in ("tasks", "activities", "success_plans"):
        db[coll].create_index([("external_id", 1)], unique=True, sparse=True)
        db[coll].create_index([("archived_at", 1)])
    for coll in ("tasks", "activities"):
        db[coll].update_many({"version": {"$exists": False}}, {"$set": {"version": 1}})


STEPS: list[Step] = [
    Step(1, "v1_baseline", _v1_baseline),
    Step(2, "schema_migrations_index", _migrations_index),
    Step(3, "config_lifecycle", _config_lifecycle),
    Step(4, "sync_checkpoint_region", _sync_checkpoint_region),
    Step(5, "dashboards", _dashboards),
    Step(6, "prompt_studio", _prompt_studio),
    Step(7, "survey_studio", _survey_studio),
    Step(8, "health_studio", _health_studio),
    Step(9, "tenant_integrations", _tenant_integrations),
    Step(10, "roles_automations_playbooks", _roles_automations_playbooks),
    Step(11, "survey_projection", _survey_projection),
    Step(12, "data_management", _data_management),
]

LATEST = STEPS[-1].number


def applied(db: Database) -> dict[int, dict]:
    return {d["_id"]: d for d in db.schema_migrations.find({})}


def version(db: Database) -> int:
    """The highest step that finished, or 0 for a database the runner has never touched."""
    done = [n for n, d in applied(db).items() if d.get("outcome") == "succeeded"]
    return max(done, default=0)


def mark_home_region(db: Database, home_region: str) -> bool:
    """V2 Phase 6 (CSP-D-144): the tenant's home region is a control-plane fact the steps cannot see. The runner
    writes it into the marker of databases provisioned before Phase 6, so a non-home region stops treating itself as
    home (until then `surveys.is_home` reads a marker without it as home, which holds for single-region tenants)."""
    return db.meta.update_one({"_id": "tenant", "home_region": {"$exists": False}},
                              {"$set": {"home_region": home_region}}).modified_count == 1


def migrate(db: Database, target: int | None = None) -> list[int]:
    """Apply every step up to `target` (default: all) that has not succeeded. Returns the steps run."""
    target = LATEST if target is None else target
    done = applied(db)
    ran: list[int] = []
    for step in STEPS:
        if step.number > target:
            break
        prior = done.get(step.number)
        if prior and prior.get("outcome") == "succeeded":
            if prior.get("checksum") != step.checksum:
                raise MigrationError(f"Step {step.number} ({step.name}) changed after it was applied; "
                                     "add a new step instead of editing a released one")
            continue
        db.schema_migrations.update_one({"_id": step.number}, {"$set": {
            "name": step.name, "checksum": step.checksum, "started_at": utcnow(), "outcome": "running",
            "finished_at": None, "error": None}}, upsert=True)
        try:
            step.apply(db)
        except Exception as exc:
            db.schema_migrations.update_one({"_id": step.number}, {"$set": {
                "outcome": "failed", "finished_at": utcnow(), "error": type(exc).__name__}})
            raise MigrationError(f"Step {step.number} ({step.name}) failed: {type(exc).__name__}") from exc
        db.schema_migrations.update_one({"_id": step.number}, {"$set": {"outcome": "succeeded",
                                                                       "finished_at": utcnow()}})
        ran.append(step.number)
    return ran
