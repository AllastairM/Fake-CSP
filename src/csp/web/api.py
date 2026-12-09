"""CSP JSON API (session-authenticated). Phase 1 exposes only the signed-in user."""
from __future__ import annotations

from fastapi import APIRouter, Request

from .deps import current_user

router = APIRouter(prefix="/api/v1")


@router.get("/me")
async def me(request: Request):
    u = current_user(request)
    return {"id": u.id, "name": u.name, "email": u.email, "role": u.role, "is_admin": u.is_admin,
            "crm_user_id": u.crm_user_id}
