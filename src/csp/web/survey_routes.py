"""Surveys and customer feedback (guide Phase 9): the survey list, builder, sending, results, in-app apps and the
account tab. Permissions are enforced in the services; routes check the role-level permission first so a refusal
is audited before any record is read. The public response pages are in `survey_public`.

V2 Phase 6 (Survey Studio): the question library, branching, eligibility and schedule, templates, retiring versions,
branding (a lifecycle configuration edited in the Configuration Studio) and desktop and mobile previews. Surveys
change only in the tenant's home region; each change is then delivered to the other regions (CSP-D-144)."""
from __future__ import annotations

from datetime import date

from fastapi import APIRouter, Request
from fastapi.responses import RedirectResponse

from ..config_studio import fanout
from ..security import can, require
from ..services import (
    Invalid,
    conditions,
    playbooks,
    survey_analytics,
    survey_branding,
    survey_inapp,
    survey_logic,
    survey_mail,
    survey_projection,
    survey_questions,
    survey_responses,
    survey_sends,
    surveys,
)
from ..services.assignments import may_write, names
from .customer_routes import _grant
from .deps import current_user, flash, form_data, render, tdb, tenant

router = APIRouter()
VIEWS = ("surveys", "library", "branding", "sends", "inapp", "outbox", "requests", "settings")


def _home(request: Request) -> None:
    ctx = tenant(request)
    if not ctx.is_home:
        raise Invalid(f"Surveys are changed in the tenant's home region ({ctx.home_region}). This region uses the "
                      "versions published there.")


def _deliver(request: Request) -> None:
    """Send a survey change on to the tenant's other regions now; the worker retries any that fail."""
    fanout.deliver_surveys(request.app.state.platform, tenant(request).tenant_id)


def _other_regions(request: Request) -> bool:
    """Whether the tenant has regions besides this one (only then can a change still be on its way)."""
    t = request.app.state.platform.control.tenant(tenant(request).tenant_id) or {}
    return len(t.get("regions") or {}) > 1


def _survey(db, survey_id: str) -> dict:
    s = surveys.get(db, survey_id)
    if s is None:
        raise LookupError(survey_id)
    return s


def _date(value: str | None) -> date | None:
    try:
        return date.fromisoformat(value) if value else None
    except ValueError:
        return None


def _account_names(db, ids) -> dict:
    return {a["_id"]: (a.get("record") or {}).get("display_name") or a["_id"]
            for a in db.crm_accounts.find({"_id": {"$in": list({i for i in ids if i})}}, {"record.display_name": 1})}


def _contact_names(db, ids) -> dict:
    out = {}
    for c in db.crm_contacts.find({"_id": {"$in": list({i for i in ids if i})}},
                                  {"record.first_name": 1, "record.last_name": 1}):
        rec = c.get("record") or {}
        out[c["_id"]] = " ".join(x for x in (rec.get("first_name"), rec.get("last_name")) if x) or c["_id"]
    return out


# ---- home -----------------------------------------------------------------------------------------------

