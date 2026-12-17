"""Listing-level retries for closed, empty Design extractions.

The tenant claim lock serializes the decision. Workers receive an ordinary new
generation, never a replacement receipt or a second lease on the old job.
"""
from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timedelta, timezone
from hashlib import sha256
import os
import re
from time import monotonic

from sqlalchemy import select
from sqlalchemy.orm import aliased

from app.modules.processing.model import ProcessingJobModel as Job
from .extension_observations import FIELD
from .extraction import (EXTRACTION_ENGINE, EXTRACTION_JOB_TYPE, extraction_enabled,
                         extraction_access_condition, eligible_extraction_enabled, lock_extraction_queue)
from .model import EtsySpyPicked
from .service import verified_image_url
from .sms_listing_idea_lifecycle import render_allowed

KIND = "design_empty_retry_v1"
TRACK = "_design_recovery_v1"
AUTO = {
    "timeout_review": (120, 360),
    "gemini_inventory_result_timeout": (120, 360),
    "gemini_target_result_timeout": (120, 360),
    "gemini_pre_send_recovery_exhausted": (15, 60),
    "gemini_provider_overload_exhausted": (60, 240),
}
REVIEW = {"gemini_provider_refusal", "send_unconfirmed", "gemini_send_receipt_unverified", "qa_hold",
          "gemini_inventory_requires_review", "gemini_target_requires_review"}
_last_scan = {}
_cursor = {}


def enabled(tenant):
    return (os.getenv("CAM_ETSY_DESIGN_AUTO_RETRY", "1") == "1"
            and tenant == os.getenv("CAM_ETSY_DESIGN_RETRY_TENANT", "creative-assets-prod")
            and extraction_enabled())


def scope(tenant, model=Job):
    return (model.tenant_id == tenant, model.job_type == EXTRACTION_JOB_TYPE,
            model.entity_type == "etsy_listing")


def result(job):
    return (job.payload_json or {}).get("result") or {}


def utc(when):
    return when if when.tzinfo else when.replace(tzinfo=timezone.utc)


def outcome(job):
    data = job.payload_json or {}
    r = result(job)
    if (job.status != "completed" or job.cancellation_requested or job.lease_expires_at
            or not job.completed_at or job.provider_key != EXTRACTION_ENGINE
            or data.get("listing_key") != job.entity_id or not r.get("receipt_id")
            or r.get("engine") != "ai_review" or r.get("status") != "needs_ai"
            or not re.fullmatch("[a-f0-9]{64}", str(r.get("source_sha256") or ""))):
        return None
    if data.get("execution_provider") == "gemini_web":
        return r.get("reason") if r.get("execution_provider") == "gemini_web" else None
    obs = data.get(FIELD) or {}
    if (r.get("reason") == "imagegen_extension_queued" and obs.get("job_id") == job.id
            and obs.get("listing_key") == job.entity_id and obs.get("captured") == 0
            and obs.get("source_sha256") == r["source_sha256"]):
        return obs.get("state")
    return None


def obstacle(rows):
    for row in rows:
        data = row.payload_json or {}
        obs = data.get(FIELD) or {}
        if data.get("source_review") or obs.get("state") == "watermark_hold":
            return "source_hold"
        if (data.get("design_assets") or data.get("review_candidate")
                or result(row).get("output_sha256") or obs.get("captured")):
            return "output_present"
        if row.status in ("pending", "retry", "processing"):
            return "active"
    return None


def history(db, tenant, key):
    return list(db.scalars(select(Job).where(*scope(tenant), Job.entity_id == key)
        .order_by(Job.created_at.desc(), Job.id.desc()).with_for_update()
        .execution_options(populate_existing=True)))


def _eligibility(db, tenant, keys):
    picked = set(db.scalars(select(EtsySpyPicked.listing_key).where(
        EtsySpyPicked.tenant_id == tenant, EtsySpyPicked.listing_key.in_(keys))))
    allowed = set(db.scalars(select(Job.id).where(*scope(tenant), Job.entity_id.in_(keys),
        extraction_access_condition(tenant), render_allowed(tenant, Job.entity_id))))
    return picked, allowed


