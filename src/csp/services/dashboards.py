"""V2 Phase 4: the Dashboard Builder (V2 PRD §5.6; architecture §11.1, §11.4; CSP-D-134 to CSP-D-138).

**Definitions are configuration.** Each dashboard is an instance of the multi-instance configuration type
`dashboard` (`dashboard:<id>`) in the shared lifecycle (`csp.config_studio`): every save validates the definition,
runs its test (the preview), publishes it as an immutable version and activates it; earlier versions can be
restored (a new activation, never a rewrite); archiving and restoring are activations too. Definitions are changed
only in the tenant's home region and copied to every regional database by the publish fan-out (CSP-D-113,
CSP-D-131), so every regional cell can show them while reading only its own database.

A definition holds layout and filters only: a name, a description, its owner, who it is shared with, account
filters, and up to `MAX_WIDGETS` widgets. A widget names a metric from the catalog (`services/metrics.py`), a
visualisation from `VISUALISATIONS`, a size, an optional title and the metric's own options. Nothing in it is a
field name, a query or an expression.

**Sharing never shares access** (CSP-D-136). A personal dashboard is seen only by its owner. A shared one is seen by
the audience it names (everyone in the tenant, roles, CS teams). Sharing, editing a shared dashboard and choosing
the role and team defaults (the `dashboard_defaults` configuration) need `dashboard_library` write. Whoever opens a
dashboard, each widget runs as that person: their role and CRM grant, never the owner's.
"""
from __future__ import annotations

import copy
import re
import time
from dataclasses import dataclass
from datetime import datetime
from urllib.parse import urlencode

from pymongo.database import Database

from ..access import Grant
from ..audit import audit
from ..config_studio import lifecycle, registry
from ..db import new_id, utcnow
from ..log import get_logger
from ..security import ROLES, CurrentUser, Forbidden, can, require
from . import Invalid, metrics, reports
from .metrics import DISTRIBUTION, GROUPS, SERIES, VALUE

logger = get_logger("csp.dashboards")

TYPE = "dashboard"
DEFAULTS_KEY = "dashboard_defaults"
MAX_WIDGETS = 12
MAX_OWNED = 50  # dashboards one person owns, archived included
MAX_TENANT = 500  # dashboards in a tenant, archived included
MAX_TEAMS = 50
SLOW_MS = 2000
SIZES = {"small": "Small (a quarter of the width)", "medium": "Medium (half)", "large": "Large (full width)"}
VISIBILITY = {"personal": "Personal: only you", "shared": "Shared"}
_TEXT = re.compile(r"^[^\x00-\x1f<>]*$")
_ID = re.compile(r"^[A-Za-z0-9_\-]{1,64}$")
_WIDGET_ID = re.compile(r"^w_[a-z0-9]{6,16}$")
TOP_KEYS = {"name", "description", "owner_id", "visibility", "audience", "filters", "widgets"}
AUDIENCE_KEYS = {"everyone", "roles", "teams"}
WIDGET_KEYS = {"id", "metric", "viz", "size", "title", "group_by", "options"}


@dataclass(frozen=True)
class Visualisation:
    key: str
    title: str
    description: str
    shapes: tuple[str, ...]
    sizes: tuple[str, ...]


VISUALISATIONS: tuple[Visualisation, ...] = (
    Visualisation("number", "Number", "One figure, large, with its period.", (VALUE,), ("small", "medium")),
    Visualisation("bar", "Bar chart", "A horizontal bar for each group, status or period, with its value written "
                  "beside it.", (GROUPS, SERIES, DISTRIBUTION), ("medium", "large")),
    Visualisation("trend", "Trend", "A column for each reporting period, oldest first, with the values in a table.",
                  (SERIES,), ("medium", "large")),
    Visualisation("table", "Table", "The figures as a table.", (VALUE, GROUPS, SERIES, DISTRIBUTION),
                  ("small", "medium", "large")),
    Visualisation("status_mix", "Health status mix", "Each health status with its icon, its word and its count.",
                  (DISTRIBUTION, GROUPS), ("small", "medium", "large")),
)
VIZ = {v.key: v for v in VISUALISATIONS}


def widget_shape(m: metrics.Metric, viz: str, group_by: str = "") -> str:
    """What a widget computes: a series for a trend, groups when grouped, a distribution for the health mix,
    otherwise one value."""
    if viz == "trend":
        return SERIES
    if group_by:
        return GROUPS
    if m.unit == "distribution":
        return DISTRIBUTION
    return VALUE