@router.get("/surveys")
async def surveys_home(request: Request, view: str = "surveys", status: str = ""):
    user = current_user(request)
    db = tdb(request)
    require(db, user, "survey_response")
    if not can(user, "survey_template"):  # support roles read results only
        return RedirectResponse("/surveys/results", status_code=303)
    view = view if view in VIEWS else "surveys"
    ctx: dict = {"view": view, "views": VIEWS, "types": surveys.TYPES, "can_edit": can(user, "survey_template", "write"),
                 "can_send": can(user, "survey_distribution", "write"), "status": status,
                 "pending_requests": db.survey_requests.count_documents({"status": "awaiting_phase_9"})}
    ctx["home"] = tenant(request).is_home
    if view == "surveys":
        rows = surveys.listing(db, status)
        counts = {}
        for row in db.survey_responses.aggregate([{"$group": {"_id": "$survey_id", "n": {"$sum": 1}}}]):
            counts[row["_id"]] = row["n"]
        ctx.update(rows=rows, response_counts=counts, templates=surveys.templates(db))
    elif view == "library":
        if ctx["home"] and ctx["can_edit"]:
            survey_questions.ensure_starters(db)
        ctx.update(questions=survey_questions.listing(db, include_archived=True), kinds=surveys.KINDS,
                   metrics=surveys.METRIC_CHOICES, max_options=surveys.MAX_OPTIONS)
    elif view == "branding":
        ctx.update(branding=survey_branding.for_page(db), themes=survey_branding.THEMES,
                   identity=survey_branding.identity(survey_branding.active(db)[0]), sender=survey_mail.describe(db))
    elif view == "sends":
        grant = _grant(request, user)
        ctx.update(sends=survey_sends.visible_sends(db, grant), names=names(db))
    elif view == "inapp":
        apps = survey_inapp.apps(db)
        ctx.update(apps=apps, placements=survey_inapp.placements(db), sendable=surveys.sendable(db),
                   survey_names={s["_id"]: s["name"] for s in db.surveys.find({}, {"name": 1})},
                   app_names={a["_id"]: a["name"] for a in apps}, can_manage=can(user, "integration_health", "write"),
                   fields=conditions.FIELDS, ops=conditions.OPS, describe_conditions=conditions.describe,
                   demo=request.app.state.settings.crm_mode == "fake" and not request.app.state.settings.is_production)
    elif view == "outbox":
        if not ctx["can_edit"]:
            require(db, user, "survey_template", "write")
        grant = _grant(request, user)  # every role reads the outbox now, so only its own accounts (CSP-D-172)
        msgs = survey_sends.outbox(db, grant=grant)
        ctx.update(messages=msgs, sender=survey_mail.describe(db), accounts=_account_names(db, [m["account_id"] for m in msgs]))
    elif view == "requests":
        reqs = survey_sends.pending_requests(db, _grant(request, user))
        ctx.update(requests=reqs, sendable=surveys.sendable(db), audiences=survey_sends.audience_options(db),
                   accounts=_account_names(db, [r["account_id"] for r in reqs]))
    else:
        ctx.update(survey_settings=survey_sends.settings(db), sender=survey_mail.describe(db))
    return render(request, "surveys.html", user, **ctx)


@router.post("/surveys/settings")
async def save_settings(request: Request):
    form = await form_data(request)
    user = current_user(request)
    db = tdb(request)
    require(db, user, "survey_template", "write")
    survey_sends.save_settings(db, user, form)
    flash(request, "Survey settings saved.", "success")
    return RedirectResponse("/surveys?view=settings", status_code=303)


@router.post("/surveys/requests/{request_id}")
async def handle_request(request: Request, request_id: str):
    form = await form_data(request)
    user = current_user(request)
    db = tdb(request)
    require(db, user, "survey_template", "write", record_id=request_id)
    what = survey_sends.resolve_request(db, user, request_id, form.get("action") or "", form.get("survey_id") or "",
                                        form.get("audience") or "primary", grant=_grant(request, user))
    flash(request, what, "success")
    return RedirectResponse("/surveys?view=requests", status_code=303)


# ---- builder --------------------------------------------------------------------------------------------

@router.post("/surveys/new")
async def survey_new(request: Request):
    form = await form_data(request)
    user = current_user(request)
    db = tdb(request)
    require(db, user, "survey_template", "write")
    _home(request)
    if form.get("template"):
        sid = surveys.create_from_template(db, user, form)
    else:
        sid = surveys.create(db, user, form)
    flash(request, "Survey created as a draft. Add questions, then publish.", "success")
    return RedirectResponse(f"/surveys/{sid}", status_code=303)


