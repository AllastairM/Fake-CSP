"""What the Integration health page shows. Counts, states and ids only: no CRM record content."""
from __future__ import annotations

from datetime import timedelta

from pymongo.database import Database

from ..crm_client import CrmClient
from ..db import utcnow
from . import cache, inbox, outbox, worker


def overview(db: Database, crm: CrmClient) -> dict:
    now = utcnow()
    return {
        "crm": crm.status(),
        "jobs": [{**(db.jobs.find_one({"_id": name}) or {"_id": name}), "label": label}
                 for name, (_, _, label) in worker.JOBS.items()],
        "inbox": inbox.counts(db),
        "dead_letters": list(db.event_inbox.find({"status": "dead_letter"},
                                                 {"type": 1, "record.object": 1, "record.id": 1, "attempts": 1,
                                                  "last_error": 1, "received_at": 1})
                             .sort("received_at", -1).limit(20)),
        "rejections_24h": db.event_rejections.count_documents({"received_at": {"$gte": now - timedelta(days=1)}}),
        "outbox": outbox.counts(db),
        "outbox_failed": list(db.crm_outbox.find({"status": "failed"},
                                                 {"kind": 1, "account_id": 1, "record_id": 1, "attempts": 1, "last_error": 1,
                                                  "created_at": 1}).sort("created_at", -1).limit(20)),
        "checkpoints": list(db.sync_checkpoints.find({}, {"watermark": 1, "cursor": 1, "last_success_at": 1,
                                                          "last_error": 1, "lease_owner": 1}).sort("_id", 1)),
        "runs": list(db.sync_runs.find({}).sort("started_at", -1).limit(15)),
        "alerts": list(db.integration_alerts.find({"resolved": False}).sort("at", -1).limit(10)),
        "cache": cache.counts(db),
    }