# ---- validation (no database: the lifecycle's typed and domain checks) -------------------------------------

def _text(value, limit: int, required: bool = False) -> str | None:
    if not isinstance(value, str) or len(value) > limit or not _TEXT.match(value):
        return f"Use up to {limit} characters, without < or >."
    if required and not value.strip():
        return "Give it a name."
    return None


def _filter_ok(key: str, value) -> bool:
    if not isinstance(value, str) or not value:
        return False
    return reports.parse_filters({key: value}).get(key) == value


def validate_widget(w, path: str) -> list[dict]:
    errors: list[dict] = []

    def err(field: str, message: str) -> None:
        errors.append({"field": f"{path}.{field}" if field else path, "message": message})

    if not isinstance(w, dict):
        return [{"field": path, "message": "A widget must be a set of named settings."}]
    for k in sorted(set(w) - WIDGET_KEYS):
        err(k, f"{k} is not a widget setting.")
    if not isinstance(w.get("id"), str) or not _WIDGET_ID.match(w["id"]):
        err("id", "The widget id is not valid.")
    m = metrics.BY_ID.get(w.get("metric")) if isinstance(w.get("metric"), str) else None
    if m is None:
        err("metric", "Choose a metric from the catalog.")
        return errors
    viz = VIZ.get(w.get("viz")) if isinstance(w.get("viz"), str) else None
    if viz is None:
        err("viz", "Choose a visualisation from the catalog.")
        return errors
    if w.get("size") not in viz.sizes:
        err("size", f"{viz.title} widgets can be {', '.join(viz.sizes)}.")
    if (msg := _text(w.get("title", ""), 80)) is not None:
        err("title", msg)
    group_by = w.get("group_by", "")
    if group_by and group_by not in m.dimensions:
        err("group_by", f"{m.title} cannot be grouped that way.")
    opts = w.get("options", {})
    if not isinstance(opts, dict):
        err("options", "Options must be a set of named settings.")
        return errors
    for k in sorted(opts):
        if k not in m.options:
            err(f"options.{k}", f"{k} is not an option of {m.title}.")
        elif opts[k] not in metrics.OPTION_VALUES[k]:
            err(f"options.{k}", f"{metrics.OPTION_LABELS[k]} must be one of "
                                f"{', '.join(str(v) for v in metrics.OPTION_VALUES[k])}.")
    shape = widget_shape(m, viz.key, group_by)
    if shape not in m.shapes:
        err("viz", {SERIES: f"{m.title} has no trend over periods.", GROUPS: f"{m.title} cannot be grouped."}.get(
            shape, f"{m.title} needs a group for a {viz.title.lower()}."))
    elif shape not in viz.shapes:
        err("viz", f"A {viz.title.lower()} cannot show {m.title} this way."
                   + (" Choose a group, or use Trend." if viz.key == "bar" and shape == VALUE else ""))
    if viz.key == "status_mix" and m.unit != "distribution":
        err("viz", "The health status mix shows the health distribution only.")
    if opts.get("regions") == "all":
        if not m.cross_region:
            err("options.regions", f"A combined figure across regions is not approved for {m.title}.")
        elif shape not in (VALUE, DISTRIBUTION):
            err("options.regions", "Combined figures across regions cannot be grouped or shown as a trend.")
    return errors