@router.get("/surveys/results")
async def survey_results(request: Request, survey: str = "", start: str = "", end: str = "",
                         segment: str = "employee_band"):
    user = current_user(request)
    db = tdb(request)
    require(db, user, "survey_response")
    grant = _grant(request, user)
    s = surveys.get(db, survey) if survey else None
    ov = survey_analytics.overview(db, grant, s["_id"] if s else "", _date(start), _date(end), segment)
    return render(request, "survey_results.html", user, survey=s, all_surveys=surveys.listing(db), ov=ov,
                  start=start, end=end, segment=segment if segment in playbooks.SEGMENT_FIELDS else "employee_band",
                  segment_fields=playbooks.SEGMENT_FIELDS,
                  question_rows=survey_analytics.questions(db, s["_id"], ov["rows"]) if s else [],
                  recent=ov["rows"][:25], accounts=_account_names(db, [r.get("account_id") for r in ov["rows"][:25]]),
                  sees_identity=survey_responses.sees_identity(user))


@router.get("/surveys/redirect-send")
async def redirect_send(request: Request, survey: str = "", account: str = ""):
    current_user(request)
    if not survey.startswith("srv_") or (account and not account.replace("_", "").isalnum()):
        raise LookupError(survey)
    return RedirectResponse(f"/surveys/{survey}/send" + (f"?account={account}" if account else ""), status_code=303)


@router.get("/surveys/responses/{response_id}")
async def response_detail(request: Request, response_id: str):
    user = current_user(request)
    db = tdb(request)
    require(db, user, "survey_response", record_id=response_id)
    grant = _grant(request, user)
    r = survey_responses.get_visible(db, grant, response_id)
    v = surveys.version_by_id(db, r["version_id"]) or {"questions": []}
    shows = survey_responses.sees_identity(user) and r.get("contact_id") and grant.sees(r["account_id"], "contact")
    contact = survey_sends.contact_name(db, r["contact_id"]) if shows else None
    return render(request, "survey_response.html", user, r=r, v=v, contact=contact,
                  account_name=_account_names(db, [r.get("account_id")]).get(r.get("account_id")),
                  anonymity=surveys.ANONYMITY)


@router.get("/surveys/sends/{send_id}")
async def send_detail(request: Request, send_id: str):
    user = current_user(request)
    db = tdb(request)
    require(db, user, "survey_template", record_id=send_id)
    grant = _grant(request, user)
    d = survey_sends.send_detail(db, grant, send_id)
    sees = survey_responses.sees_identity(user)
    rows = list(d["distributions"]) + list(d["send"].get("skipped") or [])
    ids = [x.get("contact_id") for x in rows if x.get("account_id") and grant.sees(x["account_id"], "contact")]
    contacts = _contact_names(db, ids) if sees else {}  # only where the CRM grant shows contacts
    return render(request, "survey_send_detail.html", user, d=d, statuses=survey_sends.STATUSES, sees=sees,
                  accounts=_account_names(db, d["send"].get("account_ids") or []), contacts=contacts, names=names(db),
                  can_cancel=d["send"].get("created_by") == user.id or can(user, "survey_template", "write"),
                  rule_label=survey_sends.rule_label, keep_links=survey_mail.keep_links())


@router.post("/surveys/sends/{send_id}/cancel")
async def send_cancel(request: Request, send_id: str):
    await form_data(request)
    user = current_user(request)
    db = tdb(request)
    require(db, user, "survey_distribution", "write", record_id=send_id)
    n = survey_sends.cancel_send(db, user, send_id)
    flash(request, f"{n} open invitation{'s' if n != 1 else ''} cancelled.", "success")
    return RedirectResponse(f"/surveys/sends/{send_id}", status_code=303)


@router.post("/surveys/distributions/{distribution_id}/cancel")
async def distribution_cancel(request: Request, distribution_id: str):
    form = await form_data(request)
    user = current_user(request)
    db = tdb(request)
    require(db, user, "survey_distribution", "write", record_id=distribution_id)
    survey_sends.cancel_distribution(db, user, _grant(request, user), distribution_id)
    flash(request, "Cancelled. The link no longer accepts responses.", "success")
    back = str(form.get("back") or "/surveys?view=sends")
    return RedirectResponse(back if back.startswith("/") and not back.startswith("//") else "/surveys", status_code=303)


