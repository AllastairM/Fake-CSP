"""Data management for CSP-owned records (V2 Phase 11; addendum §7; CSP-D-178, CSP-D-190 to CSP-D-195).

The first group: tasks, activities, success plans and survey contacts (a contact's survey preference). For each one,
people (pages, the session API) and integrations (API keys) create, view, update, archive and restore records through
the same functions here, so validation, permissions, duplicate detection and history are the same whatever the door:

* **Validation:** required fields, lengths, enumerations, dates, and relationships (the account is a kept CRM account
  in this region; an owner is an active CSP user who can own work; an activity's contact belongs to its account).
  Free text goes through `workflow.clean_text`, which refuses text that looks like health, payment or identity data.
* **Permissions:** each object's own rules, unchanged (`task`, `cs_activity`, `success_plan`, `survey_contact` in
  `csp.security`, the account in the person's CRM grant, and the record-level write scope); an API key has exactly its
  scopes (`api_keys`). Refusals are audited.
* **Stable identifiers and duplicates:** every record keeps its CSP id; an integration may give its own `external_id`,
  unique per object, so a repeated create is refused as `duplicate` with the existing id. A likely duplicate (an open
  task with the same title on the account, an activity with the same type, subject and day, a second plan for an
  account, a second preference for a contact) is refused as `possible_duplicate` unless the caller says it is not one.
* **Versions:** every change increments `version`; an update or archive that names a version is refused as
  `version_conflict` when the record has changed since.
* **Archive, not delete** (CSP-D-193): archived records are hidden from working lists, read-only, and can be restored.
  Nothing is deleted in this phase.
* **History:** every change is audited with actor, source (`audit.SOURCE`: ui, api, import), time, object, record,
  action and the changed fields. Free-text fields (descriptions, notes, bodies) are recorded as changed without their
  text.
"""
from __future__ import annotations

import copy
from dataclasses import dataclass, field
from datetime import date, datetime, time, timezone

from pymongo.database import Database
from pymongo.errors import DuplicateKeyError

from ..access import Grant
from ..audit import audit
from ..crm_client import CrmClient
from ..db import as_utc, new_id, utcnow
from ..security import CurrentUser, Forbidden, can
from . import Invalid, engagement, success_plans, survey_sends, tasks, workflow
from .assignments import may_write

ID_LIMIT = 100
MAX_PAGE = 200
REASONS = {"asked": "Asked not to be surveyed", "bounced": "Email bounces", "legal": "Legal or contract reason",
           "other": "Other"}


class Conflict(Invalid):
    """A create or change refused because of the record's state: `duplicate`, `possible_duplicate`,
    `version_conflict` or `archived`. `existing_id` names the record it conflicts with."""

    def __init__(self, code: str, message: str, existing_id: str | None = None, current_version: int | None = None):
        super().__init__(message)
        self.code, self.existing_id, self.current_version = code, existing_id, current_version


@dataclass(frozen=True)
class Actor:
    db: Database
    user: CurrentUser
    grant: Grant
    crm: CrmClient | None = None


@dataclass(frozen=True)
class Field:
    name: str
    label: str
    kind: str  # text | longtext | date | enum | bool | person | account | contact | id
    required: bool = False
    limit: int = 0
    choices: tuple[str, ...] = ()
    updatable: bool = True
    help: str = ""


@dataclass(frozen=True)
class Spec:
    name: str  # the API's name: tasks, activities, success_plans, survey_contacts
    label: str
    singular: str
    obj: str  # csp.security object
    audit_obj: str
    coll: str
    fields: tuple[Field, ...]
    order: tuple = (("_id", 1),)
    extra: dict = field(default_factory=dict)

    def field(self, name: str) -> Field | None:
        return next((f for f in self.fields if f.name == name), None)


EXTERNAL = Field("external_id", "External id", "id", limit=ID_LIMIT,
                 help="Your system's id for the record. Unique per object; a repeated create is refused.")
