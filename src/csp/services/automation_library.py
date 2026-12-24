"""Starter automation templates (addendum §3 item 1, CSP-D-177).

Each template is written as the form the automation editor posts, so creating a draft from it goes through the same
validation as an automation built by hand (`automations._definition`). A template never activates anything: the new
automation is a draft its creator reviews, tests and activates.
"""
from __future__ import annotations

from pymongo.database import Database

TEMPLATES: list[dict] = [
    {"key": "health_drop_review", "name": "Review a drop to At Risk or Critical",
     "description": "When an account's health status changes to At Risk or Critical, ask its CSM to review it and "
                    "tell the team manager. Otherwise, note the change for the CSM.",
     "form": {"trigger": "health.status_changed", "c_match": "any",
              "c_field_1": "event.status", "c_op_1": "eq", "c_value_1": "At Risk",
              "c_field_2": "event.status", "c_op_2": "eq", "c_value_2": "Critical",
              "a_type_1": "create_task", "a_1_create_task_title": "Review the health drop",
              "a_1_create_task_description": "Check the health explanation and agree next steps with the customer.",
              "a_1_create_task_owner": "account_csm", "a_1_create_task_due_in_days": "2",
              "a_1_create_task_priority": "high",
              "a_type_2": "send_notification", "a_2_send_notification_recipients": ["team_manager"],
              "a_2_send_notification_message": "An account in your team dropped to At Risk or Critical.",
              "e_type_1": "send_notification", "e_1_send_notification_recipients": ["account_csm"],
              "e_1_send_notification_message": "Health status changed on one of your accounts."}},
    {"key": "renewal_prep", "name": "Prepare for an approaching renewal",
     "description": "When a renewal is approaching, ask the CSM to prepare the renewal plan.",
     "form": {"trigger": "renewal.approaching",
              "a_type_1": "create_task", "a_1_create_task_title": "Prepare the renewal plan",
              "a_1_create_task_owner": "account_csm", "a_1_create_task_due_in_days": "7",
              "a_1_create_task_priority": "normal"}},
    {"key": "detractor_follow_up", "name": "Follow up a negative survey response",
     "description": "When a customer gives a negative survey response, escalate to the team manager and ask the CSM "
                    "to follow up.",
     "form": {"trigger": "survey.negative",
              "a_type_1": "escalate_account", "a_1_escalate_account_recipients": ["team_manager"],
              "a_1_escalate_account_reason": "Negative survey response",
              "a_type_2": "create_task", "a_2_create_task_title": "Call the customer about their survey response",
              "a_2_create_task_owner": "account_csm", "a_2_create_task_due_in_days": "2",
              "a_2_create_task_priority": "high"}},
    {"key": "usage_decline", "name": "Act on a usage decline",
     "description": "When product usage declines by more than 20%, create a high-priority task; a smaller decline "
                    "only notifies the CSM.",
     "form": {"trigger": "usage.declined",
              "c_field_1": "usage.trend_pct", "c_op_1": "lt", "c_value_1": "-20",
              "a_type_1": "create_task", "a_1_create_task_title": "Investigate the usage decline",
              "a_1_create_task_owner": "account_csm", "a_1_create_task_due_in_days": "3",
              "a_1_create_task_priority": "high",
              "e_type_1": "send_notification", "e_1_send_notification_recipients": ["account_csm"],
              "e_1_send_notification_message": "Usage is declining on one of your accounts."}},
    {"key": "weekly_at_risk_review", "name": "Weekly review of at-risk accounts",
     "description": "Every Monday at 09:00 UTC, ask the CSM of each At Risk or Critical account for a review.",
     "form": {"trigger": "schedule", "s_frequency": "weekly", "s_weekday": "0", "s_hour": "9", "c_match": "any",
              "c_field_1": "health.status", "c_op_1": "eq", "c_value_1": "At Risk",
              "c_field_2": "health.status", "c_op_2": "eq", "c_value_2": "Critical",
              "a_type_1": "create_task", "a_1_create_task_title": "Weekly at-risk review",
              "a_1_create_task_owner": "account_csm", "a_1_create_task_due_in_days": "2",
              "a_1_create_task_priority": "normal"}},
    {"key": "new_customer_welcome", "name": "Welcome a new customer",
     "description": "When a customer account is synchronized or created, ask the CSM to book a welcome call.",
     "form": {"trigger": "account.created",
              "c_field_1": "account.account_type", "c_op_1": "eq", "c_value_1": "Customer",
              "a_type_1": "create_task", "a_1_create_task_title": "Book the welcome call",
              "a_1_create_task_owner": "account_csm", "a_1_create_task_due_in_days": "5",
              "a_1_create_task_priority": "normal"}},
]
BY_KEY = {t["key"]: t for t in TEMPLATES}


def get(key: str) -> dict | None:
    return BY_KEY.get(key)


def definition(db: Database, tpl: dict) -> dict:
    """The template's definition, validated exactly as the editor's form is. The name is set by the caller."""
    from .automations import _definition
    form = {"name": f"__template__{tpl['key']}", "description": tpl["description"], **tpl["form"]}
    d = _definition(db, form, None)
    d.pop("name")
    return d