@router.get("/surveys/{survey_id}")
async def survey_detail(request: Request, survey_id: str, q: str = ""):
    user = current_user(request)
    db = tdb(request)
    require(db, user, "survey_template", record_id=survey_id)
    s = _survey(db, survey_id)
    home = tenant(request).is_home
    can_edit = can(user, "survey_template", "write") and s["status"] != "archived" and home and bool(s.get("draft"))
    d = s.get("draft") or {}
    labels = {x["key"]: f"question {i + 1}" for i, x in enumerate(d.get("questions") or [])}
    return render(request, "survey_builder.html", user, s=s, d=d, selected=q, can_edit=can_edit,
                  can_manage=can(user, "survey_template", "write") and home, versions=surveys.versions(db, survey_id),
                  problems=surveys.problems(s) if s.get("draft") else [], types=surveys.TYPES, kinds=surveys.KINDS,
                  anonymity=surveys.ANONYMITY, metrics=surveys.METRIC_CHOICES, placeholders=surveys.PLACEHOLDERS,
                  names=names(db), home=home, home_region=tenant(request).home_region,
                  can_send=can(user, "survey_distribution", "write") and s["status"] == "published",
                  n_responses=db.survey_responses.count_documents({"survey_id": survey_id}),
                  ops=survey_logic.OPS, max_branches=survey_logic.MAX_BRANCHES, labels=labels,
                  describe_rule=survey_logic.describe, retired=surveys.retired(s),
                  library=survey_questions.listing(db) if can_edit else [],
                  segment_fields=playbooks.SEGMENT_FIELDS, filter_values=survey_logic.filter_values(db),
                  describe_eligibility=survey_logic.describe_eligibility, schedule_days=survey_logic.SCHEDULE_DAYS,
                  audiences=survey_sends.audience_options(db),
                  crm_sync=survey_projection.sync_status(db, survey_id),
                  can_retry_sync=can(user, "integration_health", "write"),
                  pending=len(fanout.survey_pending(db, survey_id)) if home and _other_regions(request) else 0)


def _for_write(request: Request, survey_id: str):
    user = current_user(request)
    db = tdb(request)
    require(db, user, "survey_template", "write", record_id=survey_id)
    _home(request)
    return user, db, _survey(db, survey_id)


def _back(survey_id: str, q: str = "") -> RedirectResponse:
    return RedirectResponse(f"/surveys/{survey_id}" + (f"?q={q}#q-{q}" if q else ""), status_code=303)


@router.post("/surveys/{survey_id}/details")
async def survey_details(request: Request, survey_id: str):
    form = await form_data(request)
    user, db, s = _for_write(request, survey_id)
    surveys.update_details(db, user, survey_id, form)
    _deliver(request)
    flash(request, "Details saved.", "success")
    return _back(survey_id)


@router.post("/surveys/{survey_id}/distribution")
async def survey_distribution(request: Request, survey_id: str):
    form = await form_data(request)
    user, db, s = _for_write(request, survey_id)
    surveys.update_distribution(db, user, survey_id, form, [r for r, _ in survey_sends.audience_options(db)])
    flash(request, "Eligibility and schedule saved to the draft.", "success")
    return _back(survey_id)


@router.post("/surveys/{survey_id}/library-question")
async def question_from_library(request: Request, survey_id: str):
    form = await form_data(request)
    user, db, s = _for_write(request, survey_id)
    key = survey_questions.add_to_survey(db, user, survey_id, form.get("question_id") or "", form.get("version"))
    flash(request, "Question added from the library.", "success")
    return _back(survey_id, key)


@router.post("/surveys/{survey_id}/versions/{number}/retire")
async def version_retire(request: Request, survey_id: str, number: int):
    await form_data(request)
    user, db, s = _for_write(request, survey_id)
    closed = surveys.retire_version(db, user, survey_id, number)
    _deliver(request)
    flash(request, f"Version {number} retired. {closed} open invitation{'s' if closed != 1 else ''} closed here; "
                   "other regions close theirs when the change reaches them.", "success")
    return _back(survey_id)


@router.post("/surveys/{survey_id}/settings")
async def survey_settings(request: Request, survey_id: str):
    form = await form_data(request)
    user, db, s = _for_write(request, survey_id)
    surveys.update_settings(db, user, survey_id, form)
    flash(request, "Saved to the draft.", "success")
    return _back(survey_id)


