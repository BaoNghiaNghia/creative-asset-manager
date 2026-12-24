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

from sqlalchemy import and_, case, func, or_, select
from sqlalchemy.orm import aliased

from app.modules.processing.model import ProcessingJobModel as Job
from .extension_observations import FIELD
from .extraction import (EXTRACTION_ENGINE, EXTRACTION_JOB_TYPE, extraction_enabled,
                         extraction_access_condition, eligible_extraction_enabled, lock_extraction_queue)
from .model import EtsySpyAgent, EtsySpyPicked
from .service import verified_image_url
from .sms_listing_idea_lifecycle import render_allowed

KIND = "design_empty_retry_v1"
TRACK = "_design_recovery_v1"
MAX_RETRIES = 2
TIMEOUTS = {"timeout_review", "gemini_inventory_result_timeout", "gemini_target_result_timeout"}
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


def evidence(row):
    data = row.payload_json or {}
    obs = data.get(FIELD) or {}
    if data.get("source_review") or obs.get("state") == "watermark_hold":
        return "source_hold"
    if (data.get("design_assets") or data.get("review_candidate")
            or result(row).get("output_sha256") or obs.get("captured")):
        return "output_present"
    return None


def obstacle(rows):
    for row in rows:
        if reason := evidence(row):
            return reason
        if row.status in ("pending", "retry", "processing"):
            return "active"
    return None


def history(db, tenant, key):
    return list(db.scalars(select(Job).where(*scope(tenant), Job.entity_id == key)
        .order_by(Job.created_at.desc(), Job.id.desc()).with_for_update()
        .execution_options(populate_existing=True)))


def internal_designs(tenant, keys):
    # Private, unmapped artwork is still an image. Listing previews are not.
    from .internal_review import REVIEW as PNG_REVIEW
    receipt = aliased(Job)
    return select(receipt.entity_id).where(
        receipt.tenant_id == tenant, receipt.entity_id.in_(keys),
        receipt.job_type == PNG_REVIEW, receipt.entity_type == "etsy_internal_review",
        receipt.status == "completed", receipt.cancellation_requested.is_(False),
        receipt.payload_json["kind"].as_string().in_(("opaque_design", "held_design")))


def _eligibility(db, tenant, keys):
    picked = set(db.scalars(select(EtsySpyPicked.listing_key).where(
        EtsySpyPicked.tenant_id == tenant, EtsySpyPicked.listing_key.in_(keys))))
    allowed = set(db.scalars(select(Job.id).where(*scope(tenant), Job.entity_id.in_(keys),
        Job.entity_id.not_in(internal_designs(tenant, keys)),
        extraction_access_condition(tenant), render_allowed(tenant, Job.entity_id))))
    return picked, allowed


def used_rounds(rows):
    """A new lease consumes a turn. Replays and renewals do not change attempt_count."""
    count = highest = 0
    for row in rows:
        meta = (row.payload_json or {}).get("retry") or {}
        # Older reviewed replacement batches were numbered and source-bound.
        # A normal operator thumbnail change has only kind and starts fresh.
        legacy = (meta.get("kind") == "thumbnail_override" and meta.get("reviewed") is True
                  and meta.get("parent_id") and meta.get("parent_source") and "round" in meta)
        if (meta.get("kind") != KIND and not legacy) or not (row.attempt_count or row.status == "completed"):
            continue
        number = meta.get("round")
        if type(number) is not int or number < 0:
            return MAX_RETRIES
        # Pre-policy reviewed batches stored round 0. They still consumed a turn.
        attempts = max(1, row.attempt_count or 0)
        count += attempts
        highest = max(highest, number + attempts - 1)
    return max(count, highest)


def enrolled(data, why):
    # Recover old, verified orchestrator timeouts on demand. No bulk rewriting.
    if (data.get("retry") or {}).get("provider"):
        return False
    return data.get(TRACK) is True or (
        TRACK not in data and data.get("execution_mode") == "orchestrator_v1"
        and why in TIMEOUTS)


