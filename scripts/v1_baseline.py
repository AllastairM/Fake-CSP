"""Build a synthetic V1-shaped database: the source for the V2 Phase 2 migration rehearsal.

A V1 database is one company in one database with no tenant marker. This builds one the way V1 did (schema, seed,
fake CRM cache, demo activities, the development in-app survey application) and then uses V1's own services to
create the work a running V1 holds: assignment changes and CRM write-backs, success plans, playbook executions and
their work items, tasks, CSQLs, renewal assessments, survey sends, links and responses (including an anonymous one),
insight corrections, saved views, a CRM event and a full worker pass. US and Ireland accounts are both used, so the
region split has something to split.

`cell` builds a V1 regional cell instead (`CSP_CELL_REGION`): only that region's CRM records are stored.

Every document is synthetic. It refuses any database whose name does not say it is for tests or drills.

    python scripts/v1_baseline.py --uri mongodb://localhost:27017 --db csp_v1_drill [--cell eu-west-1] [--factor 5]
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import date, timedelta
from pathlib import Path

from pymongo.database import Database

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

SAFE_NAMES = ("test", "drill", "baseline", "synthetic", "perf")
US, EU = "acc_00112", "acc_00004"  # Silverline Regional Health (Sam Patel) and Quantia Therapeutics (Laura Jensen)
EVENT_SECRET = "v1-baseline-event-secret"  # noqa: S105 - a fixed synthetic test value, never a real secret


def _account(db: Database, aid: str) -> dict:
    return {"id": aid, **db.crm_accounts.find_one({"_id": aid})["record"]}


def build(db: Database, cell: str | None = None, factor: int = 0) -> dict:
    """Fill `db` (empty) with a V1 baseline. Returns {"steps": {step: "ok"}, "inapp": {app_id, private_key},
    "links": {account id or "open": unanswered survey token}} (synthetic; for tests, never printed):
    every step must succeed. The in-app application's private key is a synthetic key generated here; it is returned
    to the caller (as a customer's application would hold it) and never stored in the database."""
    if not any(w in db.name for w in SAFE_NAMES):
        raise SystemExit(f"Refusing to build a V1 baseline in {db.name!r}: the name must contain one of {SAFE_NAMES}")
    if db.meta.find_one({"_id": "tenant"}):
        raise SystemExit(f"{db.name!r} is a V2 tenant database, not a V1 one")
    from csp import access, residency, seed
    from csp.crm_client.fake import FakeCrmClient
    from csp.db import ensure_schema, utcnow
    from csp.integration import outbox, receiver, worker
    from csp.security import CurrentUser
    from csp.services import (
        assignments,
        engagement,
        executions,
        expansion,
        intelligence,
        renewals,
        saved_views,
        success_plans,
        survey_inapp,
        survey_mail,
        survey_responses,
        survey_sends,
        surveys,
        tasks,
    )
    from csp.web.app import bootstrap_fake_cache

    residency.set_cell(cell)
    try:
        ensure_schema(db, real=not type(db.client).__module__.startswith("mongomock"))
        seed.run(db)
        crm = FakeCrmClient()
        for capability in ("csm_assignment", "health", "success_plans", "risk_plays"):
            crm.ownership[capability] = "csp"  # V1 after its capability cutovers: CSP owns these
        bootstrap_fake_cache(db, crm, demo_activities=True)
        survey_inapp.ensure_demo_app(db, survey_mail.base_url())

        def user(uid: str) -> CurrentUser:
            return CurrentUser.from_doc(db.users.find_one({"_id": uid}))

        def grant(uid: str):
            return access.grant_for(db, crm, user(uid))

        accounts = [aid for aid in (US, EU) if db.crm_accounts.find_one({"_id": aid, "deleted": False})]
        owners = {US: "csu_csm1", EU: "csu_csm2"}
        out: dict[str, str] = {}

        def step(name, fn):
            fn()
            out[name] = "ok"

        def tpl(key):
            return db.playbook_templates.find_one({"library_key": key})["_id"]

        def sid(key):
            return db.surveys.find_one({"library_key": key})["_id"]

        vp, ops = user("csu_vpcx"), user("csu_ops1")
        links: dict[str, str] = {}

        def account_work(aid: str, uid: str) -> None:
            """V1 work on one account (a function so each closure binds this account's values)."""
            me, g, acc = user(uid), grant(uid), _account(db, aid)
            step(f"activity:{aid}", lambda: engagement.add_activity(db, me, g, acc, "meeting", "Quarterly review",
                                                                    "Synthetic note", None))
            step(f"task:{aid}", lambda: tasks.add_manual(db, me, g, acc, {"title": "Collect the usage export"}))
            step(f"playbook:{aid}", lambda: executions.launch(db, me, g, acc, tpl("at_risk")))
            plan = {}
            step(f"success_plan:{aid}", lambda: plan.update(success_plans.save_plan(
                db, me, g, acc, {"status": "active", "summary": "FY27 goals"}, success_plans.owner_flag(db, crm))))
            step(f"objective:{aid}", lambda: success_plans.save_objective(db, me, g, acc, {
                "objective": "Cut review time by 40%", "outcome": "Faster audits", "metric": "Review cycle days",
                "baseline": "30", "target": "18", "current": "26", "owner_id": uid, "target_date": "2027-03-31",
                "status": "on_track", "progress_pct": "30", "evidence": "QBR deck", "version": plan["version"]},
                success_plans.owner_flag(db, crm)))
            ins = db.intelligence_insights.find_one({"account_id": aid, "kind": "sentiment"})
            if ins:
                step(f"insight_correction:{aid}", lambda: intelligence.correct(db, me, g, acc, ins["_id"], "positive",
                                                                                "Confirmed on the call"))
            renewal = db.crm_renewals.find_one({"account_id": aid, "deleted": False,
                                                "record.outcome": {"$in": ["Open", "Delayed"]}})
            if renewal:
                step(f"renewal_assessment:{aid}", lambda: renewals.save(db, me, g, acc, renewal["_id"], {
                    "risk": "medium", "confidence": "70", "sentiment": "neutral", "owner_id": uid,
                    "review_date": (date.today() + timedelta(days=14)).isoformat(), "strategy": "Exec review",
                    "next_action": "Book the QBR", "notes": "", "version": "0"}))
            product = db.crm_products.find_one({"deleted": False})["_id"]
            step(f"csql:{aid}", lambda: expansion.create(db, me, g, acc, {
                "name": "Extra sites", "type": "additional sites", "estimated_arr_usd": "18000",
                "expected_close_date": (date.today() + timedelta(days=60)).isoformat(), "additional_units": "2",
                "product_ids": [product], "business_need": "Two new sites join in Q2",
                "qualification_notes": "Agreed at the QBR"}, {product}))
            step(f"survey_email:{aid}", lambda: survey_sends.send_email(db, ops, grant("csu_ops1"), sid("csat"),
                                                                       [aid], "all"))
            token = {}
            step(f"survey_link:{aid}", lambda: token.update(t=survey_sends.create_link(
                db, me, g, sid("csat"), "account", aid, "", 7)[0]))
            step(f"survey_response:{aid}", lambda: survey_responses.submit(db, token["t"], {"a_q1": "4"}))
            step(f"survey_open_link:{aid}", lambda: links.update({aid: survey_sends.create_link(
                db, me, g, sid("csat"), "account", aid, "", 30)[0]}))  # emailed by V1, still unanswered

        for aid in accounts:
            account_work(aid, owners[aid])
        if accounts:
            target = accounts[0]
            step("assignment_change", lambda: assignments.change(db, crm, vp, grant("csu_vpcx"),
                                                                 _account(db, target), "csu_csm3", None, None,
                                                                 "Territory rebalance"))
        # a fully anonymous "anyone" link and its response (D-06)
        anon = sid("ces")
        draft = surveys.get(db, anon)["draft"]
        step("survey_anonymous", lambda: surveys.update_settings(db, ops, anon, {
            **draft, "anonymity": "anonymous", "reminder_days": ", ".join(map(str, draft["reminder_days"])),
            "expires_after_days": str(draft["expires_after_days"])}))
        step("survey_publish", lambda: surveys.publish(db, ops, anon))
        open_token = {}
        step("survey_open_link", lambda: open_token.update(t=survey_sends.create_link(
            db, ops, grant("csu_ops1"), anon, "open", "", "", 7, 100)[0]))
        step("survey_anonymous_response", lambda: survey_responses.submit(db, open_token["t"], {"a_q1": "6"}))
        # a registered in-app application (not the development demo app) and one signed request from it
        import base64

        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
        from cryptography.hazmat.primitives.serialization import Encoding, NoEncryption, PrivateFormat, PublicFormat
        key = Ed25519PrivateKey.generate()
        pub = base64.urlsafe_b64encode(key.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)).rstrip(b"=")
        inapp: dict = {}
        step("inapp_app", lambda: inapp.update(app_id=survey_inapp.register_app(
            db, ops, {"name": "Portal", "origin": "https://portal.example.com", "public_key": pub.decode()},
            allow_http=False)))
        step("inapp_placement", lambda: survey_inapp.save_placement(db, ops, {
            "app_id": inapp["app_id"], "survey_id": sid("post_support_csat"), "context": "ticket_closed",
            "c_match": "all"}))
        home_acc = accounts[0]  # the first account this database holds (a cell holds one region's only)
        contact = db.crm_contacts.find_one({"deleted": False, "record.accounts.account_id": home_acc})
        payload = json.dumps({"account_id": home_acc, "contact_id": contact["_id"],
                              "context": "ticket_closed"}).encode()
        its = str(int(time.time()))
        isig = base64.urlsafe_b64encode(key.sign(its.encode() + b"." + payload)).rstrip(b"=").decode()

        def inapp_request():
            app = survey_inapp.verify(db, inapp["app_id"], its, isig, payload)
            survey_inapp.request_survey(db, app, json.loads(payload))
        step("inapp_request", inapp_request)
        inapp["private_key"] = base64.urlsafe_b64encode(
            key.private_bytes(Encoding.Raw, PrivateFormat.Raw, NoEncryption())).rstrip(b"=").decode()
        step("saved_view", lambda: saved_views.save(db, vp, "dashboard", "Ireland", {"data_region": "eu-west-1"},
                                                     shared=True))
        # one CRM event, signed as the CRM would (stored in the inbox)
        ev = {"id": "evt_01JF3Q8T6M2Y9W4K7B5N1CV001", "type": "account.updated", "occurred_at": "2026-12-09T14:05:00Z",
              "source": "fake-crm", "schema_version": "1.0",
              "record": {"object": "account", "id": home_acc, "account_id": home_acc, "version": 1},
              "changed_fields": ["website"], "data_region": _account(db, home_acc)["data_region"], "synthetic": True}
        body = json.dumps(ev).encode()
        ts = str(int(time.time()))
        settings = type("S", (), {"crm_event_secret": EVENT_SECRET, "crm_event_secret_previous": None})()
        step("crm_event", lambda: receiver.receive(db, settings, {
            "x-crm-event-id": ev["id"], "x-crm-timestamp": ts, "x-crm-signature": receiver.sign(EVENT_SECRET, ts, body)},
            body))
        step("worker_pass", lambda: [worker.run_job(db, crm, n, force=True) for n in worker.JOBS])
        step("outbox_delivered", lambda: outbox.deliver(db, crm))
        step("overdue_escalation", lambda: tasks.escalate_overdue(db, 0, utcnow() + timedelta(days=30)))
        step("drained", lambda: drain(db, crm))  # the freeze: immediate work done (D-08)
        if factor:  # volume last: it copies cached accounts the fake CRM does not know, which a CRM sync would drop
            sys.path.insert(0, str(Path(__file__).resolve().parent))
            import synthetic_volume
            step("synthetic_volume", lambda: synthetic_volume.grow(db, factor))
        db.meta.update_one({"_id": "v1_baseline"}, {"$set": {"built_at": utcnow(), "cell": cell, "factor": factor,
                                                            "synthetic": True}}, upsert=True)
        links["open"] = open_token["t"]
        return {"steps": out, "inapp": inapp, "links": links}
    finally:
        residency.set_cell(None)


def drain(db: Database, crm, passes: int = 6) -> None:
    """Run the V1 worker until no immediate work is left (the freeze, D-08). Delayed work stays queued."""
    from csp.integration import worker
    from csp.migration.v1 import freeze_findings
    for _ in range(passes):
        if not freeze_findings(db):
            return
        for name in worker.JOBS:
            worker.run_job(db, crm, name, force=True)
    left = freeze_findings(db)
    if left:
        raise RuntimeError(f"V1 work did not drain: {left}")


def main(argv: list[str] | None = None) -> None:
    import pymongo
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--uri", required=True)
    parser.add_argument("--db", required=True)
    parser.add_argument("--cell", choices=["us-east-1", "eu-west-1"])
    parser.add_argument("--factor", type=int, default=0)
    args = parser.parse_args(argv)
    db = pymongo.MongoClient(args.uri, tz_aware=True)[args.db]
    if db.list_collection_names():
        raise SystemExit(f"{args.db!r} is not empty")
    print(json.dumps(build(db, args.cell, args.factor)["steps"], indent=1))  # noqa: T201 - CLI output (no key)


if __name__ == "__main__":
    main()
