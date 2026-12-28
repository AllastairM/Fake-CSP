"""Who is calling the JSON API: a person's session or a tenant's API key (V2 Phase 11, CSP-D-178, CSP-D-192).

* **API key** (`Authorization: Bearer cspk_...`): `api_keys.authenticate` finds the key's record in the control
  plane, checks it is active, that its tenant is active, and that the key matches the digest in the secret store,
  resolved for that tenant only. The tenant context is built from the key's record (`Platform.context_for_background`),
  never from the request. No cookie is involved, so no CSRF token is needed. A key whose tenant this cell does not
  serve is refused like any other bad key.
* **Session:** the signed-in person, as before; a write needs the session's CSRF token in `X-CSRF-Token`.

Every API call made in a tenant is audited when its response is ready (`audit_api_call`, run by the app's
middleware): an `api_call` entry in the tenant's audit log with method, route and status, against the key (object
`api_key`) or the signed-in person (object `api`). A refused key goes to the platform audit (`api_key_refused`, with
the key id when the key names one, and the reason), never with the key itself.
"""
from __future__ import annotations

import json
import secrets
from contextvars import ContextVar

from fastapi import Request

from ..audit import SOURCE, audit
from ..services import Invalid, api_keys
from ..services.data_management import Actor
from ..tenancy.provider import TenantUnavailable
from .deps import CSRFError, current_user, tcrm, tdb

# Set by the middleware for every /api/ request; filled in by `actor` and read back once the response is ready.
CALL: ContextVar[dict | None] = ContextVar("api_call", default=None)


class KeyInvalid(Exception):
    """401: the API key is missing, malformed, unknown, revoked or not valid here."""


def bearer(request: Request) -> str | None:
    auth = request.headers.get("authorization") or ""
    return auth[7:].strip() if auth[:7].lower() == "bearer " else None


def actor(request: Request) -> Actor:
    """The caller of an API request, with the tenant context it acts in."""
    token = bearer(request)
    holder = CALL.get()
    SOURCE.set("api")
    if token is None:
        from .customer_routes import _grant
        user = current_user(request)
        return Actor(tdb(request), user, _grant(request, user), tcrm(request))
    platform = request.app.state.platform
    try:
        auth = api_keys.authenticate(platform.control, token)
        ctx = platform.context_for_background(auth.tenant_id)
    except api_keys.KeyRefused as exc:
        if holder is not None:
            holder["refused"] = exc
        raise KeyInvalid() from None
    except TenantUnavailable:
        if holder is not None:
            holder["refused"] = api_keys.KeyRefused("not_served_here", None, None)
        raise KeyInvalid() from None
    user = api_keys.identity(auth.key)
    request.state.tenant = ctx
    request.state.user = user
    if holder is not None:
        holder.update(key=auth.key, ctx=ctx, user=user)
    return Actor(ctx.db, user, api_keys.grant(auth.key), ctx.crm)


def require_csrf(request: Request) -> None:
    """A session write must carry its CSRF token; a key's write needs none (no cookie is involved)."""
    if bearer(request) is None:
        expected = request.session.get("csrf")
        if not expected or not secrets.compare_digest(request.headers.get("x-csrf-token", ""), expected):
            raise CSRFError()


async def body(request: Request) -> dict:
    """The JSON body of a write, after `require_csrf`."""
    require_csrf(request)
    raw = await request.body()
    if not raw:
        return {}
    if len(raw) > 1_100_000:
        raise Invalid("The request body is too large.")
    try:
        data = json.loads(raw)
    except ValueError:
        raise Invalid("The request body is not valid JSON.") from None
    if not isinstance(data, dict):
        raise Invalid("The request body must be a JSON object.")
    return data


def audit_api_call(request: Request, holder: dict, status: int) -> None:
    """Once the response is ready: the call in the tenant's audit log, or the refusal in the platform audit."""
    route = request.scope.get("route")
    path = getattr(route, "path", None) or request.url.path[:200]
    detail = {"method": request.method, "route": path, "status": status}
    ctx, user = getattr(request.state, "tenant", None), getattr(request.state, "user", None)
    if holder.get("ctx") is not None:
        ctx, user, obj, rid = holder["ctx"], holder["user"], "api_key", holder["key"]["_id"]
    elif ctx is not None and user is not None:  # a signed-in person in a tenant
        obj, rid = "api", None
    else:
        ctx = None
    if ctx is not None:
        token = SOURCE.set("api")
        try:
            audit(ctx.db, user, "api_call", obj, rid, detail=detail)
        finally:
            SOURCE.reset(token)
    elif holder.get("refused") is not None:
        exc = holder["refused"]
        request.app.state.platform.control.audit(None, "api_key_refused", exc.tenant_id, {
            "key_id": exc.key_id, "reason": exc.reason, "method": request.method, "route": path})