SPECS: dict[str, Spec] = {
    "tasks": Spec("tasks", "Tasks", "task", "task", "task", "tasks", (
        Field("account_id", "Account id", "account", required=True, updatable=False),
        Field("title", "Title", "text", required=True, limit=120),
        Field("description", "Description", "longtext", limit=1000),
        Field("owner_id", "Owner (CSP user id)", "person"),
        Field("due_date", "Due date", "date"),
        Field("priority", "Priority", "enum", choices=tasks.PRIORITIES),
        Field("status", "Status", "enum", choices=tasks.STATUSES, help="open, done or cancelled; a closed task stays closed."),
        EXTERNAL)),
    "activities": Spec("activities", "Activities", "activity", "cs_activity", "activity", "activities", (
        Field("account_id", "Account id", "account", required=True, updatable=False),
        Field("type", "Type", "enum", required=True, choices=tuple(engagement.ACTIVITY_TYPES)),
        Field("subject", "Subject", "text", required=True, limit=200),
        Field("body", "Notes", "longtext", limit=5000),
        Field("occurred_on", "Date", "date", help="The day it happened; not in the future. Default: today."),
        Field("contact_id", "Contact id", "contact", help="A CRM contact of the account."),
        EXTERNAL)),
    "success_plans": Spec("success_plans", "Success plans", "success plan", "success_plan", "success_plan",
                          "success_plans", (
        Field("account_id", "Account id", "account", required=True, updatable=False,
              help="One plan per account."),
        Field("status", "Status", "enum", choices=success_plans.PLAN_STATUSES),
        Field("summary", "Summary", "longtext", limit=2000),
        Field("owner_id", "Owner (CSP user id)", "person"),
        EXTERNAL)),
    "survey_contacts": Spec("survey_contacts", "Survey preferences", "survey preference", "survey_contact",
                            "survey_contact", "survey_contacts", (
        Field("contact_id", "Contact id", "contact", required=True, updatable=False,
              help="A CRM contact; one preference per contact."),
        Field("do_not_survey", "Do not survey", "bool", help="true or false. Default: true."),
        Field("reason", "Reason", "enum", choices=tuple(REASONS)),
        Field("note", "Note", "text", limit=300),
        EXTERNAL)),
}


def spec(name: str) -> Spec:
    s = SPECS.get(name)
    if s is None:
        raise LookupError(name)
    return s


# ---- reading ----------------------------------------------------------------------------------------------------

def _contact_accounts(db: Database, contact_id: str | None) -> list[str]:
    d = db.crm_contacts.find_one({"_id": contact_id, "deleted": False}, {"record.accounts": 1}) if contact_id else None
    return [a.get("account_id") for a in ((d or {}).get("record") or {}).get("accounts") or [] if a.get("account_id")]


def _visible(a: Actor, s: Spec, doc: dict) -> bool:
    if s.name == "survey_contacts":
        return any(a.grant.sees(acc, "contact") for acc in _contact_accounts(a.db, doc.get("contact_id")))
    return a.grant.sees(doc.get("account_id") or "")


def _require_read(a: Actor, s: Spec) -> None:
    if not can(a.user, s.obj):
        audit(a.db, a.user, "permission_denied", s.obj, None, detail={"action": "read"})
        raise Forbidden(f"You cannot see {s.label.lower()}.")


def get(a: Actor, s: Spec, record_id: str) -> dict:
    _require_read(a, s)
    doc = a.db[s.coll].find_one({"_id": str(record_id)[:64]})
    if doc is None or not _visible(a, s, doc):
        raise LookupError(record_id)
    return doc


def find(a: Actor, s: Spec, account_id: str | None = None, contact_id: str | None = None,
         include_archived: bool = False, updated_since: datetime | None = None, after: str | None = None,
         limit: int = 100, external_id: str | None = None) -> list[dict]:
    """Visible records, oldest id first, `limit` at most MAX_PAGE; `after` continues from an id."""
    _require_read(a, s)
    q: dict = {}
    if s.name == "survey_contacts":
        if contact_id:
            q["contact_id"] = contact_id
    else:
        flt = a.grant.account_filter("account")
        if flt is None:
            return []
        q.update(flt)
        if account_id:
            q["account_id"] = account_id if a.grant.sees(account_id) else "__none__"
    if not include_archived:
        q["archived_at"] = None
    if updated_since:
        q["updated_at"] = {"$gte": updated_since}
    if after:
        q["_id"] = {"$gt": after}
    if external_id:
        q["external_id"] = external_id
    limit = max(1, min(int(limit or 100), MAX_PAGE))
    out = []
    for doc in a.db[s.coll].find(q).sort("_id", 1):
        if s.name == "survey_contacts" and not _visible(a, s, doc):
            continue
        out.append(doc)
        if len(out) >= limit:
            break
    return out


