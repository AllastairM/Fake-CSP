"""V2 Phase 10: survey results to the CRM, the fourth contract write (contract 1.5.0; CSP-D-173, CSP-D-174,
CSP-D-188; Fake-CRM T-32). Stable ids, idempotent versioned upserts, retry, reconciliation, sync status, and the
anonymity rules: hidden respondents never carry a contact, an invitation or a time; fully anonymous ones are never
sent."""
from datetime import timedelta

import pytest

from csp.crm_client import CrmRejected
from csp.crm_client.contract import problems
from csp.db import utcnow
from csp.integration import outbox
from csp.services import survey_projection, survey_responses, survey_sends, surveys

from .test_survey_flows import ACC, _email, _set_anonymity, _sid, _tokens, env, mail  # noqa: F401 (fixtures)


def _crm(env):  # noqa: F811
    crm = env.app.state.crm
    crm._store()
    return crm


def _held(crm, kind="survey_result") -> dict:
    return crm._store()[kind]


def _n(db) -> int:
    """Published library surveys in the seed: each header is sent once."""
    return db.surveys.count_documents({"status": {"$in": list(survey_projection.SENT_STATUSES)}})


def _deliver(db, env) -> dict:  # noqa: F811
    return outbox.deliver(db, _crm(env), "test")


def test_named_invitations_and_responses_reach_the_crm_once(db, env, user):  # noqa: F811
    out = _email(db, env, user)
    env.run()  # invitations delivered
    queued = survey_projection.run(db)
    assert queued == {"surveys": _n(db), "invitations": 3, "responses": 0}
    assert _deliver(db, env) == {"sent": _n(db) + 3}
    crm = _crm(env)
    sid = _sid(db, "relationship_nps")
    assert _held(crm, "survey")[sid]["anonymity"] == "none" and _held(crm, "survey")[sid]["status"] == "published"
    results = _held(crm)
    assert len(results) == 3 and all(r["response"] is None and r["invitation"]["status"] == "delivered"
                                     for r in results.values())
    assert all(rid.startswith("sdi_") and r["contact_id"] and r["account_id"] == ACC for rid, r in results.items())
    # nothing changed: reprocessing queues nothing and the CRM keeps three
    assert survey_projection.run(db) == {"surveys": 0, "invitations": 0, "responses": 0}
    # a contact answers: the invitation's result is sent again at once, now carrying the response
    tok = _tokens(db, out["_id"])[0]
    resp = survey_responses.submit(db, tok, {"a_q1": "3", "a_q2": "Synthetic comment: support has been slow"})
    assert _deliver(db, env) == {"sent": 1}
    r = _held(crm)[resp["distribution_id"]]
    assert r["result_version"] == 2 and r["invitation"]["status"] == "responded"
    assert r["response"]["response_id"] == resp["_id"] and r["response"]["score"] == 3
    assert r["response"]["category"] == "Detractor" and r["response"]["completed_at"]
    texts = {a["question_key"]: a for a in r["response"]["answers"]}
    assert texts["q2"]["kind"] == "text" and texts["q2"]["value"].startswith("Synthetic comment")
    assert texts["q1"]["question_text"]
    assert len(_held(crm)) == 3  # the response did not add a fourth result
    assert survey_projection.run(db)["responses"] == 0  # its invitation carries it
    assert survey_projection.reconcile(db, crm) == {"checked": _n(db) + 3, "resent": 0}
    for body in [*_held(crm).values()]:
        assert problems("SurveyResultWrite", body) == []
    assert problems("SurveyWrite", _held(crm, "survey")[sid]) == []


def test_invitation_status_changes_are_sent_with_a_newer_version(db, env, user):  # noqa: F811
    _email(db, env, user)
    survey_projection.run(db)
    _deliver(db, env)
    assert survey_sends.expire_due(db, utcnow() + timedelta(days=15)) == 3
    assert survey_projection.run(db)["invitations"] == 3
    assert _deliver(db, env) == {"sent": 3}
    assert {r["invitation"]["status"] for r in _held(_crm(env)).values()} == {"expired"}
    assert {r["result_version"] for r in _held(_crm(env)).values()} == {2}


def test_hide_person_results_carry_no_contact_invitation_or_time_and_wait_for_their_day(db, env, user):  # noqa: F811
    _set_anonymity(db, user, "relationship_nps", "hide_person")
    out = _email(db, env, user)
    env.run()
    resp = survey_responses.submit(db, _tokens(db, out["_id"])[0], {"a_q1": "10", "a_q2": "Synthetic hidden praise"})
    assert survey_projection.run(db) == {"surveys": _n(db), "invitations": 0, "responses": 0}  # same day: none yet
    assert survey_projection.run(db, utcnow() + timedelta(days=1))["responses"] == 1
    assert _deliver(db, env) == {"sent": _n(db) + 1}
    body = _held(_crm(env))[resp["_id"]]
    assert body["anonymity"] == "hide_person" and body["account_id"] == ACC
    assert body["contact_id"] is None and body["invitation"] is None and body["response"]["completed_at"] is None
    assert body["response"]["completed_on"] == resp["submitted_at"].date().isoformat()
    assert problems("SurveyResultWrite", body) == []
    # the audit names the survey, never the response (CSP-D-148)
    assert not db.audit_log.find_one({"record_id": resp["_id"]})
    assert db.audit_log.find_one({"action": "survey_result_writeback_sent", "record_id": resp["survey_id"]})


