"""Tenants' own AI engines (V2 Phase 8; CSP-D-151, CSP-D-167).

An engine is a `Provider` (`services/ai.py`) built from one of the tenant's connected AI integrations: Amazon Bedrock,
the Anthropic API, Azure OpenAI or an OpenAI-compatible endpoint. It is reached only through `services/prompts.run`,
like the built-in engine, so every request has already passed the same checks (CSP-D-140 to CSP-D-142): AI processing
on, the account's region enabled and served by the engine, the engine's processing approved, the approved sources of
the capability's published prompt, and at most the data classes an external provider may read
(`ai.EXTERNAL_CLASSES`: no CS notes, no survey comments, no contact identity, commercial values only as bands).

An engine is external and not combined: it gets one request per capability, whose text is the capability's composed
prompt (platform rules first, the tenant's instructions in their own block, the source data as escaped JSON). It must
answer with the JSON the prompt's output schema describes; `prompts.run` checks it against the schema and the
citations before anything is kept. A failure is the capability's alone (`failed`, `timeout` or `invalid_output`).
Neither the prompt nor the answer is stored or logged.
"""
from __future__ import annotations

import json

import httpx

from . import ai, integrations

TIMEOUT = 60
MAX_TOKENS = 4096
CHECK_PROMPT = ('Reply with exactly this JSON and nothing else: {"ok": true}. This is a connection test from a '
                "customer success platform; it holds no customer data.")


class EngineError(Exception):
    """The engine could not answer (unreachable, credentials refused, server error). A short reason only."""


def parse_json(text: str) -> dict:
    """The JSON object in an engine's answer (a fenced block is accepted)."""
    t = (text or "").strip()
    if t.startswith("```"):
        t = t.split("\n", 1)[1] if "\n" in t else ""
        t = t.rsplit("```", 1)[0]
    start, end = t.find("{"), t.rfind("}")
    if start < 0 or end < start:
        raise ai.InvalidOutput("The output is not a JSON object.")
    try:
        out = json.loads(t[start:end + 1])
    except ValueError:
        raise ai.InvalidOutput("The output is not valid JSON.") from None
    if not isinstance(out, dict):
        raise ai.InvalidOutput("The output is not a JSON object.")
    return out


class Engine:
    external = True
    combined = False  # one request per capability
    classes = ai.EXTERNAL_CLASSES

    def __init__(self, doc: dict, complete):
        s = doc.get("settings") or {}
        self.integration_id = doc["_id"]
        self.name = f"engine:{doc['_id']}"
        self.version = s.get("model") or s.get("deployment") or ""
        region = s.get("processing_region") or s.get("aws_region")
        self.regions = (region,) if region in ai.REGIONS else ()
        self.approved = bool(doc.get("approved"))
        self.label = f"{integrations.TYPES[doc['type']].label}: {doc['name']}"
        self._complete = complete

    def analyze(self, req: ai.AIRequest) -> dict:
        out: dict = {}
        for cap in req.capabilities:
            part = parse_json(self._complete(req.prompts[cap]))
            for key, value in part.items():
                if isinstance(value, list):
                    out.setdefault(key, []).extend(value)
                else:
                    out.setdefault(key, value)
        return out

    def check(self) -> None:
        if parse_json(self._complete(CHECK_PROMPT)).get("ok") is not True:
            raise ai.InvalidOutput("The test answer was not the expected JSON.")


def _post(http: httpx.Client, what: str, url: str, **kw) -> dict:
    try:
        r = http.post(url, **kw)
    except httpx.TimeoutException:
        raise TimeoutError(f"{what} timed out") from None
    except httpx.HTTPError as exc:
        raise EngineError(f"{what} could not be reached ({type(exc).__name__})") from None
    if r.status_code in (401, 403):
        raise EngineError(f"{what} refused the credentials ({r.status_code})")
    if r.status_code >= 300:
        raise EngineError(f"{what} answered {r.status_code}")
    try:
        return r.json()
    except ValueError:
        raise EngineError(f"{what} answered with something other than JSON") from None


def _chat_text(body: dict) -> str:
    try:
        return body["choices"][0]["message"]["content"] or ""
    except (KeyError, IndexError, TypeError):
        raise ai.InvalidOutput("The engine's answer had no message.") from None