def _iso(v):
    if isinstance(v, datetime):
        return as_utc(v).isoformat().replace("+00:00", "Z")
    return v


def public(s: Spec, doc: dict) -> dict:
    """The record as the API and exports show it."""
    base = {"id": doc["_id"], "version": int(doc.get("version") or 1), "external_id": doc.get("external_id"),
            "archived": bool(doc.get("archived_at")), "archived_at": _iso(doc.get("archived_at")),
            "created_at": _iso(doc.get("created_at")), "updated_at": _iso(doc.get("updated_at"))}
    if s.name == "tasks":
        base.update({k: doc.get(k) for k in ("account_id", "title", "description", "owner_id", "due_date", "priority",
                                             "status", "source")}, completed_at=_iso(doc.get("completed_at")))
    elif s.name == "activities":
        occurred = doc.get("occurred_at")
        base.update(account_id=doc.get("account_id"), type=doc.get("type"), subject=doc.get("subject"),
                    body=doc.get("body"), contact_id=doc.get("contact_id"), author_id=doc.get("user_id"),
                    occurred_on=as_utc(occurred).date().isoformat() if isinstance(occurred, datetime) else None)
    elif s.name == "success_plans":
        base.update({k: doc.get(k) for k in ("account_id", "status", "summary", "owner_id", "source")},
                    progress_pct=success_plans.progress(doc), objectives=len(doc.get("objectives") or []),
                    milestones=len(doc.get("milestones") or []))
    else:
        base.update({k: doc.get(k) for k in ("contact_id", "do_not_survey", "reason", "note")})
    return base


def history(a: Actor, s: Spec, record_id: str, limit: int = 200) -> list[dict]:
    """Audit entries of one record, newest first: actor, source, time, action and changed fields."""
    doc = get(a, s, record_id)
    q: dict = {"object": s.audit_obj, "record_id": doc["_id"]}
    if s.name == "activities":  # activities logged before V2 Phase 11 were audited against their account
        q = {"$or": [q, {"action": "activity_created", "detail.activity_id": doc["_id"]}]}
    return list(a.db.audit_log.find(q, {"_id": 0, "at": 1, "actor_id": 1, "actor_name": 1, "action": 1,
                                        "changes": 1, "source": 1}).sort("at", -1).limit(limit))


# ---- validation -------------------------------------------------------------------------------------------------

def _account(db: Database, account_id) -> dict:
    if not isinstance(account_id, str) or not account_id.strip():
        raise Invalid("Give the account id.")
    d = db.crm_accounts.find_one({"_id": account_id.strip()[:64], "deleted": False})
    if d is None:
        raise Invalid("Account id: no account with that id in this workspace's region.")
    return {"id": d["_id"], **(d.get("record") or {})}


def _date(value, label: str) -> str | None:
    if value in (None, ""):
        return None
    try:
        return date.fromisoformat(str(value).strip()[:10]).isoformat()
    except ValueError:
        raise Invalid(f"{label}: give a date as YYYY-MM-DD.") from None


def _bool(value, label: str) -> bool:
    if isinstance(value, bool):
        return value
    v = str(value).strip().lower()
    if v in ("true", "yes", "1", "y"):
        return True
    if v in ("false", "no", "0", "n"):
        return False
    raise Invalid(f"{label}: give true or false.")


