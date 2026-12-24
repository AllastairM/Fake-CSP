"""Customer Intelligence Prompt Studio pages (V2 Phase 5, CSP-D-139 to CSP-D-143).

Each capability's prompt is edited, validated, tested, published and rolled back in the Configuration Studio
(`/config/prompt_<capability>`). These pages list the prompts and preview one on an account and/or synthetic
sample notes.

Reading needs `ai_settings` read (executives, CS leaders and managers, CS Ops); a preview also needs `intelligence`
read and runs only on an account the person's CRM grant shows. A preview runs the real pipeline (policy, regions,
classes, composition, schema and citation checks) and stores nothing but the request's metadata; what it shows is
filtered for the person: facts their grant hides are hidden, and record text is not shown (only sample notes are).
"""
from __future__ import annotations

import re
from datetime import timedelta

from fastapi import APIRouter, Request

from ..audit import audit
from ..config_studio import lifecycle
from ..db import utcnow
from ..security import can, require
from ..services import ai, intelligence, prompts
from .customer_routes import _grant
from .deps import current_user, form_data, render, tdb, tenant

router = APIRouter()


def _capability(key: str) -> prompts.Capability:
    try:
        return prompts.capability(key)
    except LookupError:
        from fastapi import HTTPException
        raise HTTPException(status_code=404) from None


@router.get("/intelligence/prompts")
async def prompt_list(request: Request):
    user = current_user(request)
    db = tdb(request)
    require(db, user, "ai_settings")
    home = tenant(request).is_home
    since = utcnow() - timedelta(days=30)
    counts: dict[str, dict] = {}
    for r in db.ai_requests.find({"processed_at": {"$gte": since}, "capabilities": {"$exists": True}},
                                 {"capabilities": 1, "status": 1}).limit(20_000):
        for k in r.get("capabilities") or []:
            c = counts.setdefault(k, {"total": 0, "failed": 0, "timeout": 0, "invalid_output": 0})
            c["total"] += 1
            if r["status"] in c:
                c[r["status"]] += 1
    rows = []
    for key, cap in prompts.CAPABILITIES.items():
        cur = lifecycle.active(db, cap.config_key)
        rows.append({"cap": cap, "payload": cur["payload"], "version": cur["version"] or {},
                     "draft": lifecycle.draft(db, cap.config_key) if home else None,
                     "stats": counts.get(key, {"total": 0, "failed": 0, "timeout": 0, "invalid_output": 0})})
    return render(request, "prompts.html", user, rows=rows, rules=prompts.PLATFORM_RULES, sources=prompts.SOURCES,
                  never=prompts.NEVER_SOURCES, providers=prompts.provider_options(db),
                  can_edit=can(user, "ai_settings", "write") and home, provider=intelligence._provider(db))


def _accounts(db, grant, limit: int = 200) -> list[tuple[str, str]]:
    flt = grant.account_filter("account", "_id")
    if flt is None:
        return []
    q = {**intelligence.ELIGIBLE, **({"_id": flt["_id"]} if flt else {})}
    return [(d["_id"], d["record"].get("display_name") or d["_id"])
            for d in db.crm_accounts.find(q, {"record.display_name": 1}).sort("record.display_name", 1).limit(limit)]


def _page(request: Request, key: str, user, db, grant, result=None, form=None, error=None):
    cap = _capability(key)
    d = lifecycle.draft(db, cap.config_key) if tenant(request).is_home and can(user, "ai_settings", "write") else None
    return render(request, "prompt_preview.html", user, cap=cap, accounts=_accounts(db, grant), has_draft=bool(d),
                  result=result, form=form or {}, error=error, sources=prompts.SOURCES)


@router.get("/intelligence/prompts/{key}/preview")
async def prompt_preview_form(request: Request, key: str):
    user = current_user(request)
    db = tdb(request)
    require(db, user, "ai_settings")
    require(db, user, "intelligence")
    return _page(request, key, user, db, _grant(request, user))


