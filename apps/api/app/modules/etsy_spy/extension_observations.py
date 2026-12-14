"""Bounded device observations. Never mutate a job result, lease, approval or receipt."""
from __future__ import annotations

from datetime import datetime, timezone, timedelta
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sqlalchemy import select
from sqlalchemy.orm.attributes import flag_modified

from app.modules.processing.model import ProcessingJobModel as Job

FIELD = "_image_extension_progress_v1"
FAULT = "image_extension:"
HEALTH = ("busy", "idle", "checking", "paused", "maintenance", "offline", "stalled")
JOB_TYPE = "etsy_design_extract"


class Observation(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    job_id: str = Field(pattern=r"^[a-f0-9]{8}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{4}-[a-f0-9]{12}$")
    listing_key: str = Field(pattern=r"^[0-9]{5,20}$")
    source_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    state: Literal["queued", "preparing", "waiting_result", "waiting_sync", "stopped",
                   "watermark_hold", "timeout_review", "send_unconfirmed", "qa_hold", "recovered_review"]
    expected: int = Field(ge=0, le=8)
    captured: int = Field(ge=0, le=8)
    event_ms: int = Field(ge=1, le=4102444800000)


class Inventory(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    protocol: Literal["cam-extension-inventory-v1"]
    version: str = Field(pattern=r"^[0-9]{1,5}\.[0-9]{1,5}\.[0-9]{1,5}$")
    health: Literal["busy", "idle", "checking", "paused", "maintenance", "offline", "stalled"]
    observed_ms: int = Field(ge=1, le=4102444800000)
    pending: int = Field(ge=0, le=100000)
    rows: list[Observation] = Field(max_length=40)


def decode(body, now):
    try:
        report = Inventory.model_validate(body)
    except ValidationError:
        raise ValueError("invalid inventory") from None
    age = int(now.timestamp() * 1000) - report.observed_ms
    if (not -180000 <= age <= 300000 or
            len({r.job_id for r in report.rows}) != len(report.rows) or
            any(r.captured > r.expected or r.event_ms > report.observed_ms + 5000 for r in report.rows)):
        raise ValueError("invalid inventory scope")
    return report


def bind(job, device, item, observed_ms, now):
    if (job.tenant_id != device.tenant_id or job.claimed_by != "etsy-image:" + device.id or
            job.job_type != JOB_TYPE or job.entity_type != "etsy_listing" or job.id != item.job_id or
            job.entity_id != item.listing_key or job.status != "completed" or job.cancellation_requested):
        return "ignored"
    payload = job.payload_json or {}
    result = payload.get("result") or {}
    if (result.get("status") != "needs_ai" or result.get("engine") != "ai_review" or
            result.get("reason") != "imagegen_extension_queued" or
            result.get("source_sha256") != item.source_sha256 or
            payload.get("execution_provider") == "gemini_web"):
        return "ignored"
    old = payload.get(FIELD) or {}
    data = item.model_dump()
    if old.get("observed_ms", 0) >= observed_ms or old.get("event_ms", 0) > item.event_ms:
        return "unchanged"
    if all(old.get(k) == v for k, v in data.items()):
        if item.state not in {"preparing", "waiting_result", "queued", "waiting_sync"} or observed_ms-old["observed_ms"]<180000:
            return "unchanged"
    job.payload_json = {**payload, FIELD: {**data, "observed_ms": observed_ms, "received_at": now.isoformat()}}
    # Worker timestamps, watchdogs and delivery cursors must not move just for telemetry.
    if hasattr(job, "_sa_instance_state") and job.updated_at is not None:
        flag_modified(job, "updated_at")
    return "stored"


def sync(db, device, report, now):
    ids = [r.job_id for r in report.rows]
    jobs = {} if not ids else {j.id: j for j in db.scalars(select(Job).where(
        Job.tenant_id == device.tenant_id, Job.job_type == JOB_TYPE, Job.entity_type == "etsy_listing",
        Job.claimed_by == "etsy-image:" + device.id, Job.status == "completed",
        Job.id.in_(ids)).order_by(Job.id).with_for_update()).all()}
    totals = {"stored": 0, "unchanged": 0, "ignored": 0}
    for item in report.rows:
        outcome = bind(jobs[item.job_id], device, item, report.observed_ms, now) if item.job_id in jobs else "ignored"
        totals[outcome] += 1
    # A separate paired device inventory heartbeat. It is not an execution heartbeat.
    db.refresh(device, with_for_update=True)
    if not device.active:
        raise ValueError("inactive device")
    stamp = datetime.fromtimestamp(report.observed_ms / 1000, timezone.utc)
    if not device.last_inventory_at or device.last_inventory_at < stamp:
        device.last_inventory_at = stamp
        device.last_inventory_count = report.pending
        device.last_synced_at = now
        device.extension_version = report.version
        if not device.last_error or device.last_error.startswith(FAULT):
            device.last_error = FAULT + report.health if report.health in {"offline","stalled","paused","checking","maintenance"} else None
    return {"ok": True, **totals}


def device_view(agent, now):
    if not agent.active:
        return {"state": "disabled"}
    if not getattr(agent, "last_inventory_at", None) or not getattr(agent, "last_synced_at", None):
        return {"state": "unobserved"}
    stale = now - agent.last_synced_at > timedelta(seconds=240)
    code = (agent.last_error or "").removeprefix(FAULT)
    return {"state": "monitor_offline" if stale else (code if code in HEALTH else "unknown") if code else "online",
            "last_sync": agent.last_synced_at, "pending": agent.last_inventory_count,
            "version": agent.extension_version}


def processing_monitors(db, tenant, jobs):
    """One scoped read for live image workers. Never overwrite an active job."""
    from .model import EtsySpyAgent
    ids = {j.claimed_by.removeprefix("etsy-image:") for j in jobs
           if j.tenant_id == tenant and j.status == "processing" and not j.cancellation_requested
           and (j.claimed_by or "").startswith("etsy-image:")}
    if not ids:
        return {}
    return {"etsy-image:" + agent.id: agent for agent in db.scalars(select(EtsySpyAgent).where(
        EtsySpyAgent.tenant_id == tenant, EtsySpyAgent.id.in_(ids), EtsySpyAgent.active.is_(True)))}


def projection(job, now, monitors=None):
    if not job or job.cancellation_requested or job.status not in {"completed", "processing"}:
        return {}
    data = job.payload_json or {}
    result = data.get("result") or {}
    if job.status == "processing":
        expires = job.lease_expires_at
        if expires is not None and expires.tzinfo is None:
            # SQLite returns the claim's UTC deadline without its offset.
            expires = expires.replace(tzinfo=timezone.utc)
        if expires is not None and expires <= now:
            return {"extension_progress": {"state": "lease_expired"}}
        view = {"state": "processing"}
        agent = (monitors or {}).get(getattr(job, "claimed_by", None))
        if (agent and agent.active and agent.tenant_id == job.tenant_id and
                job.claimed_by == "etsy-image:" + agent.id and job.claimed_at and
                agent.last_synced_at and agent.last_synced_at >= job.claimed_at):
            monitor = device_view(agent, now)
            view["worker_state"] = monitor["state"]
            view["as_of"] = monitor.get("last_sync")
            if (data.get("execution_provider") == "gemini_web" and monitor.get("pending") == 1
                    and monitor["state"] in {"stalled", "paused", "offline"}):
                view["state"] = monitor["state"]
        return {"extension_progress": view}
    row = data.get(FIELD) or {}
    assets = [x for x in data.get("design_assets") or [] if isinstance(x, dict) and
              x.get("source_sha256") == result.get("source_sha256") and x.get("output_sha256")]
    valid = bool(row and row.get("job_id") == job.id and row.get("listing_key") == job.entity_id and
                 row.get("source_sha256") == result.get("source_sha256"))
    target = row.get("expected", 0) if valid else 0
    accepted = len({(x.get("position"), x.get("variant")) for x in assets})
    if ((data.get("source_review") or {}).get("reason") == "watermark_protected_source" and
            (data.get("source_review") or {}).get("source_sha256") == result.get("source_sha256")):
        state = "watermark_hold"
    elif result.get("reason") in {"gemini_target_result_timeout", "gemini_inventory_result_timeout"}:
        state = "partial_timeout" if accepted else "timeout_review"
    elif result.get("reason") == "gemini_send_receipt_unverified":
        state = "send_unconfirmed"
    elif accepted and (not target or accepted >= target):
        state = "received"
    elif (valid and 0 < accepted < target and row.get("state") in {"timeout_review", "recovered_review"}
          and row.get("captured", 0) < target):
        state = "partial_timeout"
    elif valid:
        state = row["state"]
        if state in {"queued", "waiting_result", "preparing", "waiting_sync"} and (
                now.timestamp()*1000 - row["observed_ms"] > 600000):
            state = "observation_stale"
    elif result.get("reason") == "imagegen_extension_queued":
        state = "awaiting_observation"
    else:
        return {}
    view = {"state": state, "accepted": accepted, "expected": target or None,
            "captured": row.get("captured") if valid else None,
            "as_of": row.get("received_at") if valid else None}
    return {"extension_progress": view}