def clean(a: Actor, s: Spec, data: dict, creating: bool) -> dict:
    """The fields of `data` this object takes, checked; unknown fields and fields that cannot change are refused."""
    out: dict = {}
    known = {f.name for f in s.fields}
    unknown = [k for k in data if k not in known and k not in ("id", "version")]
    if unknown:
        raise Invalid(f"Unknown field: {str(unknown[0])[:40]}.")
    for f in s.fields:
        present = f.name in data and data[f.name] not in (None, "")
        if not present:
            if creating and f.required:
                raise Invalid(f"Give the {f.label.lower()}.")
            if f.name in data and not creating and f.updatable and not f.required:
                out[f.name] = None  # clearing an optional field
            continue
        if not creating and not f.updatable:
            raise Invalid(f"{f.label} cannot be changed.")
        v = data[f.name]
        if f.kind in ("text", "longtext"):
            out[f.name] = workflow.clean_text(v, f.label.lower(), f.limit)
        elif f.kind == "id":
            v = str(v).strip()
            if len(v) > f.limit or any(c.isspace() for c in v):
                raise Invalid(f"{f.label}: up to {f.limit} characters, no spaces.")
            out[f.name] = v
        elif f.kind == "enum":
            if v not in f.choices:
                raise Invalid(f"{f.label}: one of {', '.join(f.choices)}.")
            out[f.name] = v
        elif f.kind == "date":
            out[f.name] = _date(v, f.label)
        elif f.kind == "bool":
            out[f.name] = _bool(v, f.label)
        elif f.kind == "person":
            if v not in {p["_id"] for p in workflow.people(a.db)}:
                raise Invalid(f"{f.label}: an active CSP user who can own work.")
            out[f.name] = v
        elif f.kind == "account":
            out[f.name] = _account(a.db, v)["id"]
        elif f.kind == "contact":
            if not a.db.crm_contacts.find_one({"_id": str(v)[:64], "deleted": False}, {"_id": 1}):
                raise Invalid(f"{f.label}: no CRM contact with that id in this workspace's region.")
            out[f.name] = str(v)
    return out


def _version(data: dict) -> int | None:
    v = data.get("version")
    if v in (None, ""):
        return None
    try:
        return int(v)
    except (TypeError, ValueError):
        raise Invalid("Version: give the record's version number.") from None


# ---- permissions ------------------------------------------------------------------------------------------------

def _may_write(a: Actor, s: Spec, account_or_contact: str, record: dict | None, action: str) -> None:
    db, user = a.db, a.user
    if s.name == "survey_contacts":
        if not can(user, s.obj, "write"):
            audit(db, user, "permission_denied", s.obj, record and record["_id"], detail={"action": action})
            raise Forbidden("You cannot change survey preferences.")
        if not any(a.grant.sees(acc, "contact") for acc in _contact_accounts(db, account_or_contact)):
            raise LookupError(account_or_contact)
        return
    if not a.grant.sees(account_or_contact):
        raise LookupError(account_or_contact)
    account = _account(db, account_or_contact)
    if s.name == "tasks" and record is not None:
        tasks._check(db, user, a.grant, record, action)
        tasks._not_imported(db, record)
        return
    if s.name == "success_plans":
        if a.crm is None:
            raise Invalid("Success plans need the CRM connection.")
        success_plans._check(db, user, a.grant, account, success_plans.owner_flag(db, a.crm), action)
        return
    if not can(user, s.obj, "write") or not may_write(db, user, s.obj, account):
        audit(db, user, "permission_denied", s.obj, record["_id"] if record else account["id"],
              detail={"action": action})
        raise Forbidden(f"You cannot change {s.label.lower()} on this account.")


# ---- duplicates -------------------------------------------------------------------------------------------------

def duplicate_of(a: Actor, s: Spec, values: dict) -> tuple[str, dict] | None:
    """('duplicate' | 'possible_duplicate', existing record) or None."""
    db = a.db
    if values.get("external_id"):
        d = db[s.coll].find_one({"external_id": values["external_id"]})
        if d:
            return "duplicate", d
    if s.name == "tasks":
        title = (values.get("title") or "").strip().lower()
        for d in db.tasks.find({"account_id": values["account_id"], "status": "open", "archived_at": None},
                               {"title": 1}):
            if (d.get("title") or "").strip().lower() == title:
                return "possible_duplicate", d
    elif s.name == "activities":
        day = values.get("occurred_on") or utcnow().date().isoformat()
        subject = (values.get("subject") or "").strip().lower()
        for d in db.activities.find({"account_id": values["account_id"], "type": values.get("type"),
                                     "archived_at": None}, {"subject": 1, "occurred_at": 1}):
            when = d.get("occurred_at")
            same_day = isinstance(when, datetime) and as_utc(when).date().isoformat() == day
            if same_day and (d.get("subject") or "").strip().lower() == subject:
                return "possible_duplicate", d
    elif s.name == "success_plans":
        d = db.success_plans.find_one({"account_id": values["account_id"]})
        if d:
            return "duplicate", d
    else:
        d = db.survey_contacts.find_one({"contact_id": values["contact_id"]})
        if d:
            return "duplicate", d
    return None