def validate_dashboard(p: dict) -> tuple[list[dict], list[dict]]:
    errors: list[dict] = []
    warnings: list[dict] = []

    def err(field: str, message: str) -> None:
        errors.append({"field": field, "message": message})

    for k in sorted(set(p) - TOP_KEYS):
        err(k, f"{k} is not a dashboard setting.")
    if (msg := _text(p.get("name"), 80, required=True)) is not None:
        err("name", msg)
    if (msg := _text(p.get("description", ""), 300)) is not None:
        err("description", msg)
    if not isinstance(p.get("owner_id"), str) or not _ID.match(p["owner_id"]):
        err("owner_id", "The dashboard has no valid owner.")
    vis = p.get("visibility")
    if vis not in VISIBILITY:
        err("visibility", "Choose personal or shared.")
    aud = p.get("audience")
    if not isinstance(aud, dict) or set(aud) != AUDIENCE_KEYS:
        err("audience", "Say who the dashboard is shared with.")
    else:
        roles, teams = aud.get("roles"), aud.get("teams")
        if not isinstance(aud.get("everyone"), bool):
            err("audience.everyone", "Say whether everyone in the tenant may open it.")
        if not isinstance(roles, list) or any(r not in ROLES for r in roles) or len(set(roles)) != len(roles):
            err("audience.roles", "Choose roles from the list.")
        if (not isinstance(teams, list) or len(teams) > MAX_TEAMS
                or any(not isinstance(t, str) or not _ID.match(t) for t in teams) or len(set(teams)) != len(teams)):
            err("audience.teams", f"Choose up to {MAX_TEAMS} CS teams from the list.")
        if not errors:
            anyone = aud["everyone"] or roles or teams
            if vis == "personal" and anyone:
                err("audience", "A personal dashboard is not shared with anyone.")
            if vis == "shared" and not anyone:
                err("audience", "Choose who the shared dashboard is for: everyone, roles or CS teams.")
    flt = p.get("filters")
    if not isinstance(flt, dict):
        err("filters", "Filters must be a set of named settings.")
    else:
        for k in sorted(flt):
            if k not in reports.ACCOUNT_FILTERS:
                err(f"filters.{k}", f"{k} is not a dashboard filter.")
            elif not _filter_ok(k, flt[k]):
                err(f"filters.{k}", "This filter value is not valid.")
    ws = p.get("widgets")
    if not isinstance(ws, list):
        err("widgets", "Widgets must be a list.")
    else:
        if len(ws) > MAX_WIDGETS:
            err("widgets", f"A dashboard holds at most {MAX_WIDGETS} widgets.")
        ids = [w.get("id") for w in ws if isinstance(w, dict)]
        if len(set(ids)) != len(ids):
            err("widgets", "Two widgets have the same id.")
        for i, w in enumerate(ws[:MAX_WIDGETS]):
            errors += validate_widget(w, f"widgets.{i}")
        if not ws:
            warnings.append({"field": "widgets", "message": "The dashboard has no widgets yet."})
    return errors, warnings


def preview_dashboard(db: Database, draft: dict, current: dict | None, grant: Grant | None) -> dict:
    """The test step: the CS teams it names exist here, and what changes (counts only)."""
    teams = (draft.get("audience") or {}).get("teams") or []
    known = {t["_id"] for t in db.cs_teams.find({"_id": {"$in": teams}}, {"_id": 1})}
    missing = [t for t in teams if t not in known]
    if missing:
        raise lifecycle.ConfigInvalid("A CS team it is shared with does not exist.",
                                      [{"field": "audience.teams", "message": "Choose CS teams from the list."}])
    cur = current or {}
    return {"figures": [{"label": "Widgets", "active": len(cur.get("widgets") or []),
                         "draft": len(draft.get("widgets") or [])}], "region_only": True}


def _blank() -> dict:
    return {"name": "New dashboard", "description": "", "owner_id": "nobody", "visibility": "personal",
            "audience": {"everyone": False, "roles": [], "teams": []}, "filters": {}, "widgets": []}


# ---- access ---------------------------------------------------------------------------------------------------

def user_teams(db: Database, user: CurrentUser) -> set[str]:
    return {t["_id"] for t in db.cs_teams.find({"$or": [{"manager_id": user.id}, {"member_ids": user.id}]},
                                                {"_id": 1})}


def may_edit(user: CurrentUser, p: dict) -> bool:
    if not can(user, TYPE, "write"):
        return False
    if p.get("visibility") == "shared":
        return can(user, "dashboard_library", "write")
    return p.get("owner_id") == user.id


def may_view(db: Database, user: CurrentUser, p: dict, archived: bool = False, teams: set[str] | None = None) -> bool:
    if not can(user, TYPE):
        return False
    if p.get("owner_id") == user.id or (archived and may_edit(user, p)):
        return True
    if archived or p.get("visibility") != "shared":
        return False
    aud = p.get("audience") or {}
    teams = user_teams(db, user) if teams is None else teams
    return bool(aud.get("everyone") or user.role in (aud.get("roles") or []) or teams & set(aud.get("teams") or []))


