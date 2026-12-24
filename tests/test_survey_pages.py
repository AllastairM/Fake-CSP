"""Guide Phase 9: survey pages, the public response page (no session, no referrer, tokens never logged) and the
account Surveys tab."""
import json
import re

import pytest

from csp.services import survey_mail, survey_sends
from tests.conftest import csrf_of

ACC = "acc_00112"


@pytest.fixture(autouse=True)
def outbox():
    saved = dict(survey_mail._STATE)
    survey_mail._STATE.update(sender=survey_mail.OutboxSender(), keep_links=True)
    yield
    survey_mail._STATE.update(saved)


def _sid(db, key):
    return db.surveys.find_one({"library_key": key})["_id"]


def test_survey_pages_render_for_each_role(db, client_for):
    sid = _sid(db, "relationship_nps")
    ops = client_for("csu_ops1")
    for path in ["/surveys", "/surveys?view=sends", "/surveys?view=inapp", "/surveys?view=outbox",
                 "/surveys?view=requests", "/surveys?view=settings", "/surveys/results", f"/surveys/{sid}",
                 f"/surveys/{sid}/preview", f"/surveys/{sid}/preview?version=1", f"/surveys/results?survey={sid}"]:
        r = ops.get(path)
        assert r.status_code == 200, path
        assert ' style="' not in r.text, path
    csm = client_for("csu_csm1")
    assert csm.get(f"/surveys/{sid}/send?account={ACC}").status_code == 200
    assert csm.get("/surveys?view=outbox").status_code == 200  # every role, own accounts only (CSP-D-172)
    sup = client_for("csu_sup1")
    assert sup.get("/surveys").status_code == 200  # the survey studio, as for every role (CSP-D-172)
    r = sup.get("/surveys/results")
    assert r.status_code == 200 and "Survey results" in r.text
    assert sup.get(f"/surveys/{sid}").status_code == 200
    assert client_for("csu_onb1").get("/surveys/results").status_code == 200  # CSP-D-172: every role, surveys
    assert csm.get(f"/accounts/{ACC}?tab=surveys").status_code == 200


def test_build_publish_send_and_answer_through_the_pages(db, client_for):
    ops = client_for("csu_vpcx")
    tok = csrf_of(ops, "/surveys")
    r = ops.post("/surveys/new", data={"csrf_token": tok, "name": "Support pulse", "type": "csat"}, follow_redirects=False)
    assert r.status_code == 303
    sid = r.headers["location"].rsplit("/", 1)[1]
    s = db.surveys.find_one({"_id": sid})
    ops.post(f"/surveys/{sid}/questions", data={"csrf_token": tok, "kind": "single", "version": s["version"]})
    key = db.surveys.find_one({"_id": sid})["draft"]["questions"][-1]["key"]
    ops.post(f"/surveys/{sid}/questions/{key}", data={"csrf_token": tok, "text": "Which channel did you use?",
                                                       "options": "Phone\nChat\nEmail",
                                                       "version": db.surveys.find_one({"_id": sid})["version"]})
    r = ops.post(f"/surveys/{sid}/publish", data={"csrf_token": tok, "version": db.surveys.find_one({"_id": sid})["version"]})
    assert "Version 1 published" in r.text
    csm = client_for("csu_csm1")
    t2 = csrf_of(csm, f"/surveys/{sid}/send?account={ACC}")
    r = csm.post(f"/surveys/{sid}/send/link", data={"csrf_token": t2, "audience": "contact", "account_id": ACC,
                                                     "contact_id": "con_00420", "expires_in_days": "7"})
    link = re.search(r'id="the-link"[^>]*value="([^"]+)"', r.text).group(1)
    assert "/s/" in link and "shown only once" in r.text
    path = "/s/" + link.split("/s/", 1)[1]
    anon = client_for(None)
    page = anon.get(path)
    assert page.status_code == 200 and "Which channel did you use?" in page.text and "csrf_token" not in page.text
    assert page.headers["referrer-policy"] == "no-referrer" and page.headers["cache-control"] == "no-store"
    assert "frame-ancestors 'none'" in page.headers["content-security-policy"]
    assert "set-cookie" not in page.headers
    bad = anon.post(path, data={"a_q2": "Fine"})
    assert bad.status_code == 422 and "Please answer" in bad.text and "Fine" in bad.text  # answers kept
    ok = anon.post(path, data={"a_q1": "2", "a_q2": "Slow", "a_q3": "Chat"})
    assert ok.status_code == 200 and "Thank you" in ok.text
    again = anon.get(path)
    assert again.status_code == 410 and "Already answered" in again.text
    resp = db.survey_responses.find_one({"survey_id": sid})
    assert resp["answers"] == {"q1": 2, "q2": "Slow", "q3": "Chat"} and resp["category"] == "Dissatisfied"
    detail = csm.get(f"/surveys/responses/{resp['_id']}").text
    assert "Everly" in detail and "Dissatisfied" in detail
    tab = csm.get(f"/accounts/{ACC}?tab=surveys").text
    assert "Support pulse" in tab and "Dissatisfied" in tab
    results = ops.get(f"/surveys/results?survey={sid}").text
    assert "0% satisfied" in results and "Which channel did you use?" in results


