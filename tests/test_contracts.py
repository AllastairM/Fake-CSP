"""Contract tests: the fake CRM client returns exactly the shapes in contracts/,
and the contracts never carry restricted CRM data classes."""
from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml
from jsonschema import Draft202012Validator, FormatChecker

from csp.crm_client import RESTRICTED_FIELDS
from csp.crm_client.fake import FakeCrmClient

ROOT = Path(__file__).resolve().parents[1]
OPENAPI = yaml.safe_load((ROOT / "contracts" / "crm-api" / "openapi.yaml").read_text(encoding="utf-8"))
EVENT_SCHEMA = json.loads((ROOT / "contracts" / "events" / "crm-change-event.schema.json").read_text(encoding="utf-8"))
SCHEMAS = OPENAPI["components"]["schemas"]
crm = FakeCrmClient()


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


@pytest.mark.parametrize("acting", ["usr_vpcx", "usr_csm1", "usr_sup1", "usr_ae1"])
def test_account_pages_match_the_contract(acting):
    cursor = None
    while True:
        page = crm.list_accounts(acting, limit=20, cursor=cursor)
        assert_valid("AccountPage", page)
        cursor = page["next_cursor"]
        if not cursor:
            break


def test_child_records_match_the_contract():
    for acc in crm.list_accounts("usr_vpcx", limit=200)["items"]:
        assert_valid("Account", crm.get_account("usr_vpcx", acc["id"]))
        for c in crm.list_contacts("usr_vpcx", acc["id"]):
            assert_valid("Contact", c)
        for r in crm.list_renewals("usr_vpcx", acc["id"]):
            assert_valid("Renewal", r)
        for s in crm.list_subscriptions("usr_vpcx", acc["id"]):
            assert_valid("Subscription", s)
    for u in crm.list_users("usr_vpcx"):
        assert_valid("User", u)


def test_health_write_back_example_matches_the_contract():
    assert_valid("HealthWriteBack", {"score": 64, "status": "Yellow", "trend": "down",
                                     "computed_at": "2026-12-08T09:00:00Z", "methodology_version": "csp-1.0",
                                     "csp_url": "https://fake-csp.example/accounts/acc_00001",
                                     "idempotency_key": "hwb_acc_00001_20261208"})
    assert list(validator("HealthWriteBack").iter_errors({"score": 140, "status": "Blue"}))


def test_change_event_examples():
    v = Draft202012Validator(EVENT_SCHEMA, format_checker=FormatChecker())
    ok = {"id": "evt_0001", "type": "renewal.updated", "occurred_at": "2026-12-08T09:00:00Z", "source": "fake-crm",
          "record": {"object": "renewal", "id": "ren_00001", "account_id": "acc_00001",
                     "version": "2026-12-08T09:00:00Z"}, "changed_fields": ["forecast_confidence"]}
    assert not list(v.iter_errors(ok))
    leaky = {**ok, "record": {**ok["record"], "phi_notes": "synthetic"}}
    assert list(v.iter_errors(leaky)), "events must not carry record data"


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


def test_every_operation_requires_an_acting_user():
    for path, ops in OPENAPI["paths"].items():
        for method, op in ops.items():
            refs = [p.get("$ref") for p in op.get("parameters", [])]
            assert "#/components/parameters/ActingUser" in refs, f"{method.upper()} {path}"
    assert OPENAPI["security"] == [{"serviceToken": []}]
