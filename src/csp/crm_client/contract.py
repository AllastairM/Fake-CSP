"""Checks CRM responses and CRM change events against the versioned contracts in `contracts/`.

The HTTP client validates every response body against the OpenAPI schema for that
operation before anything else in the CSP sees it, so a CRM change that breaks the
contract fails loudly at the edge instead of corrupting cached data.
"""
from __future__ import annotations

import json
from functools import cache
from pathlib import Path

import yaml
from jsonschema import Draft202012Validator, FormatChecker

CONTRACTS = Path(__file__).resolve().parents[3] / "contracts"
OPENAPI_PATH = CONTRACTS / "crm-api" / "openapi.yaml"
EVENT_SCHEMA_PATH = CONTRACTS / "events" / "crm-change-event.schema.json"


@cache
def openapi() -> dict:
    return yaml.safe_load(OPENAPI_PATH.read_text(encoding="utf-8"))


@cache
def _validator(schema_name: str, array: bool) -> Draft202012Validator:
    ref = {"$ref": f"#/components/schemas/{schema_name}"}
    schema = {"type": "array", "items": ref} if array else dict(ref)
    schema["components"] = openapi()["components"]
    return Draft202012Validator(schema)


def problems(schema_name: str, data, array: bool = False) -> list[str]:
    """Contract violations, as short messages (no field values)."""
    errors = sorted(_validator(schema_name, array).iter_errors(data), key=lambda e: list(e.absolute_path))
    return [f"{'/'.join(str(p) for p in e.absolute_path) or '(root)'}: {e.validator}" for e in errors[:10]]


@cache
def event_validator() -> Draft202012Validator:
    schema = json.loads(EVENT_SCHEMA_PATH.read_text(encoding="utf-8"))
    return Draft202012Validator(schema, format_checker=FormatChecker())


def event_problems(event) -> list[str]:
    errors = sorted(event_validator().iter_errors(event), key=lambda e: list(e.absolute_path))
    return [f"{'/'.join(str(p) for p in e.absolute_path) or '(root)'}: {e.validator}" for e in errors[:10]]


def contract_version() -> str:
    return str(openapi()["info"]["version"])