def _shown(res: dict, grant, account_id: str) -> dict:
    """What the preview shows: facts the person may see (others counted, not shown), documents by reference only
    (sample notes in full), and output items the person may see."""
    facts, hidden = [], 0
    meta_of = {ai.fact_ref(f.key): (f.cls, f.obj) for f in res["facts"]} | \
              {d.ref.key: (d.cls, d.obj) for d in res["docs"]}
    for f in res["facts"]:
        if not account_id or intelligence.visible({"classes": [f.cls], "objects": [f.obj]}, grant, account_id):
            facts.append({"label": f.label, "display": f.display, "source": prompts.fact_source(f)})
        else:
            hidden += 1
    docs = [{"ref": d.ref.key, "kind": d.kind, "at": d.at, "source": prompts.doc_source(d),
             "text": d.text if d.ref.collection == "sample" else None} for d in res["docs"]]
    outcome = res.get("outcome")
    out_items, hidden_items = [], 0
    if outcome is not None and res["record"]["status"] == "ok":
        out = outcome.out
        raw = ([{"kind": "summary", "key": s["key"], "text": i["text"], "refs": i["refs"]} for s in out["summary"]
                for i in s["items"]]
               + [{"kind": "sentiment", "key": x["sentiment"], "text": f"{x['sentiment']} ({x['confidence']:.2f})",
                   "refs": [x["ref"]]} for x in out["documents"]]
               + [{"kind": "topic", "key": x["key"], "text": x["label"], "refs": [e["ref"] for e in x["evidence"]]}
                  for x in out["topics"]]
               + [{"kind": "signal", "key": x["kind"], "text": x["text"], "refs": x["refs"]} for x in out["signals"]]
               + [{"kind": "action", "key": x["key"], "text": x["text"], "refs": x["refs"]} for x in out["actions"]])
        for i in raw:
            cls, objs = intelligence._classes(i["refs"], meta_of)
            if not account_id or intelligence.visible({"classes": cls, "objects": objs}, grant, account_id):
                out_items.append(i)
            else:
                hidden_items += 1
    return {"facts": facts, "hidden_facts": hidden, "docs": docs, "out_items": out_items, "hidden_items": hidden_items}


@router.post("/intelligence/prompts/{key}/preview")
async def prompt_preview_run(request: Request, key: str):
    form = await form_data(request)
    user = current_user(request)
    db = tdb(request)
    require(db, user, "ai_settings")
    require(db, user, "intelligence")
    cap = _capability(key)
    grant = _grant(request, user)
    which = "draft" if form.get("version") == "draft" else "active"
    account_id = str(form.get("account_id") or "").strip()
    notes_raw = str(form.get("sample_notes") or "").replace("\r\n", "\n")
    notes = [n.strip()[:prompts.MAX_NOTE_CHARS] for n in re.split(r"\n\s*---\s*\n", notes_raw)
             if n.strip()][:prompts.MAX_NOTES]
    kept = {"version": which, "account_id": account_id, "sample_notes": notes_raw[:6000]}
    if which == "draft":
        if not (tenant(request).is_home and can(user, "ai_settings", "write")):
            return _page(request, key, user, db, grant, error="Only CS leaders, CS managers and CS Ops preview a draft, in the home region.",
                         form=kept)
        d = lifecycle.draft(db, cap.config_key)
        if not d:
            return _page(request, key, user, db, grant, error="There is no draft to preview.", form=kept)
        payload = d["payload"]
        errors, _ = lifecycle.validate_payload(registry_type(cap), payload)
        if errors:
            return _page(request, key, user, db, grant, error="The draft has errors: " + errors[0]["message"],
                         form=kept)
        number = None
    else:
        cur = lifecycle.active(db, cap.config_key)
        payload, number = cur["payload"], (cur["version"] or {}).get("number")
    if not account_id and not notes:
        return _page(request, key, user, db, grant, error="Choose an account, give sample notes, or both.", form=kept)
    res = prompts.execute(db, cap, payload, grant, account_id, notes, purpose="prompt_preview", keep_prompts=True)
    if res.get("error"):
        return _page(request, key, user, db, grant, error=res["error"], form=kept)
    audit(db, user, "prompt_previewed", "account" if account_id else "config", account_id or cap.config_key,
          detail={"capability": cap.key, "version": which, "number": number, "status": res["record"]["status"],
                  "sample_notes": len(notes)})
    outcome = res.get("outcome")
    composed = (outcome.composed.get(cap.key) if outcome else None) or {}
    return _page(request, key, user, db, grant, result={
        "record": res["record"], "which": which, "number": number, "outcome": outcome, "composed": composed,
        **_shown(res, grant, account_id)}, form=kept)


def registry_type(cap: prompts.Capability):
    from ..config_studio import registry
    return registry.get(cap.config_key)
