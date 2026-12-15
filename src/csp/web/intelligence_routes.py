"""Customer Intelligence module (guide Phase 6): portfolio view, AI processing settings and the account
actions (refresh, feedback, corrections, recommended-action state).

Reading needs `intelligence` (support and sales have none). Feedback, corrections and action state need
`ai_feedback` with the record-level rule (CSMs their accounts, managers their team). Processing settings are
read by leaders and changed by CS Ops (`ai_settings`). Every page shows only what the person's CRM grant shows.
"""
from __future__ import annotations

from fastapi import APIRouter, Request
from fastapi.responses import RedirectResponse

from ..security import can, require
from ..services import ai, intelligence
from .customer_routes import _account_for_write, _grant
from .deps import current_user, flash, form_data, render, tdb

router = APIRouter()


@router.get("/intelligence")
async def intelligence_home(request: Request, signal: str = "", sentiment: str = ""):
    user = current_user(request)
    db = tdb(request)
    require(db, user, "intelligence")
    grant = _grant(request, user)
    signal = signal if signal in ("renewal_risk", "expansion") else ""
    sentiment = sentiment if sentiment in ai.SENTIMENTS else ""
    data = intelligence.portfolio(db, grant, signal or None, sentiment or None)
    st = intelligence.settings(db)
    provider = intelligence._provider(db)
    return render(request, "intelligence.html", user, data=data, signal=signal, sentiment=sentiment, settings=st,
                  provider=provider, stats=intelligence.stats(db), topics=st["topics"],
                  queued=db.intelligence_queue.count_documents({}), commercial=grant.commercial)


@router.get("/intelligence/settings")
async def intelligence_settings(request: Request):
    user = current_user(request)
    db = tdb(request)
    require(db, user, "ai_settings")
    return render(request, "intelligence_settings.html", user, settings=intelligence.settings(db),
                  provider=intelligence._provider(db), regions=ai.REGIONS, can_edit=can(user, "ai_settings", "write"))


@router.post("/intelligence/settings")
async def intelligence_settings_save(request: Request):
    form = await form_data(request)
    user = current_user(request)
    db = tdb(request)
    regions = form.get("regions_enabled")
    form["regions_enabled"] = regions if isinstance(regions, list) else [regions] if regions else []
    intelligence.save_settings(db, user, form)
    flash(request, "Settings saved. Insights are refreshed with them within a few minutes.", "success")
    return RedirectResponse("/intelligence/settings", status_code=303)


def _back(account_id: str) -> RedirectResponse:
    return RedirectResponse(f"/accounts/{account_id}?tab=intelligence", status_code=303)


@router.post("/accounts/{account_id}/intelligence/refresh")
async def account_refresh(request: Request, account_id: str):
    await form_data(request)
    user = current_user(request)
    db = tdb(request)
    require(db, user, "intelligence", record_id=account_id)
    grant, account = _account_for_write(request, user, account_id)
    run = intelligence.refresh(db, user, grant, account)
    if run["status"] == "ok":
        flash(request, "Insights refreshed.", "success")
    else:
        flash(request, f"Facts refreshed. {run['reason']}", "warning")
    return _back(account_id)


@router.post("/accounts/{account_id}/intelligence/insights/{insight_id}/feedback")
async def account_feedback(request: Request, account_id: str, insight_id: str):
    form = await form_data(request)
    user = current_user(request)
    db = tdb(request)
    require(db, user, "ai_feedback", "write", record_id=account_id)
    grant, account = _account_for_write(request, user, account_id)
    intelligence.give_feedback(db, user, grant, account, insight_id, form.get("helpful", ""), form.get("comment", ""))
    flash(request, "Thanks: your feedback is recorded.", "success")
    return _back(account_id)


@router.post("/accounts/{account_id}/intelligence/insights/{insight_id}/correct")
async def account_correct(request: Request, account_id: str, insight_id: str):
    form = await form_data(request)
    user = current_user(request)
    db = tdb(request)
    require(db, user, "ai_feedback", "write", record_id=account_id)
    grant, account = _account_for_write(request, user, account_id)
    intelligence.correct(db, user, grant, account, insight_id, form.get("value", ""), form.get("reason", ""))
    flash(request, "Correction saved. The original AI reading is kept and later runs use yours.", "success")
    return _back(account_id)


@router.post("/accounts/{account_id}/intelligence/actions/{key}")
async def account_action(request: Request, account_id: str, key: str):
    form = await form_data(request)
    user = current_user(request)
    db = tdb(request)
    require(db, user, "ai_feedback", "write", record_id=account_id)
    grant, account = _account_for_write(request, user, account_id)
    intelligence.set_action(db, user, grant, account, key, form.get("status", ""), form.get("note", ""))
    flash(request, "Recommendation updated.", "success")
    return _back(account_id)