def _authorize(db: Database, user: CurrentUser, key: str, action: str) -> None:
    """The lifecycle's instance-level check: only someone who may edit a dashboard changes it."""
    p = lifecycle.active(db, key)["payload"]
    if p is not None and not may_edit(user, p):
        audit(db, user, "permission_denied", TYPE, key, detail={"action": action})
        raise Forbidden()


# ---- the two configuration types ------------------------------------------------------------------------------

DASHBOARD_FIELDS = (("name", "Name"), ("description", "Description"), ("visibility", "Visibility"),
                    ("audience.everyone", "Shared with everyone"), ("audience.roles", "Shared with roles"),
                    ("audience.teams", "Shared with CS teams"), ("filters", "Filters"), ("widgets", "Widgets"))


def _defaults_from_form(form: dict) -> dict:
    roles = {r: str(form.get(f"role.{r}") or "") for r in ROLES if form.get(f"role.{r}")}
    teams = {k[5:]: str(v) for k, v in form.items() if k.startswith("team.") and v}
    return {"roles": roles, "teams": teams}


def validate_defaults(p: dict) -> tuple[list[dict], list[dict]]:
    errors = []
    for k in sorted(set(p) - {"roles", "teams"}):
        errors.append({"field": k, "message": f"{k} is not a dashboard default."})
    for part, ok in (("roles", lambda k: k in ROLES), ("teams", lambda k: bool(_ID.match(k)))):
        v = p.get(part)
        if not isinstance(v, dict):
            errors.append({"field": part, "message": "Defaults must be a set of named settings."})
            continue
        for k, did in v.items():
            if not isinstance(k, str) or not ok(k) or not isinstance(did, str) or not re.match(r"^[a-z0-9_]{4,40}$",
                                                                                                did):
                errors.append({"field": f"{part}.{k}", "message": "Choose a shared dashboard from the list."})
    return errors, []


def preview_defaults(db: Database, draft: dict, current: dict | None, grant: Grant | None) -> dict:
    """The test step: each default is a shared, unarchived dashboard whose audience includes that role or team."""
    found = {d["id"]: d for d in shared_dashboards(db)}
    errors = []
    for part in ("roles", "teams"):
        for k, did in (draft.get(part) or {}).items():
            d = found.get(did)
            aud = (d or {}).get("audience") or {}
            if d is None:
                errors.append({"field": f"{part}.{k}", "message": "That dashboard is not a shared dashboard."})
            elif not (aud.get("everyone") or k in (aud.get(part) or [])):
                errors.append({"field": f"{part}.{k}", "message": f"“{d['name']}” is not shared with {k}."})
    if errors:
        raise lifecycle.ConfigInvalid(errors[0]["message"], errors)
    cur = current or {}
    return {"figures": [{"label": "Roles with a default", "active": len(cur.get("roles") or {}),
                         "draft": len(draft.get("roles") or {})},
                        {"label": "CS teams with a default", "active": len(cur.get("teams") or {}),
                         "draft": len(draft.get("teams") or {})}]}


def _register() -> None:
    registry.register(registry.ConfigType(
        key=TYPE, title="Dashboard", permission=TYPE, schema_version=1, fields=DASHBOARD_FIELDS, defaults=_blank,
        from_form=lambda form: form, validate=validate_dashboard, preview=preview_dashboard, page="/dashboards",
        multi=True, authorize=_authorize, max_bytes=64_000))
    registry.register(registry.ConfigType(
        key=DEFAULTS_KEY, title="Dashboard defaults", permission="dashboard_library", schema_version=1,
        fields=(("roles", "Default dashboard by role"), ("teams", "Default dashboard by CS team")),
        defaults=lambda: {"roles": {}, "teams": {}}, from_form=_defaults_from_form, validate=validate_defaults,
        preview=preview_defaults, page="/dashboards"))


_register()


# ---- reading ----------------------------------------------------------------------------------------------------

def key_of(dashboard_id: str) -> str:
    return registry.instance_id(registry.get_type(TYPE), dashboard_id)


def _entry(cur: dict, config_id: str) -> dict:
    p = cur["payload"]
    return {"id": config_id.split(":", 1)[1], "key": config_id, **p, "archived": bool((cur["activation"] or {})
            .get("archived")), "version": cur["version"], "activation": cur["activation"]}


def _all(db: Database) -> list[dict]:
    return [_entry(c, c["config_id"]) for c in lifecycle.instances(db, TYPE, MAX_TENANT)]