def test_fully_anonymous_responses_are_never_sent(db, env, user):  # noqa: F811
    _set_anonymity(db, user, "relationship_nps", "anonymous")
    out = _email(db, env, user)
    survey_responses.submit(db, _tokens(db, out["_id"])[0], {"a_q1": "2"})
    assert survey_projection.run(db, utcnow() + timedelta(days=2)) == {"surveys": _n(db), "invitations": 0,
                                                                      "responses": 0}
    _deliver(db, env)
    assert _held(_crm(env)) == {}


def test_named_account_link_responses_are_results_of_their_own(db, env, user):  # noqa: F811
    csm = user("csu_csm1")
    tok, _ = survey_sends.create_link(db, csm, env.grant("csu_csm1"), _sid(db, "csat"), "account", ACC, "", 7, 2)
    r = survey_responses.submit(db, tok, {"a_q1": "5"})
    assert _deliver(db, env) == {"sent": 1}
    body = _held(_crm(env))[r["_id"]]
    assert body["contact_id"] is None and body["invitation"] is None and body["response"]["completed_at"]


def test_a_failed_sync_is_visible_audited_and_retryable(db, env, user, monkeypatch):  # noqa: F811
    _email(db, env, user)
    survey_projection.run(db)
    crm = _crm(env)
    real = crm.put_survey_result

    def refuse(acting, result_id, body, key):
        raise CrmRejected("contact_id is not a contact of this account or site")

    monkeypatch.setattr(crm, "put_survey_result", refuse)
    assert _deliver(db, env) == {"sent": _n(db), "failed": 3}
    sid = _sid(db, "relationship_nps")
    status = survey_projection.sync_status(db, sid)
    assert status["counts"] == {"sent": 1, "failed": 3} and len(status["failed"]) == 3
    assert "not a contact" in status["failed"][0]["last_error"]
    assert db.audit_log.count_documents({"action": "survey_result_writeback_failed", "record_id": sid}) == 3
    monkeypatch.setattr(crm, "put_survey_result", real)
    for f in status["failed"]:
        outbox.retry_failed(db, user("csu_ops1"), f["_id"])
    assert db.audit_log.count_documents({"action": "integration_retry"}) == 3
    assert _deliver(db, env) == {"sent": 3}
    assert survey_projection.sync_status(db, sid)["counts"] == {"sent": 4}


def test_reconcile_resends_what_the_crm_is_missing_or_asks_for(db, env, user):  # noqa: F811
    _email(db, env, user)
    survey_projection.run(db)
    _deliver(db, env)
    crm = _crm(env)
    lost = sorted(_held(crm))[0]
    del _held(crm)[lost]
    asked = sorted(_held(crm))[0]
    crm.request_survey_resend("survey_result", asked)
    assert survey_projection.reconcile(db, crm) == {"checked": _n(db) + 3, "resent": 2}
    assert _deliver(db, env) == {"sent": 2}
    assert _held(crm)[lost]["result_version"] == 2 and _held(crm)[asked]["result_version"] == 2
    assert survey_projection.reconcile(db, crm)["resent"] == 0
    assert len(_held(crm)) == 3


def test_older_or_repeated_versions_never_overwrite(db, env, user):  # noqa: F811
    _email(db, env, user)
    survey_projection.run(db)
    crm = _crm(env)
    first = db.crm_outbox.find_one({"kind": "survey_result"})
    _deliver(db, env)
    again = crm.put_survey_result(outbox_integration(), first["record_id"], first["body"], first["idempotency_key"])
    assert again["replayed"] is True
    from csp.crm_client import CrmConflict
    with pytest.raises(CrmConflict) as exc:
        crm.put_survey_result(outbox_integration(), first["record_id"], first["body"], "another-key-0001")
    assert exc.value.code == "version_conflict"


def outbox_integration():
    from csp.crm_client import integration
    return integration()


def test_site_results_carry_the_site_and_its_parent(db, env, user):  # noqa: F811
    site = db.crm_accounts.find_one({"record.org_role": "Site", "deleted": False})
    if site is None:
        pytest.skip("fixture has no site accounts")
    parent = site["record"].get("parent_id")
    assert survey_projection._place(db, site["_id"]) == ((parent, site["_id"]) if parent else (site["_id"], None))
    assert survey_projection._place(db, ACC) == (ACC, None)


def test_headers_are_sent_only_from_the_home_region(db, env, user):  # noqa: F811
    db.meta.update_one({"_id": "tenant"}, {"$set": {"home_region": "elsewhere"}})
    assert not surveys.is_home(db)
    assert survey_projection.run(db)["surveys"] == 0
    assert not survey_projection.project_survey(db, _sid(db, "relationship_nps"))


def test_invitations_carry_the_respondent_notice(db, env, user):  # noqa: F811
    out = _email(db, env, user)
    msgs = list(db.survey_messages.find({"send_id": out["_id"]}))
    assert msgs and all(m["body"].endswith(survey_sends.RESPONDENT_NOTICE) for m in msgs)
    assert "health" in survey_sends.RESPONDENT_NOTICE


def test_survey_page_shows_crm_sync_and_retry(db, env, user, client_for, monkeypatch):  # noqa: F811
    _email(db, env, user)
    survey_projection.run(db)
    crm = _crm(env)
    monkeypatch.setattr(crm, "put_survey_result", lambda *a, **k: (_ for _ in ()).throw(CrmRejected("refused")))
    _deliver(db, env)
    sid = _sid(db, "relationship_nps")
    ops = client_for("csu_ops1").get(f"/surveys/{sid}").text
    assert "Results in the CRM" in ops and "Failed 3" in ops and "Sent 1" in ops and "Retry" in ops
    csm = client_for("csu_csm1").get(f"/surveys/{sid}").text
    assert "Results in the CRM" in csm and "/integration-health/outbox/" not in csm