def prepare(db, tenant, rows, now, *, reviewed=None, eligibility=None, preview=False):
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
    if not reviewed and not enrolled(p, why):
        return "not_enrolled", None
    previous = p.get("retry") or {}
    index = used_rounds(rows)
    if previous.get("kind") == KIND and previous.get("parent_source") != source:
        return "source_changed", None
    if index >= MAX_RETRIES:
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
    wait = AUTO[why][index] if why in AUTO else manual_wait
    if reviewed:
        wait = max(wait, manual_wait)
    url = verified_image_url((p.get("source") or {}).get("url"))
    if (not url or sha256(url.encode()).hexdigest() != p.get("source_url_sha256")
            or p.get("source_scope") not in ("picked", "eligible")
            or (p.get("thumbnail_override_url") and p["thumbnail_override_url"] != url)):
        return "source_changed", None
    membership, allowed = eligibility or _eligibility(db, tenant, [key])
    picked = key in membership
    if (not picked and not eligible_extraction_enabled()) or old.id not in allowed:
        return "access_or_render_hold", None
    if last + timedelta(minutes=wait) > now:
        return "cooldown", None
    if preview:
        return "ready", None
    identity = f"etsy-extract:{KIND}:{old.id}:{source}"
    child = {k: p[k] for k in ("schema", "listing_key", "listing_title", "source",
             "source_url_sha256", "source_scope", "thumbnail_override_url") if k in p}
    child.update(engine="auto", fallback="ai_review", rights_status="unverified",
                 manual_qa_required=True, print_ready=False,
                 pick_generation=sha256(identity.encode()).hexdigest()[:24],
                 retry={"kind": KIND, "parent_id": old.id, "parent_source": source,
                        "reason": why, "reviewed": bool(reviewed),
                        "round": index + 1})
    # A one-time user rerun of a review outcome stays on the original
    # provider. It cannot become an automatic retry or a provider fallback.
    if why in REVIEW:
        child["retry"]["provider"] = "gemini_web" if p.get("execution_provider") == "gemini_web" else "chatgpt"
    return "ready", Job(tenant_id=tenant, job_type=EXTRACTION_JOB_TYPE, entity_type="etsy_listing",
        entity_id=key, provider_key=EXTRACTION_ENGINE, provider_scope="external",
        priority=20 if picked else (11 if reviewed else 10), max_attempts=3,
        status="pending", idempotency_key=identity, payload_json=child, next_attempt_at=now)


def other_account(agent, *, manual=False):
    """Exclude the previous paired profile before ordering and limiting the queue.

    Even older pending children point to their closed parent. On a subsequent
    lease the child itself retains the most recent owner. Pairing the same
    named profile again must not count as a different account.
    """
    tenant = agent.tenant_id
    parent = aliased(Job)
    retry = Job.payload_json["retry"]
    source_id = retry["source_job_id" if manual else "parent_id"].as_string()
    source_owner = select(parent.claimed_by).where(
        *scope(tenant, parent), parent.entity_id == Job.entity_id,
        parent.id == source_id,
    ).correlate(Job).scalar_subquery()
    if manual:
        # A failed manual attempt leaves the same saved image in the gallery.
        # Rotate from that attempt when the operator clicks Retry again.
        prior = aliased(Job)
        latest = select(prior.claimed_by).where(
            *scope(tenant, prior), prior.entity_id == Job.entity_id,
            prior.id != Job.id, prior.claimed_by.is_not(None),
            prior.payload_json["retry"]["source_job_id"].as_string() == source_id,
        ).order_by(prior.claimed_at.desc().nulls_last(), prior.created_at.desc(),
                   prior.id.desc()).limit(1).correlate(Job).scalar_subquery()
        source_owner = case((source_owner.is_not(None), func.coalesce(latest, source_owner)))
    last_owner = case((Job.attempt_count > 0, Job.claimed_by), else_=source_owner)
    same_slot = select("etsy-image:" + EtsySpyAgent.id).where(
        EtsySpyAgent.tenant_id == tenant,
        or_(EtsySpyAgent.id == agent.id,
            func.lower(func.trim(EtsySpyAgent.name)) == func.lower(func.trim(agent.name))))
    return last_owner.not_in(same_slot)


def reclaim_exhausted(db, tenant, job):
    if not job.attempt_count or (job.payload_json.get("retry") or {}).get("kind") != KIND:
        return False
    return used_rounds(history(db, tenant, job.entity_id)) >= MAX_RETRIES


def dispatchable(db, tenant, job):
    """Recheck just before lease, including late assets on older attempts."""
    retry = job.payload_json.get("retry") or {}
    if retry.get("kind") != KIND:
        return True
    rows = history(db, tenant, job.entity_id)
    if len(rows) < 2 or rows[0].id != job.id or evidence(rows[0]) or obstacle(rows[1:]):
        return False
    if (used_rounds(rows[1:]) >= MAX_RETRIES or
            db.scalar(internal_designs(tenant, [job.entity_id]).limit(1)) is not None):
        return False
    parent = rows[1]
    return (parent.id == retry.get("parent_id") and outcome(parent) == retry.get("reason")
            and result(parent).get("source_sha256") == retry.get("parent_source")
            and parent.payload_json.get("source") == job.payload_json.get("source"))