@router.post("/surveys/{survey_id}/questions")
async def question_add(request: Request, survey_id: str):
    form = await form_data(request)
    user, db, s = _for_write(request, survey_id)
    key = surveys.add_question(db, user, survey_id, form.get("kind") or "", form.get("version"))
    flash(request, "Question added. Write it below.", "success")
    return _back(survey_id, key)


@router.post("/surveys/{survey_id}/questions/{key}")
async def question_save(request: Request, survey_id: str, key: str):
    form = await form_data(request)
    user, db, s = _for_write(request, survey_id)
    surveys.update_question(db, user, survey_id, key, form)
    flash(request, "Question saved to the draft.", "success")
    return _back(survey_id, key)


@router.post("/surveys/{survey_id}/questions/{key}/move")
async def question_move(request: Request, survey_id: str, key: str):
    form = await form_data(request)
    user, db, s = _for_write(request, survey_id)
    surveys.move_question(db, user, survey_id, key, form.get("direction") or "", form.get("version"))
    return _back(survey_id, key)


@router.post("/surveys/{survey_id}/questions/{key}/remove")
async def question_remove(request: Request, survey_id: str, key: str):
    form = await form_data(request)
    user, db, s = _for_write(request, survey_id)
    surveys.remove_question(db, user, survey_id, key, form.get("version"))
    flash(request, "Question removed.", "success")
    return _back(survey_id)


@router.post("/surveys/{survey_id}/publish")
async def survey_publish(request: Request, survey_id: str):
    form = await form_data(request)
    user, db, s = _for_write(request, survey_id)
    n = surveys.publish(db, user, survey_id, form.get("version"))
    _deliver(request)
    flash(request, f"Version {n} published. New invitations use it; earlier ones keep their version.", "success")
    return _back(survey_id)


@router.post("/surveys/{survey_id}/duplicate")
async def survey_duplicate(request: Request, survey_id: str):
    await form_data(request)
    user, db, s = _for_write(request, survey_id)
    new = surveys.duplicate(db, user, survey_id)
    flash(request, "Copied as a new draft.", "success")
    return RedirectResponse(f"/surveys/{new}", status_code=303)


@router.post("/surveys/{survey_id}/archive")
async def survey_archive(request: Request, survey_id: str):
    form = await form_data(request)
    user, db, s = _for_write(request, survey_id)
    archive = form.get("archive") == "1"
    surveys.set_archived(db, user, survey_id, archive)
    _deliver(request)
    flash(request, "Survey archived: it can no longer be sent." if archive else "Survey restored.", "success")
    return _back(survey_id)


@router.post("/surveys/{survey_id}/pause")
async def survey_pause(request: Request, survey_id: str):
    form = await form_data(request)
    user, db, s = _for_write(request, survey_id)
    pause = form.get("pause") == "1"
    surveys.set_paused(db, user, survey_id, pause)
    _deliver(request)
    flash(request, "Survey paused: nothing new is sent and reminders wait. Open invitations still take responses."
          if pause else "Survey resumed.", "success")
    return _back(survey_id)


@router.get("/surveys/{survey_id}/preview")
async def survey_preview(request: Request, survey_id: str, version: int = 0, device: str = "desktop"):
    """What respondents see, on a desktop or a phone width, with the tenant's branding and live branching.
    Nothing entered is recorded: the form cannot be sent."""
    user = current_user(request)
    db = tdb(request)
    require(db, user, "survey_template", record_id=survey_id)
    s = _survey(db, survey_id)
    if version:
        v = surveys.version(db, survey_id, version)
        if v is None:
            raise LookupError(version)
    else:
        if not s.get("draft"):
            raise LookupError(survey_id)
        v = {**s["draft"], "name": s["name"], "survey_id": s["_id"], "version": None}
    from .survey_public import page
    return page(request, "form", v, preview=True, back=f"/surveys/{survey_id}",
                device="mobile" if device == "mobile" else "desktop", brand=survey_branding.for_page(db))


