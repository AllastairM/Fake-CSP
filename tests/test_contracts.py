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


def test_only_four_writes_and_each_needs_an_idempotency_key():
    """CSM assignment, health summary, CSQL expansion, and (contract 1.5.0, CSP-D-173) the survey result
    projection, which is two operations: the survey header and one result."""
    writes = [(m, p, op) for p, ops in OPENAPI["paths"].items() for m, op in ops.items()
              if m in {"put", "post", "patch", "delete"}]
    assert sorted(p for _m, p, _op in writes) == ["/accounts/{account_id}/csm-assignment",
                                                  "/accounts/{account_id}/health-summary",
                                                  "/opportunities/expansion", "/survey-results/{result_id}",
                                                  "/surveys/{survey_id}"]
    for _m, _p, op in writes:
        assert "#/components/parameters/IdempotencyKey" in [x.get("$ref") for x in op.get("parameters", [])]


# ---- contract 1.4.0: the batch sync region filter (CSP-D-125) -------------------------------------------------

def test_both_sync_routes_take_an_optional_region_of_the_data_regions():
    param = OPENAPI["components"]["parameters"]["SyncRegion"]
    assert param["in"] == "query" and param["name"] == "region" and not param.get("required")
    assert param["schema"] == {"$ref": "#/components/schemas/DataRegion"}
    for path in ("/sync/{object}", "/sync/{object}/ids"):
        refs = [p.get("$ref") for p in OPENAPI["paths"][path]["get"]["parameters"]]
        assert "#/components/parameters/SyncRegion" in refs, path
    from csp.crm_client.fake import SYNC_REGIONS
    assert set(SYNC_REGIONS) == set(SCHEMAS["DataRegion"]["enum"])


@pytest.mark.parametrize("region", ["us-east-1", "eu-west-1"])
def test_fake_region_filtered_sync_matches_the_contract_and_holds_only_that_region(region):
    fake = FakeCrmClient()
    here = {a["id"] for a in fake._data["accounts"] if a["data_region"] == region}
    assert here and len(here) < len(fake._data["accounts"])
    for obj in ("account", "hierarchy_edge", "contact", "product", "contract", "subscription", "renewal",
                "arr_movement", "opportunity", "usage_summary", "user"):
        page = fake.sync_page(integration(), obj, limit=1000, region=region)
        assert_valid("SyncPage", page)
        ids = fake.sync_ids(integration(), obj, region=region)
        assert_valid("SyncIdsPage", ids)
        assert {i["id"] for i in ids["items"]} == {i["id"] for i in page["items"]}, obj
        everything = fake.sync_page(integration(), obj, limit=1000)["items"]
        for item in page["items"]:
            rec = item["record"]
            if obj == "account":
                assert rec["data_region"] == region
            elif obj == "hierarchy_edge":
                assert {rec["parent_id"], rec["child_id"]} & here
            elif obj == "contact":
                assert rec["accounts"] and {link["account_id"] for link in rec["accounts"]} <= here
            elif obj in ("product", "user"):
                pass
            else:
                assert rec["account_id"] in here, obj
        if obj in ("product", "user"):  # the same for every region
            assert len(page["items"]) == len(everything)


def test_fake_refuses_an_unknown_region_and_a_cursor_of_another_region():
    from csp.crm_client import CrmRejected
    fake = FakeCrmClient()
    with pytest.raises(CrmRejected) as bad:
        fake.sync_page(integration(), "account", region="ap-south-1")
    assert bad.value.code == "invalid_parameter"
    with pytest.raises(CrmRejected) as bad:
        fake.sync_ids(integration(), "account", region="local")
    assert bad.value.code == "invalid_parameter"
    eu = fake.sync_page(integration(), "account", limit=2, region="eu-west-1")["next_cursor"]
    assert eu
    for other in ("us-east-1", None):
        with pytest.raises(CrmRejected) as bad:
            fake.sync_page(integration(), "account", cursor=eu, limit=2, region=other)
        assert bad.value.code == "cursor_invalid"
    unfiltered = fake.sync_page(integration(), "account", limit=2)["next_cursor"]
    with pytest.raises(CrmRejected):
        fake.sync_page(integration(), "account", cursor=unfiltered, limit=2, region="eu-west-1")


def test_fake_pages_send_an_account_to_the_region_it_left_but_its_id_list_does_not():
    fake = FakeCrmClient()
    acc = next(a for a in fake._data["accounts"] if a["data_region"] == "eu-west-1")
    fake.move_account(acc["id"], "us-east-1")
    eu_page = {i["id"]: i for i in fake.sync_page(integration(), "account", limit=1000, region="eu-west-1")["items"]}
    assert eu_page[acc["id"]]["record"]["data_region"] == "us-east-1"  # sent once more, with its new region
    eu_ids = {i["id"] for i in fake.sync_ids(integration(), "account", region="eu-west-1")["items"]}
    assert acc["id"] not in eu_ids
    us_ids = {i["id"] for i in fake.sync_ids(integration(), "account", region="us-east-1")["items"]}
    assert acc["id"] in us_ids