def shared_dashboards(db: Database) -> list[dict]:
    return sorted((d for d in _all(db) if d["visibility"] == "shared" and not d["archived"]),
                  key=lambda d: d["name"].lower())


def listing(db: Database, user: CurrentUser) -> dict:
    """The dashboards this person may open: their own, those shared with them, and archived ones they may
    restore. Never another person's personal dashboard."""
    require(db, user, TYPE)
    teams = user_teams(db, user)
    out: dict[str, list[dict]] = {"mine": [], "shared": [], "archived": []}
    for d in _all(db):
        if not may_view(db, user, d, d["archived"], teams):
            continue
        d["can_edit"] = may_edit(user, d)
        if d["archived"]:
            out["archived"].append(d)
        elif d["owner_id"] == user.id:
            out["mine"].append(d)
        else:
            out["shared"].append(d)
    for v in out.values():
        v.sort(key=lambda d: d["name"].lower())
    return out


def get(db: Database, user: CurrentUser, dashboard_id: str) -> dict:
    """One dashboard the person may open. LookupError (404) otherwise, never saying why."""
    require(db, user, TYPE)
    try:
        key = key_of(dashboard_id)
    except LookupError:
        raise LookupError(dashboard_id) from None
    cur = lifecycle.active(db, key)
    if cur["payload"] is None:
        raise LookupError(dashboard_id)
    d = _entry(cur, key)
    if not may_view(db, user, d, d["archived"]):
        raise LookupError(dashboard_id)
    d["can_edit"] = may_edit(user, d)
    return d


def owner_name(db: Database, owner_id: str) -> str:
    u = db.users.find_one({"_id": owner_id}, {"name": 1})
    return u["name"] if u else "A former user"


# ---- changing --------------------------------------------------------------------------------------------------

STARTERS: dict[str, dict] = {
    "executive": {"name": "Executive overview", "description": "Revenue retention, health and renewals.",
                  "widgets": [
                      {"metric": "arr", "viz": "number", "size": "small"},
                      {"metric": "grr", "viz": "number", "size": "small"},
                      {"metric": "nrr", "viz": "number", "size": "small"},
                      {"metric": "renewals_due", "viz": "number", "size": "small"},
                      {"metric": "health_distribution", "viz": "status_mix", "size": "medium"},
                      {"metric": "arr", "viz": "trend", "size": "medium"},
                      {"metric": "arr_at_risk", "viz": "number", "size": "small"},
                      {"metric": "churn_arr", "viz": "number", "size": "small"},
                  ]},
    "retention": {"name": "Revenue retention", "description": "GRR, NRR and what moved ARR, by period and segment.",
                  "widgets": [
                      {"metric": "grr", "viz": "trend", "size": "medium"},
                      {"metric": "nrr", "viz": "trend", "size": "medium"},
                      {"metric": "expansion_arr", "viz": "number", "size": "small"},
                      {"metric": "contraction_arr", "viz": "number", "size": "small"},
                      {"metric": "churn_arr", "viz": "number", "size": "small"},
                      {"metric": "churned_logos", "viz": "number", "size": "small"},
                      {"metric": "arr", "viz": "bar", "size": "large", "group_by": "segment"},
                  ]},
    "portfolio": {"name": "Portfolio health", "description": "Accounts, health by CSM, renewals and open work.",
                  "widgets": [
                      {"metric": "customer_accounts", "viz": "number", "size": "small"},
                      {"metric": "at_risk_accounts", "viz": "number", "size": "small"},
                      {"metric": "renewals_due", "viz": "number", "size": "small"},
                      {"metric": "overdue_tasks", "viz": "number", "size": "small"},
                      {"metric": "health_distribution", "viz": "table", "size": "large", "group_by": "csm"},
                      {"metric": "open_playbooks", "viz": "number", "size": "small"},
                      {"metric": "open_success_plans", "viz": "number", "size": "small"},
                      {"metric": "nps", "viz": "number", "size": "small"},
                      {"metric": "csat", "viz": "number", "size": "small"},
                  ]},
}


def new_widget(metric: str, viz: str, size: str, title: str = "", group_by: str = "",
               options: dict | None = None) -> dict:
    return {"id": "w_" + new_id("w").split("_", 1)[1][:10], "metric": metric, "viz": viz, "size": size,
            "title": title, "group_by": group_by, "options": dict(options or {})}