def build(db, doc: dict) -> Engine:
    """The engine for a connected AI integration of the tenant whose database is `db`."""
    from ..tenancy import secrets
    s = doc.get("settings") or {}
    try:
        key = integrations.credentials(db, doc)
    except secrets.SecretError:
        raise EngineError("The engine's credentials are not in the secret store") from None
    http = integrations._STATE["http"] or httpx.Client(timeout=TIMEOUT)
    t = doc["type"]
    if t == "anthropic":
        def complete(prompt: str) -> str:
            body = _post(http, "The Anthropic API", "https://api.anthropic.com/v1/messages",
                         headers={"x-api-key": key["api_key"], "anthropic-version": "2023-06-01"},
                         json={"model": s["model"], "max_tokens": MAX_TOKENS,
                               "messages": [{"role": "user", "content": prompt}]})
            return "".join(c.get("text", "") for c in body.get("content") or [] if c.get("type") == "text")
    elif t == "azure_openai":
        def complete(prompt: str) -> str:
            _host_check(s["endpoint"])
            url = f"{s['endpoint']}/openai/deployments/{s['deployment']}/chat/completions"
            return _chat_text(_post(http, "Azure OpenAI", url, params={"api-version": s["api_version"]},
                                    headers={"api-key": key["api_key"]},
                                    json={"messages": [{"role": "user", "content": prompt}]}))
    elif t == "openai_compatible":
        def complete(prompt: str) -> str:
            _host_check(s["base_url"])
            return _chat_text(_post(http, "The engine", f"{s['base_url']}/chat/completions",
                                    headers={"Authorization": f"Bearer {key['api_key']}"},
                                    json={"model": s["model"], "messages": [{"role": "user", "content": prompt}]}))
    elif t == "bedrock":
        client = (integrations._STATE["boto"]("bedrock-runtime", s["aws_region"]) if integrations._STATE["boto"]
                  else _bedrock_client(s["aws_region"], s["access_key_id"], key["secret_access_key"]))

        def complete(prompt: str) -> str:
            from botocore.exceptions import BotoCoreError, ClientError, ReadTimeoutError
            try:
                body = client.converse(modelId=s["model"], messages=[{"role": "user", "content": [{"text": prompt}]}],
                                       inferenceConfig={"maxTokens": MAX_TOKENS})
            except ReadTimeoutError:
                raise TimeoutError("Amazon Bedrock timed out") from None
            except ClientError as exc:
                raise EngineError(f"Amazon Bedrock answered {exc.response.get('Error', {}).get('Code', 'Error')}") \
                    from None
            except BotoCoreError as exc:
                raise EngineError(f"Amazon Bedrock could not be reached ({type(exc).__name__})") from None
            parts = ((body.get("output") or {}).get("message") or {}).get("content") or []
            return "".join(p.get("text", "") for p in parts)
    else:
        raise EngineError("Unknown engine type")
    return Engine(doc, complete)


def _host_check(url: str) -> None:
    from urllib.parse import urlsplit
    try:
        integrations.check_resolves_public(urlsplit(url).hostname or "")
    except ConnectionError as exc:
        raise EngineError(str(exc)) from None


def _bedrock_client(region: str, access_key_id: str, secret_access_key: str):
    import boto3
    from botocore.config import Config
    return boto3.client("bedrock-runtime", region_name=region, aws_access_key_id=access_key_id,
                        aws_secret_access_key=secret_access_key,
                        config=Config(connect_timeout=10, read_timeout=TIMEOUT, retries={"max_attempts": 1}))


def engines_for(db) -> dict[tuple[str, str], Engine | Exception]:
    """The tenant's switched-on, approved engines, by (provider, model) as a prompt names them. An engine that
    cannot be built (its credentials are missing) maps to the error, so its capabilities fail visibly."""
    out: dict = {}
    for doc in integrations.active_engines(db):
        s = doc.get("settings") or {}
        k = (f"engine:{doc['_id']}", s.get("model") or s.get("deployment") or "")
        try:
            out[k] = build(db, doc)
        except EngineError as exc:
            out[k] = exc
    return out


def options(db) -> dict[tuple[str, str], str]:
    """The tenant's engines a prompt may choose, with their labels."""
    out = {}
    for doc in integrations.active_engines(db):
        s = doc.get("settings") or {}
        model = s.get("model") or s.get("deployment") or ""
        region = s.get("processing_region") or s.get("aws_region")
        out[(f"engine:{doc['_id']}", model)] = (f"Your engine: {doc['name']} ({integrations.TYPES[doc['type']].label}, "
                                                f"{model}, processes in {region})")
    return out
