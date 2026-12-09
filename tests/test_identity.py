"""CSP users are matched to CRM users by verified email at every sign-in (ROLE_MAPPING section 2)."""
from csp.crm_client import integration
from csp.crm_client.fake import FakeCrmClient
from csp.identity import find_crm_user, link_crm_user

crm = FakeCrmClient()


def test_seed_users_start_unlinked(db):
    assert db.users.count_documents({"crm_user_id": {"$exists": True}}) == 0


def test_sign_in_links_by_email_and_caches_the_directory(client_for, db):
    client_for("csu_csm1")
    u = db.users.find_one({"_id": "csu_csm1"})
    assert u["crm_user_id"] == "usr_csm1" and u["crm_matched_at"] and u["last_login_at"]
    assert db.audit_log.find_one({"action": "crm_linked", "record_id": "csu_csm1"})
    assert db.crm_users.find_one({"_id": "usr_csm1"})["name"] == "Sam Patel"
    assert db.crm_users.count_documents({}) == len(crm._data["users"])


def test_every_seeded_user_except_the_admin_matches_one_active_crm_user(db):
    users = crm.list_users(integration())
    for u in db.users.find():
        match = find_crm_user(users, u["email"])
        if u["is_admin"]:
            assert match is None
        else:
            assert match and match["active"] and match["email"] == u["email"]


def test_matching_is_case_insensitive_and_ignores_inactive_users():
    users = [{"id": "usr_a", "email": "Pat@Example.com", "active": True},
             {"id": "usr_b", "email": "old@example.com", "active": False}]
    assert find_crm_user(users, "pat@example.com")["id"] == "usr_a"
    assert find_crm_user(users, "old@example.com") is None


def test_ambiguous_email_is_not_matched():
    users = [{"id": "usr_a", "email": "x@example.com", "active": True},
             {"id": "usr_b", "email": "x@example.com", "active": True}]
    assert find_crm_user(users, "x@example.com") is None


def test_lost_match_clears_the_link(db):
    db.users.update_one({"_id": "csu_csm1"}, {"$set": {"email": "left@example.com", "crm_user_id": "usr_csm1"}})
    doc = link_crm_user(db, crm, db.users.find_one({"_id": "csu_csm1"}))
    assert "crm_user_id" not in doc
    assert db.audit_log.find_one({"action": "crm_link_lost", "record_id": "csu_csm1"})


def test_crm_down_keeps_the_link_and_audits(db):
    from csp.crm_client.http import HttpCrmClient
    db.users.update_one({"_id": "csu_csm1"}, {"$set": {"crm_user_id": "usr_csm1"}})
    doc = link_crm_user(db, HttpCrmClient(None, None, None), db.users.find_one({"_id": "csu_csm1"}))
    assert doc["crm_user_id"] == "usr_csm1"
    assert db.audit_log.find_one({"action": "crm_match_skipped"})
