"""Saved views and default dashboards (guide Phase 10; PRD 4 and 18).

A saved view is a named set of report or dashboard filters. It stores **filters only**, never results, and
always runs with the viewer's own CRM grant: sharing a view never shares its author's access.

* Everyone with `saved_view` write keeps up to 50 private views.
* CS leaders and CS Ops may also share a view with everyone ("Shared"); only they may change or delete it.
* Each person may pick one default per page (the dashboard or a report); it opens when the page is opened
  without filters.
"""
from __future__ import annotations

import re

from pymongo.database import Database

from ..audit import audit
from ..db import new_id, utcnow
from ..security import FULL_ACCESS_ROLES, CurrentUser, Forbidden, can, require
from . import reports

MAX_VIEWS = 50
SHARE_ROLES = FULL_ACCESS_ROLES  # CSP-D-170
TARGETS = ("dashboard", *reports.BY_KEY)
_NAME = re.compile(r"^[^\x00-\x1f<>]{1,80}$")


class Invalid(Exception):
    pass


def may_share(user: CurrentUser) -> bool:
    return user.role in SHARE_ROLES or user.is_admin


def _check_target(user: CurrentUser, target: str) -> None:
    if target not in TARGETS:
        raise Invalid("Unknown page for a saved view.")
    if target != "dashboard" and not can(user, reports.BY_KEY[target].permission):
        raise Forbidden()


def visible(db: Database, user: CurrentUser, target: str) -> list[dict]:
    """The person's own views and shared views for one page, defaults first."""
    default = default_for(db, user, target)
    views = list(db.saved_views.find({"target": target, "$or": [{"owner_id": user.id}, {"shared": True}]})
                 .sort([("name", 1)]))
    for v in views:
        v["is_default"] = bool(default and default["_id"] == v["_id"])
        v["mine"] = v["owner_id"] == user.id
        v["can_edit"] = v["mine"] or (v["shared"] and may_share(user))
    return sorted(views, key=lambda v: (not v["is_default"], not v["mine"], v["name"].lower()))


def get_for(db: Database, user: CurrentUser, view_id: str) -> dict | None:
    v = db.saved_views.find_one({"_id": view_id})
    if not v or not (v["owner_id"] == user.id or v.get("shared")):
        return None
    if v["target"] != "dashboard" and not can(user, reports.BY_KEY[v["target"]].permission):
        return None
    return v


def save(db: Database, user: CurrentUser, target: str, name: str, params, shared: bool = False,
         make_default: bool = False) -> dict:
    """Save the current filters as a view. The filters are parsed again, so only known, valid values stay."""
    require(db, user, "saved_view", "write")
    _check_target(user, target)
    name = (name or "").strip()
    if not _NAME.match(name):
        raise Invalid("Give the view a name of up to 80 characters (no < or >).")
    if shared and not may_share(user):
        audit(db, user, "permission_denied", "saved_view", None, detail={"action": "share"})
        raise Forbidden()
    if db.saved_views.count_documents({"owner_id": user.id}) >= MAX_VIEWS:
        raise Invalid(f"You already have {MAX_VIEWS} saved views. Delete one first.")
    if db.saved_views.find_one({"owner_id": user.id, "target": target, "name": name}):
        raise Invalid("You already have a view with that name on this page.")
    filters = reports.to_params(reports.parse_filters(params))
    for k in ("start", "end"):  # keep a relative range unless the person chose dates
        if not params.get(k):
            filters.pop(k, None)
    now = utcnow()
    doc = {"_id": new_id("svw"), "owner_id": user.id, "owner_name": user.name, "target": target, "name": name,
           "filters": filters, "shared": bool(shared), "created_at": now, "updated_at": now}
    db.saved_views.insert_one(doc)
    audit(db, user, "saved_view_created", "saved_view", doc["_id"],
          detail={"target": target, "shared": doc["shared"], **{f"filter_{k}": v for k, v in filters.items()}})
    if make_default:
        set_default(db, user, target, doc["_id"])
    return doc


def delete(db: Database, user: CurrentUser, view_id: str) -> None:
    v = db.saved_views.find_one({"_id": view_id})
    if not v:
        raise Invalid("That view no longer exists.")
    if not (v["owner_id"] == user.id or (v.get("shared") and may_share(user))):
        audit(db, user, "permission_denied", "saved_view", view_id, detail={"action": "delete"})
        raise Forbidden()
    db.saved_views.delete_one({"_id": view_id})
    db.user_preferences.update_many({f"default_views.{v['target']}": view_id},
                                    {"$unset": {f"default_views.{v['target']}": ""}})
    audit(db, user, "saved_view_deleted", "saved_view", view_id, detail={"target": v["target"]})


def set_default(db: Database, user: CurrentUser, target: str, view_id: str | None) -> None:
    """Make a view the person's default for its page; None clears the default."""
    _check_target(user, target)
    if view_id:
        v = get_for(db, user, view_id)
        if not v or v["target"] != target:
            raise Invalid("That view is not available for this page.")
        db.user_preferences.update_one({"_id": user.id}, {"$set": {f"default_views.{target}": view_id}},
                                       upsert=True)
    else:
        db.user_preferences.update_one({"_id": user.id}, {"$unset": {f"default_views.{target}": ""}})
    audit(db, user, "default_view_set", "saved_view", view_id, detail={"target": target})


def filters_for(db: Database, user: CurrentUser, target: str, params) -> tuple[dict, dict | None]:
    """Filters for a page: `?view=` opens a view; `?clear=1` resets; with no filter in the query string the
    person's default view for the page applies (if any); otherwise the query string."""
    if params.get("clear"):
        return reports.parse_filters({}), None
    view = None
    if params.get("view"):
        view = get_for(db, user, params["view"])
    elif not any(k in params for k in reports.FILTER_KEYS):
        view = default_for(db, user, target)
    if view:
        return reports.parse_filters(view["filters"]), view
    return reports.parse_filters(params), None


def default_for(db: Database, user: CurrentUser, target: str) -> dict | None:
    pref = db.user_preferences.find_one({"_id": user.id}) or {}
    vid = (pref.get("default_views") or {}).get(target)
    return get_for(db, user, vid) if vid else None