def _refuse_duplicate(a: Actor, s: Spec, values: dict, allow_duplicate: bool) -> None:
    found = duplicate_of(a, s, values)
    if not found:
        return
    kind, d = found
    if kind == "possible_duplicate" and allow_duplicate:
        return
    if kind == "duplicate":
        why = ("A record with this external id already exists." if values.get("external_id")
               and d.get("external_id") == values.get("external_id") else
               f"This {'account already has a success plan' if s.name == 'success_plans' else 'contact already has a survey preference'}"
               "; update or restore it instead.")
    else:
        why = (f"A likely duplicate exists: {'an open task with the same title on this account' if s.name == 'tasks' else 'an activity of the same type, subject and day on this account'}."
               " Send allow_duplicate to store it anyway.")
    raise Conflict(kind, why, existing_id=d["_id"])


# ---- writes -----------------------------------------------------------------------------------------------------

def _changes(s: Spec, before: dict, after: dict) -> dict:
    out = {}
    for f in s.fields:
        old, new = before.get(f.name), after.get(f.name)
        if old == new:
            continue
        if f.kind == "longtext":
            out[f.name] = {"from": "[text]" if old else None, "to": "[text]" if new else None}
        else:
            out[f.name] = {"from": old, "to": new}
    return out


def _view(s: Spec, doc: dict) -> dict:
    """The record's fields as this module names them (activities keep `occurred_at`, read as a day)."""
    if s.name == "activities":
        when = doc.get("occurred_at")
        return {**doc, "occurred_on": as_utc(when).date().isoformat() if isinstance(when, datetime) else None}
    return doc


def create(a: Actor, s: Spec, data: dict, allow_duplicate: bool = False) -> dict:
    values = clean(a, s, data, creating=True)
    key = values.get("contact_id") if s.name == "survey_contacts" else values["account_id"]
    _may_write(a, s, key, None, "create")
    _refuse_duplicate(a, s, values, allow_duplicate)
    db, user, now = a.db, a.user, utcnow()
    try:
        if s.name == "tasks":
            if values.get("status") not in (None, "open"):
                raise Invalid("Status: a new task is open.")
            owner = values.get("owner_id") or (None if user.is_api_key else user.id)
            due = date.fromisoformat(values["due_date"]) if values.get("due_date") else None
            doc = tasks.create(db, values["account_id"], values["title"], owner, due, values.get("priority") or "normal",
                               values.get("description") or "", created_by=user.id, audit_user=user)
            extra = {"version": 1, "external_id": values.get("external_id")}
            if not values.get("external_id"):
                extra.pop("external_id")
            db.tasks.update_one({"_id": doc["_id"]}, {"$set": extra})
            rid = doc["_id"]
        elif s.name == "activities":
            day = date.fromisoformat(values["occurred_on"]) if values.get("occurred_on") else utcnow().date()
            if day > utcnow().date():
                raise Invalid("Date: log activities that have happened; plan future work as a task.")
            if values.get("contact_id") and values["account_id"] not in _contact_accounts(db, values["contact_id"]):
                raise Invalid("Contact id: the contact does not belong to this account.")
            account = _account(db, values["account_id"])
            occurred = now if day == now.date() else datetime.combine(day, time(12), tzinfo=timezone.utc)
            rid = new_id("act")
            doc = {"_id": rid, "account_id": account["id"], "type": values["type"], "subject": values["subject"],
                   "body": values.get("body") or "", "occurred_at": occurred, "user_id": user.id,
                   "contact_id": values.get("contact_id"), "created_at": now, "updated_at": now, "version": 1,
                   "data_region": account.get("data_region")}
            if values.get("external_id"):
                doc["external_id"] = values["external_id"]
            db.activities.insert_one(doc)
            audit(db, user, "activity_created", s.audit_obj, rid,
                  changes=_changes(s, {}, {k: v for k, v in values.items()}), detail={"account_id": account["id"]})
            from . import intelligence
            from .health import enqueue
            enqueue(db, account["id"], f"{values['type']} logged")
            intelligence.enqueue(db, account["id"], f"{values['type']} logged")
        elif s.name == "success_plans":
            base = success_plans._base(db, values["account_id"], user if not user.is_api_key else None)
            base.update(status=values.get("status") or "draft", summary=values.get("summary"),
                        owner_id=values.get("owner_id") or base.get("owner_id"))
            if base["owner_id"] is None:
                raise Invalid("Owner (CSP user id): give the plan's owner.")
            if values.get("external_id"):
                base["external_id"] = values["external_id"]
            rid = success_plans._commit(db, user, values["account_id"], None, base, "created", None, now)["_id"]
        else:
            rid = new_id("scp")
            doc = {"_id": rid, "contact_id": values["contact_id"],
                   "do_not_survey": values.get("do_not_survey", True), "reason": values.get("reason") or "asked",
                   "note": values.get("note"), "created_at": now, "created_by": user.id, "updated_at": now,
                   "updated_by": user.id, "version": 1, "archived_at": None}
            if values.get("external_id"):
                doc["external_id"] = values["external_id"]
            db.survey_contacts.insert_one(doc)
            audit(db, user, "survey_contact_created", s.audit_obj, rid, changes=_changes(s, {}, doc),
                  detail={"contact_id": values["contact_id"]})
    except DuplicateKeyError:  # a concurrent create with the same external id or contact
        found = duplicate_of(a, s, values)
        raise Conflict("duplicate", "A record with this external id already exists.",
                       existing_id=found[1]["_id"] if found else None) from None
    return db[s.coll].find_one({"_id": rid})


