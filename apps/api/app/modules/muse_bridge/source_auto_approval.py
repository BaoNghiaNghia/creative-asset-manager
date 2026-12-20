"""Approve a current front Native Master for UGC without inventing a visual review."""
import os

from sqlalchemy import select

from . import latest_artwork as latest
from .model import CamMuseCommand as Command

POLICY = "CAM_VIDEO_AUTO_SOURCE_V1"
KEY = "sourceAutoApproval"
TENANT = "creative-assets-prod"


def enabled(tenant):
    return (tenant == TENANT and latest.enabled()
            and os.getenv("CAM_MUSE_VIDEO_AUTO_SOURCE_ENABLED", "true").strip().lower() == "true")


def _path(job_id, asset_id):
    return f"/api/v1/etsy-spy/image-agents/designs/{job_id}/{asset_id}/original"


def approved(job):
    from .workflow_contract import review_fingerprint
    r = getattr(job, "output_receipts", None) or {}
    a = r.get(KEY)
    pin = r.get(latest.CURRENT)
    if (not isinstance(a, dict) or not isinstance(pin, dict) or "visual_qa" in r
            or a.get("policy") != POLICY or pin.get("policy") != latest.POLICY
            or not enabled(getattr(job, "tenant_id", None)) or not job.product_image_url):
        return False
    source, asset = pin.get("pinnedNativeJobId"), pin.get("pinnedNativeAssetId")
    return bool(latest.JOB.fullmatch(str(source)) and latest.ASSET.fullmatch(str(asset))
        and latest.SHA.fullmatch(str(job.artwork_sha256))
        and a.get("listingId") == job.listing_key
        and a.get("artworkSha256") == pin.get("artworkSha256") == job.artwork_sha256
        and a.get("sourceFingerprint") == review_fingerprint(job.product_image_url)
        and a.get("assetPath") == job.artwork_asset_path == _path(source, asset))


def _waiting(job):
    return (job is not None and job.status == job.source_state == "qa_hold"
            and job.attempts == 0 and not job.lease_hash and not job.lease_expires_at
            and not job.submitted_at and not job.completed_at and not job.artwork_asset_path
            and job.product_image_url and job.artwork_sha256
            and set(job.output_receipts or {}) <= {latest.CURRENT, latest.HISTORY})


def _matches(job, source):
    return (source and source.state == "saved" and source.position == "front"
            and source.digest == job.artwork_sha256 and source.source_url == job.product_image_url)


def sweep(db, tenant, jobs, now, queue, muse):
    """Inside queue recovery's tenant transaction. Lock commands before the listing."""
    from app.modules.etsy_spy.sms_listing_idea_lifecycle import render_blocked
    from .workflow_contract import review_fingerprint
    if not enabled(tenant):
        return 0
    selected = db.info.get("muse_latest_artwork", {}).get(tenant, {})
    count = 0
    for candidate in jobs:
        key = candidate.listing_key
        if not _waiting(candidate) or not _matches(candidate, selected.get(key)):
            continue
        query = select(Command).where(
            Command.tenant_id == tenant, Command.listing_key == key,
            Command.status.in_(("pending", "claimed"))).order_by(Command.command_id)
        locked = db.scalars(query.with_for_update(skip_locked=True)
                            .execution_options(populate_existing=True)).all()
        job = queue._lock_job(db, tenant, key)
        if (not _waiting(job) or len(locked) > 1 or render_blocked(db, tenant, key)
                or {c.command_id for c in locked} != {c.command_id for c in db.scalars(query)}):
            continue
        # Only a never-claimed automatic review can be superseded. Do not
        # change a command's phase under a worker with a cached review offer.
        if any(c.action != "review_artwork" or c.phase != "review_artwork"
               or c.status != "pending" or c.attempts or c.lease_hash or c.lease_expires_at
               or c.artwork_sha256 != job.artwork_sha256
               or (c.details or {}).get("origin") != queue.POLICY for c in locked):
            continue
        history = queue._history(db, tenant, key)
        if queue.refill_block_reason(job, history, now, muse):
            continue
        fresh = latest.load(db, tenant, [key]).get(key)
        selected[key] = fresh
        if not _matches(job, fresh):
            continue
        receipts = job.output_receipts or {}
        pin = receipts.get(latest.CURRENT) or latest.revision_marker(fresh, None, now)
        if (not isinstance(pin, dict) or pin.get("policy") != latest.POLICY
                or pin.get("artworkSha256") != fresh.digest
                or pin.get("pinnedNativeJobId") != fresh.job_id
                or pin.get("pinnedNativeAssetId") != fresh.asset_id):
            continue
        path = _path(fresh.job_id, fresh.asset_id)
        job.output_receipts = {**receipts, latest.CURRENT: pin, KEY: {
            "policy": POLICY, "listingId": key, "artworkSha256": fresh.digest,
            "sourceFingerprint": review_fingerprint(fresh.source_url), "assetPath": path,
            "approvedAtUtc": now.isoformat(), "independentVisualQaPassed": False}}
        job.status, job.source_state = "pending", "ready_for_muse"
        job.updated_at, job.artwork_asset_path = now, path
        for cmd in locked:
            queue.terminal_command(cmd, "completed", "superseded_by_auto_source_approval", now)
        count += 1
    return count