def _owned(db: Database, user: CurrentUser) -> int:
    return sum(1 for d in _all(db) if d["owner_id"] == user.id)


def create(db: Database, user: CurrentUser, name: str, starter: str = "", copy_of: str = "",
           grant: Grant | None = None) -> str:
    """A new personal dashboard: blank, from a starter template, or a copy of one the person may open. Returns
    its id."""
    require(db, user, TYPE, "write")
    everything = _all(db)
    if len(everything) >= MAX_TENANT:
        raise Invalid(f"This tenant already has {MAX_TENANT} dashboards. Archive or remove some first.")
    if sum(1 for d in everything if d["owner_id"] == user.id) >= MAX_OWNED:
        raise Invalid(f"You already own {MAX_OWNED} dashboards.")
    payload = _blank()
    source = "create"
    if copy_of:
        src = get(db, user, copy_of)
        payload.update(description=src["description"], filters=copy.deepcopy(src["filters"]),
                       widgets=[{**copy.deepcopy(w), "id": new_widget(w["metric"], w["viz"], w["size"])["id"]}
                                for w in src["widgets"]])
        source = "duplicate"
    elif starter:
        tpl = STARTERS.get(starter)
        if tpl is None:
            raise Invalid("Choose a template from the list.")
        payload.update(description=tpl["description"],
                       widgets=[new_widget(**w) for w in tpl["widgets"]])
        name = name or tpl["name"]
        source = "template"
    payload.update(name=(name or "").strip() or "New dashboard", owner_id=user.id)
    did = new_id("dsh")
    lifecycle.publish_payload(db, user, key_of(did), payload, note={"create": "Created", "template":
                              f"Created from the {starter} template", "duplicate": "Copied"}[source], source=source,
                              grant=grant)
    return did


def save(db: Database, user: CurrentUser, dashboard_id: str, change, note: str = "Edited",
         grant: Grant | None = None) -> dict:
    """Apply `change(payload)` to a copy of the dashboard in force and publish it as the next version."""
    d = get(db, user, dashboard_id)
    if d["archived"]:
        raise Invalid("Restore the dashboard before changing it.")
    if not d["can_edit"]:
        audit(db, user, "permission_denied", TYPE, d["key"], detail={"action": "write"})
        raise Forbidden()
    payload = copy.deepcopy(lifecycle.active(db, d["key"])["payload"])
    change(payload)
    payload["owner_id"] = d["owner_id"]  # ownership never changes by editing
    if payload["visibility"] == "shared" and not can(user, "dashboard_library", "write"):
        audit(db, user, "permission_denied", "dashboard_library", d["key"], detail={"action": "share"})
        raise Forbidden("Sharing a dashboard needs the dashboard library permission (CS leaders and CS Ops).")
    return lifecycle.publish_payload(db, user, d["key"], payload, note=note, source="edit", grant=grant)


def details_from_form(form: dict) -> dict:
    """Name, description, visibility, audience and filters from the edit form."""
    def lst(k: str) -> list[str]:
        v = form.get(k) or []
        return [str(x) for x in (v if isinstance(v, list) else [v]) if x]
    vis = str(form.get("visibility") or "personal")
    return {"name": str(form.get("name") or "").strip(), "description": str(form.get("description") or "").strip(),
            "visibility": vis,
            "audience": {"everyone": vis == "shared" and form.get("everyone") == "1",
                         "roles": lst("roles") if vis == "shared" else [],
                         "teams": lst("teams") if vis == "shared" else []},
            "filters": {k: str(form.get(f"f_{k}")).strip() for k in reports.ACCOUNT_FILTERS
                        if str(form.get(f"f_{k}") or "").strip()}}


def widget_from_form(form: dict, widget_id: str | None = None) -> dict:
    m = metrics.BY_ID.get(str(form.get("metric") or ""))
    opts: dict = {}
    for k in (m.options if m else ()):
        raw = form.get(k)
        if raw in (None, ""):
            continue
        want = metrics.OPTION_VALUES[k]
        opts[k] = int(raw) if isinstance(want[0], int) and str(raw).isdigit() else str(raw)
    w = {"id": widget_id or new_widget("x", "x", "x")["id"], "metric": str(form.get("metric") or ""),
         "viz": str(form.get("viz") or ""), "size": str(form.get("size") or ""),
         "title": str(form.get("title") or "").strip(), "group_by": str(form.get("group_by") or ""), "options": opts}
    return w