# ---- question library -----------------------------------------------------------------------------------

def _library_write(request: Request):
    user = current_user(request)
    db = tdb(request)
    require(db, user, "survey_template", "write")
    _home(request)
    return user, db


@router.post("/surveys/library")
async def library_create(request: Request):
    form = await form_data(request)
    user, db = _library_write(request)
    survey_questions.create(db, user, form)
    flash(request, "Question added to the library.", "success")
    return RedirectResponse("/surveys?view=library", status_code=303)


@router.post("/surveys/library/{question_id}")
async def library_update(request: Request, question_id: str):
    form = await form_data(request)
    user, db = _library_write(request)
    survey_questions.update(db, user, question_id, form)
    flash(request, "Library question saved. Surveys that already use it keep their copy.", "success")
    return RedirectResponse(f"/surveys?view=library#lq-{question_id}", status_code=303)


@router.post("/surveys/library/{question_id}/archive")
async def library_archive(request: Request, question_id: str):
    form = await form_data(request)
    user, db = _library_write(request)
    archive = form.get("archive") == "1"
    survey_questions.set_archived(db, user, question_id, archive)
    flash(request, "Question archived." if archive else "Question restored.", "success")
    return RedirectResponse("/surveys?view=library", status_code=303)


# ---- sending --------------------------------------------------------------------------------------------

def _sendable_accounts(db, user, grant) -> list[dict]:
    out = []
    for a in db.crm_accounts.find({"deleted": False, "record.account_type": "Customer"},
                                  {"record.display_name": 1, "record.primary_csm_id": 1, "record.backup_csm_id": 1,
                                   "record.cs_team_id": 1, "record.region": 1, "record.data_region": 1}).sort(
            "record.display_name", 1):
        if grant.sees(a["_id"]) and may_write(db, user, "survey_distribution", {"id": a["_id"], **a["record"]}):
            out.append({"id": a["_id"], "name": a["record"].get("display_name") or a["_id"]})
    return out


@router.get("/surveys/{survey_id}/send")
async def send_form(request: Request, survey_id: str, account: str = ""):
    user = current_user(request)
    db = tdb(request)
    require(db, user, "survey_distribution", "write", record_id=survey_id)
    grant = _grant(request, user)
    s = _survey(db, survey_id)
    v = surveys.current(db, survey_id)
    if v is None:
        raise Invalid("Publish the survey before sending it.")
    accounts = _sendable_accounts(db, user, grant)
    contacts = []
    if account and grant.sees(account, "contact"):
        contacts = survey_sends.contacts_for(db, account, "all")
    return render(request, "survey_send.html", user, s=s, v=v, accounts=accounts, account=account, contacts=contacts,
                  audiences=survey_sends.audience_options(db), link_audiences=survey_sends.AUDIENCES,
                  can_open=can(user, "survey_template", "write") and v["anonymity"] == "anonymous",
                  survey_settings=survey_sends.settings(db), sender=survey_mail.describe(db), anonymity=surveys.ANONYMITY,
                  request_key=survey_sends.new_request_key(),
                  eligibility=survey_logic.describe_eligibility(v.get("eligibility")))


@router.post("/surveys/{survey_id}/send/email")
async def send_email(request: Request, survey_id: str):
    form = await form_data(request)
    user = current_user(request)
    db = tdb(request)
    require(db, user, "survey_distribution", "write", record_id=survey_id)
    ids = form.get("account_ids") or []
    ids = [ids] if isinstance(ids, str) else ids
    out = survey_sends.send_email(db, user, _grant(request, user), survey_id, ids, form.get("audience") or "primary",
                                  request_key=str(form.get("request_key") or ""))
    if out.get("repeated"):
        flash(request, "This form was already sent; nothing was sent again.", "warning")
        return RedirectResponse(f"/surveys/sends/{out['_id']}", status_code=303)
    msg = f"{out['invited']} invitation{'s' if out['invited'] != 1 else ''} queued"
    if out["skipped"]:
        msg += f"; {len(out['skipped'])} skipped (see below)"
    flash(request, msg + ".", "success" if out["invited"] else "warning")
    return RedirectResponse(f"/surveys/sends/{out['_id']}", status_code=303)


