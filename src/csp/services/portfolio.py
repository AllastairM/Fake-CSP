"""Reading a user's CRM portfolio for the dashboard and Customer 360.

Every call goes to the CRM as the signed-in user (`Acting` with ctx="user"),
so the CRM's own scope and redaction apply. Nothing read here is stored.
"""
from __future__ import annotations

from collections import Counter

from pymongo.database import Database

from ..crm_client import Acting, CrmClient, CrmError
from ..security import CurrentUser

COLOURS = ("Green", "Yellow", "Red")


def acting_for(user: CurrentUser) -> Acting | None:
    """The CRM identity to act as, or None when the user is not linked to a CRM user."""
    if not user.crm_user_id:
        return None
    return Acting(user.crm_user_id, user.email, "user", user.id)


def health_label(h: dict | None) -> str:
    """PRD status once the CSP owns health; the CRM colour before then."""
    if not h:
        return "Not scored"
    return h.get("status") or h.get("crm_status") or "Not scored"


def dashboard(crm: CrmClient, user: CurrentUser) -> dict:
    """Portfolio summary, or {'error': message} when the CRM refuses or is down."""
    try:
        page = crm.list_accounts(acting_for(user), limit=200)
    except CrmError as exc:
        return {"error": exc.message}
    items = page["items"]
    statuses = Counter(health_label(a.get("health")) for a in items)
    at_risk = [a for a in items if health_label(a.get("health")) in {"Red", "At Risk", "Critical"}]
    return {"total": page.get("total", len(items)), "statuses": statuses, "at_risk": at_risk[:8]}


def people_names(db: Database) -> dict[str, str]:
    """CRM user id -> name, from the CSP's cached CRM user directory (refreshed at sign-in)."""
    return {u["_id"]: u["name"] for u in db.crm_users.find({}, {"name": 1})}


def account_view(crm: CrmClient, db: Database, user: CurrentUser, account_id: str, tab: str) -> dict:
    acting = acting_for(user)
    account = crm.get_account(acting, account_id)  # CrmNotFound (404) when hidden or missing
    ctx: dict = {"account": account, "people": people_names(db)}
    if tab == "overview":
        ctx["usage"] = crm.get_usage(acting, account_id)
        ctx["renewals"] = crm.list_renewals(acting, account_id)
        if account.get("parent_id"):
            try:
                ctx["parent"] = crm.get_account(acting, account["parent_id"])
            except CrmError:
                ctx["parent"] = None
    elif tab == "contacts":
        contacts = crm.list_contacts(acting, account_id)
        for c in contacts:  # the link to this account carries the role on it
            link = next((x for x in c["accounts"] if x["account_id"] == account_id), {})
            c["stakeholder_role"], c["is_primary"] = link.get("stakeholder_role"), link.get("is_primary")
        ctx["contacts"] = contacts
    elif tab == "products":
        ctx["subscriptions"] = crm.list_subscriptions(acting, account_id)
    elif tab == "revenue":
        ctx["renewals"] = crm.list_renewals(acting, account_id)
        ctx["subscriptions"] = crm.list_subscriptions(acting, account_id)
    return ctx
