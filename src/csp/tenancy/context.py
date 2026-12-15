"""Request- and job-scoped tenant context (V2 architecture §6, §7)."""
from __future__ import annotations

from dataclasses import dataclass

from pymongo.database import Database

from ..crm_client import CrmClient


@dataclass(frozen=True)
class TenantContext:
    tenant_id: str
    tenant_name: str
    region: str
    db: Database
    crm: CrmClient
    platform_user_id: str | None = None  # None for background work and signed integration calls
    membership_id: str | None = None
    tenant_role: str | None = None
    is_admin: bool = False