@router.post("/surveys/{survey_id}/send/link")
async def send_link(request: Request, survey_id: str):
    form = await form_data(request)
    user = current_user(request)
    db = tdb(request)
    require(db, user, "survey_distribution", "write", record_id=survey_id)
    token, dist = survey_sends.create_link(
        db, user, _grant(request, user), survey_id, form.get("audience") or "", form.get("account_id") or "",
        form.get("contact_id") or "", form.get("expires_in_days") or 14, form.get("max_responses"))
    # shown once, on this response only: the CSP stores only the token's hash
    return render(request, "survey_link.html", user, s=_survey(db, survey_id), dist=dist,
                  link=survey_sends.link_for(token, db=db), audiences=survey_sends.AUDIENCES,
                  account_name=_account_names(db, [dist.get("account_id")]).get(dist.get("account_id")),
                  contact=survey_sends.contact_name(db, dist.get("contact_id")) if dist.get("contact_id") else None)


# ---- in-app apps ------------------------------------------------------------------------------------------

@router.post("/surveys/inapp/apps")
async def app_register(request: Request):
    form = await form_data(request)
    user = current_user(request)
    db = tdb(request)
    require(db, user, "integration_health", "write")
    survey_inapp.register_app(db, user, form, allow_http=not request.app.state.settings.is_production)
    flash(request, "App registered. Add a placement to say which survey it may show, and where.", "success")
    return RedirectResponse("/surveys?view=inapp", status_code=303)


@router.post("/surveys/inapp/apps/{app_id}/active")
async def app_active(request: Request, app_id: str):
    form = await form_data(request)
    user = current_user(request)
    db = tdb(request)
    require(db, user, "integration_health", "write", record_id=app_id)
    survey_inapp.set_app_active(db, user, app_id, form.get("active") == "1")
    flash(request, "App updated.", "success")
    return RedirectResponse("/surveys?view=inapp", status_code=303)


@router.post("/surveys/inapp/placements")
async def placement_add(request: Request):
    form = await form_data(request)
    user = current_user(request)
    db = tdb(request)
    require(db, user, "integration_health", "write")
    survey_inapp.save_placement(db, user, form)
    flash(request, "Placement added.", "success")
    return RedirectResponse("/surveys?view=inapp", status_code=303)


@router.post("/surveys/inapp/placements/{placement_id}/active")
async def placement_active(request: Request, placement_id: str):
    form = await form_data(request)
    user = current_user(request)
    db = tdb(request)
    require(db, user, "integration_health", "write", record_id=placement_id)
    survey_inapp.set_placement_active(db, user, placement_id, form.get("active") == "1")
    flash(request, "Placement updated.", "success")
    return RedirectResponse("/surveys?view=inapp", status_code=303)


# ---- the account tab --------------------------------------------------------------------------------------

def surveys_tab(db, user, grant, account: dict) -> dict:
    aid = account["id"]
    dists = survey_sends.for_account(db, aid)
    for d in dists:
        d["shown_status"] = survey_sends.masked_status(d)
    resps = survey_responses.for_account(db, aid)
    sees = survey_responses.sees_identity(user) and grant.sees(aid, "contact")
    contact_ids = [d.get("contact_id") for d in dists] + [r.get("contact_id") for r in resps]
    acc_doc = db.crm_accounts.find_one({"_id": aid}) or {}
    can_send = (can(user, "survey_distribution", "write")
                and may_write(db, user, "survey_distribution", {"id": aid, **(acc_doc.get("record") or {})}))
    return {"sv_dists": dists, "sv_responses": resps, "sv_scores": survey_analytics.account_scores(db, aid),
            "sv_contacts": _contact_names(db, contact_ids) if sees else {}, "sv_sees_identity": sees,
            "sv_can_send": can_send, "sv_sendable": surveys.sendable(db) if can_send else [],
            "sv_statuses": survey_sends.STATUSES, "sv_channels": survey_sends.CHANNELS}
