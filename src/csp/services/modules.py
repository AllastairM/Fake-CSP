"""The CSP's modules (PRD section 3) and the guide phase that builds each one.

Drives the navigation shell and the empty module pages. A module shows in the
navigation only if the user's role may read its permission object.
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Module:
    key: str
    title: str
    path: str
    permission: str  # object in security.PERMISSIONS (or ADMIN_ONLY)
    phase: int  # guide phase that delivers it
    summary: str
    empty: bool = True  # False when the module already has a working page in this phase


MODULES: tuple[Module, ...] = (
    Module("dashboard", "Dashboard", "/", "crm_data", 2,
           "Your portfolio at a glance.", empty=False),
    Module("customers", "Customers", "/accounts", "crm_data", 4,
           "Customer list and Customer 360, from synchronized CRM data plus CSP-owned work.", empty=False),
    Module("assignments", "CSM Assignments", "/assignments", "csm_assignment", 4,
           "Primary and backup CSM and CS team per account; owned by the CSP after cutover.", empty=False),
    Module("products", "Products", "/products", "crm_data", 4,
           "Product catalog and subscriptions by customer, from the CRM.", empty=False),
    Module("health", "Health Scores", "/health", "health", 5,
           "Configurable, versioned health models; the CSP becomes the source of health and writes it back.",
           empty=False),
    Module("intelligence", "Customer Intelligence", "/intelligence", "intelligence", 6,
           "Verified facts beside source-linked AI interpretation: summaries, sentiment, topics, signals and "
           "recommended actions.", empty=False),
    Module("revenue", "Revenue", "/revenue", "revenue", 7,
           "ARR, GRR and NRR by period; renewal assessments; expansion signals and CSQLs.", empty=False),
    Module("playbooks", "Playbooks", "/playbooks", "playbook_execution", 8,
           "Triggered playbooks, tasks and success plans.", empty=False),
    Module("automation", "Automation", "/automation", "automation", 8,
           "Rules, schedules and the durable job queue.", empty=False),
    Module("surveys", "Surveys", "/surveys", "survey_response", 9,
           "NPS, CSAT and CES surveys, distribution and responses.", empty=False),
    Module("reports", "Reports", "/reports", "crm_data", 10,
           "Portfolio, health, revenue, engagement and survey reports with saved views and export.", empty=False),
    Module("dashboards", "Dashboards", "/dashboards", "dashboard", 10,
           "Personal and shared dashboards built from the metric catalog (V2 Phase 4).", empty=False),
    Module("data", "Data management", "/data", "survey_contact", 11,
           "Import, export, archive and the change history of tasks, activities, success plans and survey "
           "preferences (V2 Phase 11).", empty=False),
)
BY_KEY = {m.key: m for m in MODULES}

# Customer 360 tabs (PRD 5.5): key, label, guide phase for the CSP-owned content.
ACCOUNT_TABS: tuple[tuple[str, str, int], ...] = (
    ("overview", "Overview", 2),
    ("contacts", "Contacts", 4),
    ("products", "Products", 4),
    ("health", "Health", 5),
    ("revenue", "Revenue", 2),
    ("timeline", "Activities & Timeline", 4),
    ("intelligence", "Customer Intelligence", 6),
    ("playbooks", "Playbooks", 8),
    ("surveys", "Surveys", 9),
    ("success-plans", "Success Plans", 8),
)