def busy(db, tenant, now):
    """Check the whole tenant, including delayed, locked and other-device work."""
    data = Job.payload_json
    # A worker can miss a first pass because of SKIP LOCKED, provider
    # binding, or next_attempt_at. None of these means the queue drained.
    pending = and_(
        Job.status.in_(("pending", "retry")),
        Job.attempt_count < Job.max_attempts,
        extraction_access_condition(tenant),
        render_allowed(tenant, Job.entity_id),
    )
    cutoff = now - timedelta(minutes=10)
    state = data[FIELD]["state"].as_string()
    waiting = and_(
        Job.status == "completed",
        data["result"]["reason"].as_string() == "imagegen_extension_queued",
        data["design_assets"][0]["id"].as_string().is_(None),
        or_(and_(Job.completed_at > cutoff, state.is_(None)),
            and_(state.in_(("queued", "preparing", "waiting_result", "waiting_sync")),
                 data[FIELD]["observed_ms"].as_numeric(16, 0) >= int(cutoff.timestamp() * 1000))),
    )
    return db.scalar(select(Job.id).where(
        *scope(tenant), Job.provider_key == EXTRACTION_ENGINE,
        Job.cancellation_requested.is_(False),
        data["retry"]["kind"].as_string().is_distinct_from(KIND),
        pending | ((Job.status == "processing") & (Job.lease_expires_at > now)) | waiting,
    ).limit(1)) is not None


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
        Job.completed_at <= now - timedelta(minutes=15),
        (data[TRACK].as_boolean().is_(True) |
         ((data["execution_mode"].as_string() == "orchestrator_v1") &
          data[TRACK].as_boolean().is_(None))),
        data["retry"]["provider"].as_string().is_(None),
        data["retry"]["round"].as_string().is_distinct_from(str(MAX_RETRIES)),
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
            return child


def views(db, tenant, jobs, now):
    """Project status from the same ordered histories used by claim, without writes."""
    groups = defaultdict(list)
    for job in jobs:
        if job.tenant_id == tenant and job.entity_type == "etsy_listing" and job.job_type == EXTRACTION_JOB_TYPE:
            groups[job.entity_id].append(job)
    active = enabled(tenant)
    out, waiting = {}, {}
    for key, rows in groups.items():
        job = rows[0]
        if job.cancellation_requested:
            continue
        data = job.payload_json or {}
        meta = data.get("retry") or {}
        if meta.get("kind") == KIND and job.status in ("pending", "retry", "processing"):
            if obstacle(rows[1:]) or evidence(job):
                continue
            live = job.status == "processing" and job.lease_expires_at and utc(job.lease_expires_at) > now
            spent = used_rounds(rows)
            if spent >= MAX_RETRIES and not live:
                out[key] = dict(state="exhausted", round=MAX_RETRIES)
            else:
                out[key] = dict(state="running" if live else "waiting",
                                round=min(MAX_RETRIES, max(1, spent) if live else spent + 1))
            continue
        why = outcome(job)
        if obstacle(rows):
            continue
        used = used_rounds(rows)
        failed = meta.get("kind") == KIND and (job.status == "failed" or result(job).get("status") == "failed")
        if used >= MAX_RETRIES and (why in AUTO or why in REVIEW or why == "stopped" or failed):
            out[key] = dict(state="exhausted", round=MAX_RETRIES)
        elif active and why in AUTO and enrolled(data, why):
            waiting[key] = rows
        elif meta.get("kind") == KIND and why in {
                "queued", "preparing", "waiting_result", "waiting_sync"}:
            from .extension_observations import projection
            if projection(job, now).get("extension_progress", {}).get("state") == why:
                out[key] = dict(state="running", round=used)
    if waiting:
        eligibility = _eligibility(db, tenant, list(waiting))
        for key, rows in waiting.items():
            reason, _ = prepare(db, tenant, rows, now, eligibility=eligibility, preview=True)
            if reason in {"ready", "cooldown"}:
                out[key] = dict(state="waiting", round=used_rounds(rows) + 1)
    # A late private PNG can arrive after admission, even after the last
    # timeout. Suppress stale badges without mutating jobs on a read route.
    if out:
        for key in db.scalars(internal_designs(tenant, list(out))):
            out.pop(key, None)
    return out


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