def test_email_send_page_and_outbox(db, client_for):
    sid = _sid(db, "csat")
    csm = client_for("csu_csm1")
    tok = csrf_of(csm, f"/surveys/{sid}/send")
    r = csm.post(f"/surveys/{sid}/send/email", data={"csrf_token": tok, "account_ids": [ACC], "audience": "primary"})
    assert r.status_code == 200 and "3 invitations queued" in r.text and "Everly" in r.text
    ops = client_for("csu_vpcx")
    out = ops.get("/surveys?view=outbox").text
    assert "No email provider is approved" in out and "morgan.everly.420@" in out
    assert "Survey sent: Customer satisfaction (CSAT)" in csm.get(f"/accounts/{ACC}?tab=timeline").text


def test_public_page_errors_and_tokens_never_logged(db, client_for, caplog):
    anon = client_for(None)
    with caplog.at_level("INFO"):
        r = anon.get("/s/not-a-real-token-abc")
        anon.post("/s/not-a-real-token-abc/dismiss")
    assert r.status_code == 404 and "Survey not found" in r.text
    paths = [getattr(x, "path", "") for x in caplog.records if x.getMessage() == "request"]
    assert paths == ["/s/[token]", "/s/[token]/dismiss"]
    app_records = [x for x in caplog.records if x.name.startswith("csp")]  # httpx logs the test client's own URL
    assert app_records and not any("not-a-real-token-abc" in (x.getMessage() + str(x.__dict__)) for x in app_records)


def test_identity_is_hidden_from_roles_without_survey_identity(db, client_for, user, app_factory):
    from csp import access
    app = app_factory()
    csm = user("csu_csm1")
    grant = access.grant_for(db, app.state.crm, csm)
    tok, dist = survey_sends.create_link(db, csm, grant, _sid(db, "csat"), "contact", ACC, "con_00420", 7)
    from csp.services import survey_responses
    r = survey_responses.submit(db, tok, {"a_q1": "5"})
    exec_page = client_for("csu_ceo").get(f"/surveys/responses/{r['_id']}")
    assert exec_page.status_code == 200 and "Everly" not in exec_page.text and "Hidden for your role" in exec_page.text
    assert "Everly" in client_for("csu_csm1").get(f"/surveys/responses/{r['_id']}").text


def test_inapp_admin_page_and_registration(db, client_for):
    ops = client_for("csu_ops1")
    tok = csrf_of(ops, "/surveys?view=inapp")
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
    pem = Ed25519PrivateKey.generate().public_key().public_bytes(Encoding.PEM, PublicFormat.SubjectPublicKeyInfo).decode()
    r = ops.post("/surveys/inapp/apps", data={"csrf_token": tok, "name": "Partner portal",
                                              "origin": "https://portal.example.com", "public_key": pem})
    assert r.status_code == 200 and "Partner portal" in r.text
    lead = client_for("csu_csm1")  # registering apps stays with CS leaders, managers and Ops
    r = lead.post("/surveys/inapp/apps", data={"csrf_token": csrf_of(lead, "/surveys"), "name": "X",
                                               "origin": "https://x.example.com", "public_key": pem})
    assert r.status_code == 403 and not db.survey_apps.find_one({"name": "X"})


def test_inapp_api_rejects_bad_bodies(db, client_for):
    c = client_for(None)
    assert c.post("/api/inapp/v1/survey", content=b"{}").status_code == 401
    assert c.post("/api/inapp/v1/survey", content=json.dumps({"x": "y" * 5000}).encode()).status_code == 413