def _check_version(doc: dict, expected: int | None) -> None:
    current = int(doc.get("version") or 1)
    if expected is not None and expected != current:
        raise Conflict("version_conflict", "The record changed since you read it. Read it again and retry.",
                       existing_id=doc["_id"], current_version=current)


def _key(s: Spec, doc: dict) -> str:
    return doc["contact_id"] if s.name == "survey_contacts" else doc["account_id"]


def update(a: Actor, s: Spec, record_id: str, data: dict) -> dict:
    doc = get(a, s, record_id)
    expected = _version(data)
    values = clean(a, s, {k: v for k, v in data.items() if k not in ("id", "version")}, creating=False)
    _may_write(a, s, _key(s, doc), doc, "update")
    if doc.get("archived_at"):
        raise Conflict("archived", f"This {s.singular} is archived. Restore it before changing it.", doc["_id"])
    _check_version(doc, expected)
    if "external_id" in values and not values["external_id"]:
        values.pop("external_id")  # an empty cell or field leaves it: a stored null would collide in the unique index
    if values.get("external_id") and values["external_id"] != doc.get("external_id"):
        if doc.get("external_id"):
            raise Invalid("External id cannot be changed once set.")
        other = a.db[s.coll].find_one({"external_id": values["external_id"]}, {"_id": 1})
        if other:
            raise Conflict("duplicate", "A record with this external id already exists.", other["_id"])
    db, user, now = a.db, a.user, utcnow()
    before = _view(s, doc)
    if s.name == "success_plans":
        new = copy.deepcopy(doc)
        for k in ("status", "summary", "owner_id", "external_id"):
            if k in values:
                new[k] = values[k]
        if not new.get("status"):
            raise Invalid("Status: one of " + ", ".join(success_plans.PLAN_STATUSES) + ".")
        if not new.get("owner_id"):
            raise Invalid("Owner (CSP user id): the plan needs an owner.")
        success_plans._commit(db, user, doc["account_id"], doc, new, "updated", doc.get("version"), now)
        return db.success_plans.find_one({"_id": doc["_id"]})
    sets: dict = {}
    if s.name == "tasks":
        status = values.pop("status", None)
        if status and status != doc["status"]:
            if doc["status"] != "open":
                raise Invalid("Status: this task is already closed.")
            if status == "done":
                blocking = list(db.tasks.find({"_id": {"$in": doc.get("depends_on") or []}, "status": "open"},
                                              {"title": 1}))
                if blocking:
                    raise Invalid("Finish these first: " + ", ".join(t["title"] for t in blocking) + ".")
                sets.update(status="done", completed_at=now, completed_by=user.id)
            elif status == "cancelled":
                sets.update(status="cancelled", completed_at=now, completed_by=user.id)
        sets.update(values)
    elif s.name == "activities":
        if "occurred_on" in values:
            day = date.fromisoformat(values.pop("occurred_on")) if values.get("occurred_on") else None
            if day is None:
                raise Invalid("Date: an activity keeps its date.")
            if day > now.date():
                raise Invalid("Date: log activities that have happened; plan future work as a task.")
            sets["occurred_at"] = datetime.combine(day, time(12), tzinfo=timezone.utc)
        if values.get("contact_id") and doc["account_id"] not in _contact_accounts(db, values["contact_id"]):
            raise Invalid("Contact id: the contact does not belong to this account.")
        if "type" in values and values["type"] is None or "subject" in values and values["subject"] is None:
            raise Invalid("Type and subject are required.")
        sets.update(values)
    else:
        if "do_not_survey" in values and values["do_not_survey"] is None:
            values["do_not_survey"] = True
        if "reason" in values and values["reason"] is None:
            values["reason"] = "asked"
        sets.update(values)
    after = _view(s, {**doc, **sets})
    changes = _changes(s, before, after)
    if not changes and "completed_at" not in sets:
        return doc  # nothing changed: no new version
    sets.update(updated_at=now, updated_by=user.id)
    res = db[s.coll].update_one({"_id": doc["_id"], "version": doc.get("version")} if doc.get("version") else
                                {"_id": doc["_id"], "version": {"$exists": False}},
                                {"$set": sets, "$inc": {"version": 1}} if doc.get("version") else
                                {"$set": {**sets, "version": 2}})
    if not res.modified_count:
        raise Conflict("version_conflict", "The record changed since you read it. Read it again and retry.", doc["_id"])
    action = {"done": "task_completed", "cancelled": "task_cancelled"}.get(sets.get("status")) or f"{s.audit_obj}_updated"
    audit(db, user, action, s.audit_obj, doc["_id"], changes=changes, detail={"version": int(doc.get("version") or 1) + 1})
    if s.name == "tasks" and sets.get("status") in ("done", "cancelled"):
        from . import executions
        executions.on_task_closed(db, db.tasks.find_one({"_id": doc["_id"]}), now)
    return db[s.coll].find_one({"_id": doc["_id"]})


