"""Contract tests: the fake CRM client returns exactly the shapes in contracts/,
and the contracts never carry restricted CRM data classes."""
from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml
from jsonschema import Draft202012Validator, FormatChecker

from csp.crm_client import RESTRICTED_FIELDS, Acting, integration
from csp.crm_client.fake import FakeCrmClient

ROOT = Path(__file__).resolve().parents[1]
OPENAPI = yaml.safe_load((ROOT / "contracts" / "crm-api" / "openapi.yaml").read_text(encoding="utf-8"))
EVENT_SCHEMA = json.loads((ROOT / "contracts" / "events" / "crm-change-event.schema.json").read_text(encoding="utf-8"))
SCHEMAS = OPENAPI["components"]["schemas"]
crm = FakeCrmClient()
EMAILS = {u["id"]: u["email"] for u in crm._data["users"]}


def as_user(crm_user_id: str) -> Acting:
    return Acting(crm_user_id, EMAILS[crm_user_id])


def validator(name: str) -> Draft202012Validator:
    return Draft202012Validator({"$ref": f"#/components/schemas/{name}", "components": OPENAPI["components"]},
                                format_checker=FormatChecker())


def assert_valid(name: str, instance) -> None:
    errors = sorted(validator(name).iter_errors(instance), key=lambda e: list(e.path))
    assert not errors, f"{name}: " + "; ".join(f"{list(e.path)}: {e.message}" for e in errors[:5])


def test_openapi_document_is_well_formed():
    assert OPENAPI["openapi"].startswith("3.1")
    for schema in SCHEMAS.values():
        Draft202012Validator.check_schema(schema)
    Draft202012Validator.check_schema(EVENT_SCHEMA)


@pytest.mark.parametrize("crm_user", ["usr_vpcx", "usr_csm1", "usr_sup1", "usr_ae1", "usr_onb1"])
def test_account_pages_match_the_contract(crm_user):
    cursor = None
    while True:
        page = crm.list_accounts(as_user(crm_user), limit=20, cursor=cursor)
        assert_valid("AccountPage", page)
        cursor = page["next_cursor"]
        if not cursor:
            break


@pytest.mark.parametrize("crm_user", ["usr_vpcx", "usr_sup1"])
def test_child_records_match_the_contract(crm_user):
    acting = as_user(crm_user)
    for acc in crm.list_accounts(acting, limit=200)["items"]:
        assert_valid("Account", crm.get_account(acting, acc["id"]))
        for c in crm.list_contacts(acting, acc["id"]):
            assert_valid("Contact", c)
        for r in crm.list_renewals(acting, acc["id"]):
            assert_valid("Renewal", r)
        for s in crm.list_subscriptions(acting, acc["id"]):
            assert_valid("Subscription", s)
        usage = crm.get_usage(acting, acc["id"])
        if usage:
            assert_valid("UsageSummary", usage)


def test_directory_access_grant_and_meta_match_the_contract():
    for u in crm.list_users(integration()):
        assert_valid("User", u)
    for crm_user in ["usr_vpcx", "usr_csm1", "usr_sup1", "usr_hr1"]:
        assert_valid("AccessGrant", crm.get_access(as_user(crm_user)))
    assert_valid("Meta", crm.get_meta())


def test_pre_cutover_health_is_the_crm_colour_with_no_prd_status():
    healths = [a["health"] for a in crm._data["accounts"] if a["health"]]
    assert healths and all(h["status"] is None and h["crm_status"] in {"Green", "Yellow", "Red"}
                           and h["source"] == "crm" for h in healths)


def test_health_summary_write_example_matches_the_contract():
    ok = {"score": 64, "status": "Monitor", "crm_status": "Yellow", "trend": "down", "score_change": -6,
          "computed_at": "2026-12-08T09:00:00Z", "model_id": "hm_default", "model_version": 3,
          "csp_url": "https://fake-csp.example/accounts/acc_00001", "summary_version": 12}
    assert_valid("HealthSummaryWrite", ok)
    assert list(validator("HealthSummaryWrite").iter_errors({**ok, "score": 140}))
    assert list(validator("HealthSummaryWrite").iter_errors({**ok, "status": "Blue"}))


EVENT = {"id": "evt_01JF0Q6Z3S8H4K2M5N7P9R1T3V", "type": "renewal.updated", "occurred_at": "2026-12-08T09:00:00Z",
         "source": "fake-crm", "schema_version": "1.0", "data_region": "us-east-1",
         "record": {"object": "renewal", "id": "ren_00001", "account_id": "acc_00001", "version": 4},
         "changed_fields": ["forecast_confidence"]}


def test_change_event_examples():
    v = Draft202012Validator(EVENT_SCHEMA, format_checker=FormatChecker())
    assert not list(v.iter_errors(EVENT))
    product = {**EVENT, "type": "product.updated", "data_region": None,
               "record": {"object": "product", "id": "prd_001", "account_id": None, "version": 2}}
    assert not list(v.iter_errors(product))
    for bad in ({**EVENT, "record": {**EVENT["record"], "phi_notes": "synthetic"}},  # no record data
                {**EVENT, "id": "evt_0001"},  # ULID ids only
                {**EVENT, "record": {**EVENT["record"], "version": "2026-12-08"}}):  # integer versions
        assert list(v.iter_errors(bad))


def _property_names(node) -> set[str]:
    names: set[str] = set()
    if isinstance(node, dict):
        names |= set((node.get("properties") or {}).keys())
        for value in node.values():
            names |= _property_names(value)
    elif isinstance(node, list):
        for value in node:
            names |= _property_names(value)
    return names


def test_contracts_never_include_restricted_crm_fields():
    leaked = RESTRICTED_FIELDS & (_property_names(OPENAPI) | _property_names(EVENT_SCHEMA))
    assert not leaked, f"restricted CRM fields in contract: {sorted(leaked)}"


def test_every_call_needs_the_service_key_and_a_signed_assertion():
    assert OPENAPI["security"] == [{"serviceKey": [], "cspAssertion": []}]
    names = {p.get("name") for p in OPENAPI["components"].get("parameters", {}).values()}
    assert "X-Acting-User" not in names  # withdrawn (P1-AD-01, PRD 14.3)
    for path, ops in OPENAPI["paths"].items():
        for method, op in ops.items():
            if isinstance(op, dict) and "security" in op:
                assert op["security"] == OPENAPI["security"], f"{method.upper()} {path} overrides security"


def test_only_three_writes_and_each_needs_an_idempotency_key():
    writes = [(m, p, op) for p, ops in OPENAPI["paths"].items() for m, op in ops.items()
              if m in {"put", "post", "patch", "delete"}]
    assert len(writes) == 3
    for _m, _p, op in writes:
        assert "#/components/parameters/IdempotencyKey" in [x.get("$ref") for x in op.get("parameters", [])]