def _index(payload: dict, widget_id: str) -> int:
    for i, w in enumerate(payload["widgets"]):
        if w["id"] == widget_id:
            return i
    raise LookupError(widget_id)


def add_widget(payload: dict, w: dict) -> None:
    if len(payload["widgets"]) >= MAX_WIDGETS:
        raise Invalid(f"A dashboard holds at most {MAX_WIDGETS} widgets.")
    _check_widget(w)
    payload["widgets"].append(w)


def replace_widget(payload: dict, widget_id: str, w: dict) -> None:
    _check_widget(w)
    payload["widgets"][_index(payload, widget_id)] = {**w, "id": widget_id}


def _check_widget(w: dict) -> None:
    errors = validate_widget(w, "widget")
    if errors:
        raise lifecycle.ConfigInvalid(errors[0]["message"], errors)


def move_widget(payload: dict, widget_id: str, step: int) -> None:
    i = _index(payload, widget_id)
    j = max(0, min(len(payload["widgets"]) - 1, i + step))
    ws = payload["widgets"]
    ws.insert(j, ws.pop(i))


def remove_widget(payload: dict, widget_id: str) -> None:
    payload["widgets"].pop(_index(payload, widget_id))


def archive(db: Database, user: CurrentUser, dashboard_id: str, archived: bool = True) -> dict:
    d = get(db, user, dashboard_id)
    if not d["can_edit"]:
        audit(db, user, "permission_denied", TYPE, d["key"], detail={"action": "archive"})
        raise Forbidden()
    act = lifecycle.set_archived(db, user, d["key"], archived)
    if archived:
        db.user_preferences.update_many({"default_dashboard": dashboard_id}, {"$unset": {"default_dashboard": ""}})
    return act


def restore_version(db: Database, user: CurrentUser, dashboard_id: str, version_id: str) -> dict:
    d = get(db, user, dashboard_id)
    if not d["can_edit"]:
        audit(db, user, "permission_denied", TYPE, d["key"], detail={"action": "rollback"})
        raise Forbidden()
    version = db.config_versions.find_one({"_id": version_id, "config_id": d["key"]}, {"payload": 1})
    if version and (version["payload"].get("visibility") == "shared"
                    and not can(user, "dashboard_library", "write")):
        raise Forbidden()
    return lifecycle.rollback(db, user, d["key"], version_id, "Restored an earlier version")


# ---- defaults ---------------------------------------------------------------------------------------------------

def set_my_default(db: Database, user: CurrentUser, dashboard_id: str | None) -> None:
    """The person's own default dashboard (kept in this region's preferences, as saved-view defaults are)."""
    require(db, user, TYPE)
    if dashboard_id:
        d = get(db, user, dashboard_id)
        if d["archived"]:
            raise Invalid("An archived dashboard cannot be your default.")
        db.user_preferences.update_one({"_id": user.id}, {"$set": {"default_dashboard": dashboard_id}}, upsert=True)
    else:
        db.user_preferences.update_one({"_id": user.id}, {"$unset": {"default_dashboard": ""}})
    audit(db, user, "default_dashboard_set", TYPE, dashboard_id, detail={})


def default_for(db: Database, user: CurrentUser) -> tuple[str | None, str | None]:
    """(dashboard id, why) for the person: their own choice, else their CS team's default, else their role's.
    A default they may not open, or an archived one, is skipped."""
    if not can(user, TYPE):
        return None, None
    pref = (db.user_preferences.find_one({"_id": user.id}, {"default_dashboard": 1}) or {}).get("default_dashboard")
    cfg = lifecycle.active_payload(db, DEFAULTS_KEY)
    teams = sorted(user_teams(db, user))
    candidates = [(pref, "Your default")] + [((cfg.get("teams") or {}).get(t), "Your CS team's default")
                                             for t in teams] + [((cfg.get("roles") or {}).get(user.role),
                                                                 "Your role's default")]
    for did, why in candidates:
        if not did:
            continue
        try:
            d = get(db, user, did)
        except LookupError:
            continue
        if not d["archived"]:
            return did, why
    return None, None


# ---- rendering ---------------------------------------------------------------------------------------------------

def _options(m: metrics.Metric, w: dict) -> dict:
    return {**{k: metrics.OPTION_DEFAULTS[k] for k in m.options}, **(w.get("options") or {})}