def set_archived(a: Actor, s: Spec, record_id: str, archived: bool, version: int | None = None) -> dict:
    doc = get(a, s, record_id)
    _may_write(a, s, _key(s, doc), doc, "archive" if archived else "restore")
    if bool(doc.get("archived_at")) == archived:
        raise Invalid(f"This {s.singular} is {'already archived' if archived else 'not archived'}.")
    _check_version(doc, version)
    db, user, now = a.db, a.user, utcnow()
    sets = {"archived_at": now if archived else None, "archived_by": user.id if archived else None,
            "updated_at": now, "updated_by": user.id}
    res = db[s.coll].update_one({"_id": doc["_id"], "version": doc.get("version")} if doc.get("version") else
                                {"_id": doc["_id"], "version": {"$exists": False}},
                                {"$set": sets, "$inc": {"version": 1}} if doc.get("version") else
                                {"$set": {**sets, "version": 2}})
    if not res.modified_count:
        raise Conflict("version_conflict", "The record changed since you read it. Read it again and retry.", doc["_id"])
    audit(db, user, f"{s.audit_obj}_{'archived' if archived else 'restored'}", s.audit_obj, doc["_id"],
          changes={"archived": {"from": not archived, "to": archived}})
    return db[s.coll].find_one({"_id": doc["_id"]})


def contact_label(db: Database, contact_id: str) -> str:
    return survey_sends.contact_name(db, contact_id)