def prepare(db, tenant, rows, now, *, reviewed=None, eligibility=None):
    """A reviewed request binds the last job and actual image, not just a listing."""
    if not rows or not extraction_enabled():
        return "disabled_or_missing", None
    old = rows[0]
    p = old.payload_json
    r = result(old)
    why = outcome(old)
    source = r.get("source_sha256")
    key = old.entity_id
    if any(j.tenant_id != tenant or j.entity_id != key or j.job_type != EXTRACTION_JOB_TYPE
           or j.entity_type != "etsy_listing" for j in rows):
        return "wrong_scope", None
    if reviewed and (old.id, source) != reviewed:
        return "superseded", None
    blocked = obstacle(rows)
    if blocked:
        return blocked, None
    if why not in AUTO and not (reviewed and why in REVIEW):
        return "not_retryable", None
    if not reviewed and (p.get(TRACK) is not True or (p.get("retry") or {}).get("provider")):
        return "not_enrolled", None
    previous = p.get("retry") or {}
    index = 0 if reviewed or previous.get("kind") != KIND else previous.get("round")
    if not reviewed and previous.get("kind") == KIND and previous.get("parent_source") != source:
        return "source_changed", None
    if not reviewed and (type(index) is not int or index < 0 or index >= len(AUTO[why])):
        return "limit", None
    last = max(utc(old.completed_at), utc(old.updated_at))
    obs = p.get(FIELD) or {}
    if obs:
        if not obs.get("received_at"):
            return "missing_observation_time", None
        try:
            last = max(last, utc(datetime.fromisoformat(obs["received_at"])))
        except (TypeError, ValueError):
            return "invalid_observation_time", None
    manual_wait = 360 if why in {"send_unconfirmed", "gemini_send_receipt_unverified"} else 60
    wait = manual_wait if reviewed else AUTO[why][index]
    if last + timedelta(minutes=wait) > now:
        return "cooldown", None
    url = verified_image_url((p.get("source") or {}).get("url"))
    if (not url or sha256(url.encode()).hexdigest() != p.get("source_url_sha256")
            or p.get("source_scope") not in ("picked", "eligible")
            or (p.get("thumbnail_override_url") and p["thumbnail_override_url"] != url)):
        return "source_changed", None
    membership, allowed = eligibility or _eligibility(db, tenant, [key])
    picked = key in membership
    if (not picked and not eligible_extraction_enabled()) or old.id not in allowed:
        return "access_or_render_hold", None
    identity = f"etsy-extract:{KIND}:{old.id}:{source}"
    child = {k: p[k] for k in ("schema", "listing_key", "listing_title", "source",
             "source_url_sha256", "source_scope", "thumbnail_override_url") if k in p}
    child.update(engine="auto", fallback="ai_review", rights_status="unverified",
                 manual_qa_required=True, print_ready=False,
                 pick_generation=sha256(identity.encode()).hexdigest()[:24],
                 retry={"kind": KIND, "parent_id": old.id, "parent_source": source,
                        "reason": why, "reviewed": bool(reviewed),
                        "round": 0 if reviewed else index + 1})
    # A one-time user rerun of a review outcome stays on the original
    # provider. It cannot become an automatic retry or a provider fallback.
    if why in REVIEW:
        child["retry"]["provider"] = "gemini_web" if p.get("execution_provider") == "gemini_web" else "chatgpt"
    return "ready", Job(tenant_id=tenant, job_type=EXTRACTION_JOB_TYPE, entity_type="etsy_listing",
        entity_id=key, provider_key=EXTRACTION_ENGINE, provider_scope="external",
        priority=20 if picked else (11 if reviewed else 10), max_attempts=3,
        status="pending", idempotency_key=identity, payload_json=child, next_attempt_at=now)


def dispatchable(db, tenant, job):
    """Recheck just before lease, including late assets on older attempts."""
    retry = job.payload_json.get("retry") or {}
    if retry.get("kind") != KIND:
        return True
    rows = history(db, tenant, job.entity_id)
    if len(rows) < 2 or rows[0].id != job.id or obstacle(rows[1:]):
        return False
    parent = rows[1]
    return (parent.id == retry.get("parent_id") and outcome(parent) == retry.get("reason")
            and result(parent).get("source_sha256") == retry.get("parent_source")
            and parent.payload_json.get("source") == job.payload_json.get("source"))


def replenish(db, tenant, now):
    """At most one new generation per poll, on the existing serialized claim path."""
    if not enabled(tenant):
        return
    tick = monotonic()
    if tick - _last_scan.get(tenant, -100) < 45:
        return
    _last_scan[tenant] = tick
    other = aliased(Job)
    newer = select(other.id).where(*scope(tenant, other), other.entity_id == Job.entity_id,
        (other.created_at > Job.created_at) |
        ((other.created_at == Job.created_at) & (other.id > Job.id))).correlate(Job).exists()
    data = Job.payload_json
    q = select(Job.entity_id).where(*scope(tenant), Job.status == "completed",
        Job.provider_key == EXTRACTION_ENGINE, Job.cancellation_requested.is_(False),
        Job.completed_at <= now - timedelta(minutes=15), data[TRACK].as_boolean().is_(True),
        (data["result"]["reason"].as_string().in_(list(AUTO)) |
         (data[FIELD]["state"].as_string() == "timeout_review")),
        data["design_assets"][0]["id"].as_string().is_(None),
        ~newer, Job.entity_id > _cursor.get(tenant, "")).order_by(Job.entity_id)
    keys = db.scalars(q.limit(8)).all()
    _cursor[tenant] = ""
    for key in keys:
        _cursor[tenant] = key
        _, child = prepare(db, tenant, history(db, tenant, key), now)
        if child:
            db.add(child)
            db.flush()
            return


def reviewed_batch(db, tenant, keys, expected_digest, now, *, apply=False):
    """Operator-only entry point. Caller commits. No routing from public requests."""
    from app.core.config import get_settings
    if get_settings().AI_EMERGENCY_STOP_ENABLED or not extraction_enabled():
        raise ValueError("extraction_disabled")
    if not 0 < len(keys) <= 500 or len(set(keys)) != len(keys):
        raise ValueError("invalid_scope")
    if apply:
        lock_extraction_queue(db, tenant)
    q = select(Job).where(*scope(tenant), Job.entity_id.in_(keys)).order_by(
        Job.entity_id, Job.created_at.desc(), Job.id.desc())
    if apply:
        q = q.with_for_update().execution_options(populate_existing=True)
    groups = defaultdict(list)
    for row in db.scalars(q):
        groups[row.entity_id].append(row)
    if len(groups) != len(keys):
        raise ValueError("incomplete_scope")
    lines = []
    for key in keys:
        row = groups[key][0]
        lines.append(f"{key} {row.id} {result(row).get('source_sha256', '')}")
    digest = sha256("\n".join(sorted(lines)).encode()).hexdigest()
    if digest != expected_digest:
        raise ValueError("scope_changed")
    access = _eligibility(db, tenant, keys)
    children = []
    for key in keys:
        parent = groups[key][0]
        reason, child = prepare(db, tenant, groups[key], now, eligibility=access,
            reviewed=(parent.id, result(parent).get("source_sha256")))
        if child is None:
            raise ValueError("batch_blocked:" + reason)
        children.append(child)
    if apply:
        db.add_all(children)
        db.flush()
    return children
