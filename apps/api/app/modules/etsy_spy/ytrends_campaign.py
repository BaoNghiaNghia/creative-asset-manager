"""Durable V8 exact-keyword campaign journal (serialized by guarded_apply)."""
from datetime import date, datetime, timedelta, timezone
import hashlib
import json
import os
from pathlib import Path
import tempfile

from .ytrends_bulk import source_backed

REVISION = "full-picked-continuous-campaign-20261208-v8"


def campaign_start(day):
    return datetime.combine(date.fromisoformat(day), datetime.min.time(), tzinfo=timezone.utc)


def atomic_json(path, value):
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as tmp:
        json.dump(value, tmp, separators=(",", ":"), sort_keys=True)
        tmp.flush()
        os.fsync(tmp.fileno())
        name = tmp.name
    os.replace(name, path)


class CampaignJournal:
    def __init__(self, directory, tenant, campaign):
        self.campaign = campaign
        self.start = campaign_start(campaign)
        if self.start > datetime.now(timezone.utc):
            raise ValueError("future campaign")
        scope = hashlib.sha256(tenant.encode()).hexdigest()[:16]
        self.path = Path(directory) / ("campaign-" + campaign + "-" + scope + ".json")
        self.entries = {}
        self.failures = {}
        if self.path.exists():
            if self.path.stat().st_size > 16_000_000:
                raise ValueError("oversized campaign")
            data = json.loads(self.path.read_text())
            if data["campaign"] != campaign or data["revision"] != REVISION:
                raise ValueError("campaign identity mismatch")
            for q, e in data["entries"].items():
                stamp = datetime.fromisoformat(e["checked_at"])
                if self.start <= stamp <= datetime.now(timezone.utc) and source_backed(q, e["evidence"]):
                    self.entries[q] = e
            self.failures = data["failures"]

    def save(self):
        atomic_json(self.path, {"campaign": self.campaign, "revision": REVISION,
                               "entries": self.entries, "failures": self.failures})

    def success(self, query, entry):
        self.entries[query] = entry
        self.failures.pop(query, None)
        self.save()

    def failure(self, query, reason):
        attempts = min(30, self.failures.get(query, {}).get("attempts", 0) + 1)
        delay = min(3600, 300 * 2 ** min(attempts - 1, 4))
        self.failures[query] = {"attempts": attempts, "reason": reason,
                                "next_at": (datetime.now(timezone.utc) + timedelta(seconds=delay)).isoformat()}
        self.save()

    def deferred(self, query):
        row = self.failures.get(query)
        return bool(row and datetime.fromisoformat(row["next_at"]) > datetime.now(timezone.utc))