def drill_link(user: CurrentUser, m: metrics.Metric, filters: dict, opts: dict, extra: dict | None = None,
               now: datetime | None = None) -> str | None:
    """The V1 report behind a figure, with the same filters, when the person may run that report."""
    rep = reports.BY_KEY.get(m.report)
    if rep is None or not can(user, rep.permission):
        return None
    params = {**filters, **(extra or {})}
    if "kind" in m.options:
        params["kind"] = opts.get("kind")
    if "renewal_days" in m.options:
        params["renewal_days"] = opts.get("renewal_days")
    return f"/reports/{rep.key}" + (f"?{urlencode(params)}" if params else "")


def render_widget(run: metrics.Run, w: dict, filters: dict) -> dict:
    m = metrics.BY_ID[w["metric"]]
    viz = VIZ[w["viz"]]
    opts = _options(m, w)
    shape = widget_shape(m, viz.key, w.get("group_by", ""))
    out = {"widget": w, "metric": m, "viz": viz, "shape": shape, "options": opts, "status": "ok", "message": None,
           "data": None, "title": w.get("title") or m.title,
           "link": None if opts.get("regions") == "all" else drill_link(run.v.user, m, filters, opts)}
    started = time.monotonic()
    try:
        out["data"] = run.compute(m, shape, opts, w.get("group_by", ""))
        if out["data"].get("incomplete"):
            out["status"] = "incomplete"
            out["message"] = ("Not every region has reported a recent figure, so no combined total is shown. "
                              "Missing: " + ", ".join(out["data"]["missing"]) + ".")
    except metrics.Denied as exc:
        out.update(status="denied", message=str(exc))
    except metrics.NoData as exc:
        out.update(status="empty", message=str(exc))
    except metrics.TooBroad as exc:
        out.update(status="too_broad", message=str(exc))
    except Exception as exc:  # noqa: BLE001 - one widget's failure never stops the others (PRD §5.6)
        out.update(status="error", message="This widget could not be loaded. The error has been logged.")
        logger.warning("dashboard_widget_failed", extra={"object": m.id, "error": type(exc).__name__})
    ms = round((time.monotonic() - started) * 1000)
    out["duration_ms"] = ms
    if ms > SLOW_MS:
        logger.warning("dashboard_widget_slow", extra={"object": m.id, "duration_ms": ms})
    return out


def render(db: Database, user: CurrentUser, grant: Grant, d: dict, now: datetime | None = None,
           regions: tuple[str, ...] = ()) -> list[dict]:
    """Every widget of a dashboard, each computed as `user` with `grant`, never as the dashboard's owner."""
    run = metrics.Run(metrics.Viewer(db, user, grant, now or utcnow(), tuple(regions)), d.get("filters"))
    return [render_widget(run, w, d.get("filters") or {}) for w in d.get("widgets") or []]


def widget_table(result: dict) -> dict:
    """A rendered widget as a report result (columns, rows, total), for export with `services/exporting.py`."""
    m, data, w = result["metric"], result["data"] or {}, result["widget"]
    kind = {"money": "money", "ratio": "pct", "count": "int", "survey": "text", "distribution": "int"}[m.unit]
    key = f"dashboard-{w['id'].replace('_', '-')}"
    if result["shape"] == VALUE:
        value = data.get("display") if m.unit == "survey" else data.get("value")
        rows = [{"label": data.get("label") or m.title, "value": value}]
        if data.get("regions"):
            rows += [{"label": p["region"], "value": p["value"]} for p in data["regions"]]
        return {"key": key, "title": result["title"], "columns": [{"key": "label", "label": "", "kind": "text"},
                {"key": "value", "label": m.title, "kind": kind}], "rows": rows, "total": None, "notes": []}
    rows = [{"label": r["label"], "value": r["value"], **(r.get("counts") or {})} for r in data.get("rows") or []]
    cols = [{"key": "label", "label": "", "kind": "text"}, {"key": "value", "label": m.title if m.unit !=
            "distribution" else "Accounts", "kind": kind}]
    if any(r.get("counts") for r in data.get("rows") or []):
        cols += [{"key": s, "label": s, "kind": "int"} for s in (*reports.STATUSES, "Not scored")]
    return {"key": key, "title": result["title"], "columns": cols, "rows": rows, "total": None,
            "notes": [f"{data['more']} more groups are not shown."] if data.get("more") else []}
