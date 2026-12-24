"""Wallet-funded single-take CAM video. Private Drive review, one reservation per product."""
from datetime import datetime
from hashlib import sha256
import time
from uuid import uuid4

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.modules.etsy_spy import picked_fleet
from app.modules.etsy_spy.imagegen_drive import read_design_from_drive
from app.modules.muse_bridge import jenca_control as control
from . import jenca_occasion as occasions, jenca_portrait as op, jenca_single as single
from .jenca_portrait import Job, Command, Photo, v, _check

CAMPAIGN = "cam-vertical-auto-v1"
APPROVAL = CAMPAIGN + ".json"
MOTION = "CAM_JENCA_NATURAL_1"
CREDIT_SECONDS = 600
# December 23 owner amendment. Only this existing approved wallet and reviewed
# pilot can use this Jenca model. A new tenant or campaign retains its primary.
LEGACY_BACKUP = "xai/grok-imagine-video"  # collect/refund only
BACKUP = v.mcp.SERVER2
MODELS = (v.MODEL, BACKUP, LEGACY_BACKUP)
MODEL_SECONDS = 1800
BOTH_SECONDS = 3600
AMBIGUOUS_SUBMIT_SECONDS = 900
STALE_RENDER_SECONDS = 4 * 3600
FRAME = (
    "One clearly adult wearer, shoulders square to the camera. Arms relaxed at the sides. "
    "Empty hands below the print. Entire design clearly visible with fabric margins."
)
ACTION = "One small glance to the side, shoulders still."
PAYOFF = "Eyes return to the lens."
OPENING = (
    "Extend the first on-body photo vertically into a native 9:16 still. Use its wearer and shirt "
    "unchanged. Keep the ink pixels, text, placement and scale intact. The second image is a close "
    "reference for ink detail only. Never copy its garment color or pose. Keep the head through hem "
    "in frame, torso large, print sharply in focus. No extra text, labels or objects in front. "
    + FRAME + " " + v.story.BODY + v.story.RULE
)


def plan(job, theme):
    topic, occasion, scene, cue = occasions.cue_for(job, theme)
    setting, sound, reaction = occasions.CUES[cue]
    opening = OPENING + f" Only in the distant background, suggest {setting}. Keep it unobtrusive."
    prompt = (
        "Animate the supplied photograph in a single continuous 15-second real-time phone shot. "
        "Steady camera at constant distance. Fixed framing from head to hem. "
        "The shirt stays front-facing, perfectly legible and identical to frame one throughout. "
        "Keep all lettering, ink, placement, neckline and garment color unchanged. "
        "Hands remain relaxed below the artwork. Natural blinking and quiet breathing. "
        f"Keep {setting} in the background. We hear {sound}. {ACTION} {PAYOFF} "
        f"Finish with {reaction}. No cuts, zoom, captions, other people or dialogue. " + v.story.RULE
    )
    return dict(motion=MOTION, topic=topic, occasion=occasion, scene=scene, plannedCutsSeconds=[],
                treatment=occasions.PROFILE, cue=cue, openingSha=sha256(opening.encode()).hexdigest(),
                promptSha=sha256(prompt.encode()).hexdigest(), referenceImagePrompt=opening, prompt=prompt)


def grant(tenant):
    from . import jenca_batch as batch
    data = control.read_private(batch.folder().joinpath(APPROVAL))
    _check(bool(tenant) and data.get("enabled") is True and data.get("tenant") == tenant and data.get("campaign") == CAMPAIGN
           and data.get("scope") == "all_eligible_front_c1717" and data.get("model") == v.MODEL
           and data.get("motion") == MOTION and data.get("budget") == "available_wallet"
           and data.get("creditCheckSeconds") == CREDIT_SECONDS and data.get("pilotRequired") is True
           and data.get("delivery") == "private_drive_review" and data.get("recharge") is False)
    return data


def main_photo(db, tenant, job):
    from . import jenca_batch as batch
    pack, _, _ = batch.source(db, tenant, job, automatic=True)
    photo = db.scalars(select(Photo).where(Photo.tenant_id == tenant, Photo.listing_key == job.listing_key,
        Photo.design_sha256 == job.artwork_sha256, Photo.garment_code == "C1717", Photo.placement.in_(op.PLACEMENTS),
        Photo.slot == 1, Photo.pack_id == pack, picked_fleet.active_image(tenant))).one()
    return pack, photo.drive_file_id, photo.output_sha256


def auto_phase_ready(db, tenant, job, cmd):
    from app.modules.etsy_spy.sms_listing_idea_lifecycle import render_blocked
    from app.modules.muse_bridge import jenca_pack
    b = op.bridge
    if not job or not cmd or render_blocked(db, tenant, job.listing_key):
        return False
    if (cmd.action != "create_video" or cmd.phase != "create_video"
            or cmd.status != "pending" or cmd.attempts != 0
            or job.status != "pending" or job.source_state != "ready_for_muse"
            or job.attempts != 0 or not job.artwork_sha256
            or job.artwork_sha256 != cmd.artwork_sha256):
        return False
    if b.skips.active(job) or b.skips.park_active(job):
        return False
    receipts = job.output_receipts if isinstance(job.output_receipts, dict) else {}
    if (v.pending(receipts)
            or receipts.get("videoCapabilityHold")
            or b._automation_soft_hold_active(receipts)
            or b._render_retry_wait_seconds(receipts) > 0):
        return False
    if op.RATIO not in (set(b._job_required_aspects(job)) - b._verified_video_ratios(job)):
        return False
    pinned_scope = (cmd.details or {}).get("requiredVideoAspectRatios")
    if pinned_scope not in (None, [op.RATIO]):
        return False
    return jenca_pack.complete(db, tenant, job.listing_key, job.artwork_sha256)


def reconcile_muse_handoff(db, tenant):
    """Release Muse image/video holds and hand off stuck Muse jobs with 10 verified C1717 photos to Jenca."""
    from app.modules.image_orchestrator import worker_driven as wd
    from app.modules.muse_bridge import jenca_pack
    b = op.bridge
    now = b._utc()
    released_image_holds = set()
    released_muse_leases = set()
    handoff_listings = set()

    # 1. Release dead/quarantined muse-image worker_driven holds blocking picked_fleet on empty galleries.
    wd_rows = db.scalars(wd.jobs(tenant).where(
        picked_fleet.Job.cancellation_requested.is_(False),
        picked_fleet.Job.status.in_(("failed", "retry")),
    )).all()
    for m in wd_rows:
        if m.lease_expires_at is not None and picked_fleet.when(m.lease_expires_at) > now:
            continue
        has_plan = db.scalar(picked_fleet.rows(tenant).with_only_columns(picked_fleet.Job.id).where(
            picked_fleet.Job.entity_id == m.entity_id,
        ).limit(1)) is not None
        if has_plan:
            continue
        has_gallery = db.scalar(select(Photo.slot).where(
            Photo.tenant_id == tenant,
            Photo.listing_key == m.entity_id,
            picked_fleet.active_image(tenant),
        ).limit(1)) is not None
        if has_gallery:
            continue
        m.cancellation_requested = True
        m.updated_at = now
        m.payload_json = {
            **(m.payload_json or {}),
            picked_fleet.FENCE: {"kind": "muse_handoff_cancelled_v1", "at": now.isoformat()},
        }
        released_image_holds.add(m.entity_id)

    def _jenca_owned_or_has_media(listing_key, job_obj):
        if listing_key == single.PILOT:
            return True
        if job_obj is not None:
            rec = job_obj.output_receipts if isinstance(job_obj.output_receipts, dict) else {}
            if (b._verified_video_ratios(job_obj) or rec.get("drive_uploads")
                    or rec.get("videos") or rec.get(v.JOURNAL) or rec.get(REFUND)):
                return True
        jenca_cmd = db.scalar(select(Command.command_id).where(
            Command.tenant_id == tenant,
            Command.listing_key == listing_key,
            or_(
                Command.details[op.MARK]["campaign"].as_string().is_not(None),
                Command.details[REFUND]["campaign"].as_string().is_not(None),
            ),
        ).limit(1))
        return jenca_cmd is not None

    # 2. Release active or expired external Muse command/job leases so Muse never holds any job.
    claimed_cmds = db.scalars(select(Command).where(
        Command.tenant_id == tenant,
        Command.status == "claimed",
    )).all()
    for c in claimed_cmds:
        if c.action == "execute_task" or not c.listing_key or (c.details or {}).get(op.MARK):
            continue
        j = db.get(Job, (tenant, c.listing_key))
        if _jenca_owned_or_has_media(c.listing_key, j):
            continue
        if c.action == "review_artwork" or c.phase == "review_artwork":
            c.status = "failed"
            c.finished_at = now
        else:
            c.status = "pending"
        c.lease_hash = None
        c.lease_expires_at = None
        c.updated_at = now
        released_muse_leases.add(c.listing_key)

    leased_jobs = db.scalars(select(Job).where(
        Job.tenant_id == tenant,
        or_(Job.status == "claimed", Job.lease_hash.is_not(None), Job.lease_expires_at.is_not(None)),
    )).all()
    for j in leased_jobs:
        if _jenca_owned_or_has_media(j.listing_key, j):
            continue
        if j.status == "claimed":
            j.status = "pending"
        j.lease_hash = None
        j.lease_expires_at = None
        j.updated_at = now
        released_muse_leases.add(j.listing_key)

    # 3. Transfer all completed 10-photo picked_fleet listings stuck in Muse state over to Jenca.
    clear_keys = (
        "videoWorkScope",
        "videoCapabilityHold",
        "gatewayProviderSubmissions",
        "hero_sources",
        "story_action_v1",
        "automationSoftHold",
        "automationRenderRetry",
        "museWorkerOwner",
        "museSkipReconciliation",
        b.account_resources.ACCOUNT_LEASE_KEY,
    )
    cmd_clear_keys = (
        b.account_resources.ACCOUNT_LEASE_KEY,
        "gatewayProviderSubmissions",
        "museWorkerOwner",
        "leaseOwner",
        "museSkipReconciliation",
    )
    completed_plans = db.scalars(picked_fleet.rows(tenant).where(
        picked_fleet.Job.payload_json["state"].as_string() == "complete",
    )).all()
    for plan_row in completed_plans:
        listing = plan_row.entity_id
        plan_data = plan_row.payload_json if isinstance(plan_row.payload_json, dict) else {}
        art = str(plan_data.get("design") or "")
        if (listing == single.PILOT
                or not b.LISTING_ID.fullmatch(listing or "")
                or not b.HEX64.fullmatch(art)
                or not jenca_pack.complete(db, tenant, listing, art)):
            continue
        all_cmds = db.scalars(select(Command).where(
            Command.tenant_id == tenant,
            Command.listing_key == listing,
        ).order_by(Command.created_at.desc(), Command.command_id.desc())).all()
        if any((c.details or {}).get(op.MARK) or (c.details or {}).get(REFUND) for c in all_cmds):
            continue
        job = db.get(Job, (tenant, listing))
        changed = False
        if job is not None:
            rec = dict(job.output_receipts or {})
            if (b._verified_video_ratios(job) or rec.get("drive_uploads") or rec.get("videos")
                    or rec.get(v.JOURNAL) or rec.get(REFUND) or b.skips.park_active(job)):
                continue
        else:
            picked = db.get(picked_fleet.Picked, (tenant, listing))
            if picked is None:
                continue
            raw_title = str(plan_data.get("title") or "").strip()
            if len(raw_title) < 5:
                raw_title = f"C1717 Listing {listing}"
            job = Job(
                tenant_id=tenant,
                listing_key=listing,
                picked_at=picked.picked_at,
                title=raw_title[:700],
                artwork_sha256=art,
                source_state="ready_for_muse",
                status="pending",
                attempts=0,
                output_receipts={},
                created_at=now,
                updated_at=now,
            )
            db.add(job)
            db.flush()
            rec = {}
            changed = True

        src_job, src_asset = plan_data.get("job"), plan_data.get("asset")
        candidate_path = (
            f"/api/v1/etsy-spy/image-agents/designs/{src_job}/{src_asset}/original"
            if isinstance(src_job, str) and isinstance(src_asset, str)
            else ""
        )
        valid_path = candidate_path if b.ARTWORK_PATH.fullmatch(candidate_path) else (job.artwork_asset_path or "")
        removed = {}
        for k in clear_keys:
            if rec.get(k) is not None:
                removed[k] = rec.pop(k)
        pin = rec.get("story_contract_v33")
        if pin is not None and not (b._story_lite_pin(pin) and pin.get("artworkSha256") == art):
            removed["story_contract_v33"] = rec.pop("story_contract_v33")
        regen = rec.get("videoRegeneration")
        if isinstance(regen, dict) and op.RATIO not in (regen.get("requiredVideoAspectRatios") or [op.RATIO]):
            removed["videoRegeneration"] = rec.pop("videoRegeneration")

        prior_art = job.artwork_sha256
        needs_job_norm = bool(
            removed
            or prior_art != art
            or job.source_state != "ready_for_muse"
            or job.status != "pending"
            or job.attempts != 0
            or job.lease_hash is not None
            or job.lease_expires_at is not None
            or (valid_path and job.artwork_asset_path != valid_path)
            or len((job.title or "").strip()) < 5
        )
        if needs_job_norm:
            if prior_art and prior_art != art:
                versions = list(rec.get("artworkVersionHistory") or [])[-19:]
                versions.append({
                    "artworkSha256": prior_art,
                    "supersededAtUtc": now.isoformat(),
                    "reason": "jenca_muse_handoff",
                })
                rec["artworkVersionHistory"] = versions
            archive = list(rec.get("museHandoffArchiveV1") or [])[-9:]
            archive.append({
                "at": now.isoformat(),
                "artwork": art,
                "priorArtwork": prior_art,
                "priorStatus": job.status,
                "priorSourceState": job.source_state,
                "priorAttempts": job.attempts,
                "clearedKeys": sorted(removed),
            })
            rec["museHandoffArchiveV1"] = archive
            job.artwork_sha256 = art
            if valid_path:
                job.artwork_asset_path = valid_path
            if len((job.title or "").strip()) < 5:
                job.title = f"C1717 Listing {listing}"
            job.source_state = "ready_for_muse"
            job.status = "pending"
            job.attempts = 0
            job.lease_hash = None
            job.lease_expires_at = None
            job.output_receipts = rec
            job.updated_at = now
            changed = True

        open_cmds = [c for c in all_cmds if c.status in ("pending", "claimed")]
        open_video = next(
            (c for c in open_cmds if c.action == "create_video" and c.phase == "create_video"),
            None,
        )
        for extra_cmd in open_cmds:
            if extra_cmd is open_video:
                continue
            extra_cmd.status = "failed"
            extra_cmd.lease_hash = None
            extra_cmd.lease_expires_at = None
            extra_cmd.finished_at = now
            extra_cmd.updated_at = now
            extra_cmd.details = {
                **(extra_cmd.details or {}),
                "museHandoffSupersededAtUtc": now.isoformat(),
            }
            changed = True

        if open_video is not None:
            d = dict(open_video.details or {})
            cmd_dirty = (
                open_video.status != "pending"
                or open_video.attempts != 0
                or open_video.artwork_sha256 != art
                or open_video.lease_hash is not None
                or open_video.lease_expires_at is not None
                or open_video.finished_at is not None
                or d.get("requiredVideoAspectRatios") != [op.RATIO]
                or any(k in d for k in cmd_clear_keys)
            )
            if cmd_dirty:
                for k in cmd_clear_keys:
                    d.pop(k, None)
                d["requiredVideoAspectRatios"] = [op.RATIO]
                open_video.status = "pending"
                open_video.attempts = 0
                open_video.artwork_sha256 = art
                open_video.lease_hash = None
                open_video.lease_expires_at = None
                open_video.finished_at = None
                open_video.details = d
                open_video.updated_at = now
                changed = True
        else:
            cid = str(uuid4())
            db.add(Command(
                tenant_id=tenant,
                command_id=cid,
                listing_key=listing,
                action="create_video",
                phase="create_video",
                request_id=f"jenca-handoff:{listing}:{art[:16]}:{cid[:8]}",
                artwork_sha256=art,
                status="pending",
                attempts=0,
                details={"requiredVideoAspectRatios": [op.RATIO], "museHandoffV1": True},
                created_at=now,
                updated_at=now,
            ))
            changed = True

        if changed:
            handoff_listings.add(listing)

    if released_image_holds or released_muse_leases or handoff_listings:
        db.commit()
    return {
        "handoff_listings": sorted(handoff_listings),
        "released_image_holds": sorted(released_image_holds),
        "released_muse_leases": sorted(released_muse_leases),
    }


async def main_bytes(tenant, ref):
    pack, remote, digest = ref
    data = await read_design_from_drive(tenant_id=tenant, asset_id=f"{pack}:listing-01:original",
        remote_id=remote, sha256=digest, max_bytes=24*1024*1024)
    _check(sha256(data).hexdigest() == digest)
    return data


def _superseded_visual(visual):
    if not isinstance(visual, dict):
        return False
    return (
        "source_superseded" in (visual.get("issues") or ())
        or visual.get("method") == "source_superseded_hold"
    )


def reviewed_copy(it):
    video = it.get("sha256")
    file = it.get("reviewDrive") or {}
    visual = it.get("visual") or {}
    if _superseded_visual(visual):
        return False
    return bool(
        it.get("campaign") == CAMPAIGN
        and it.get("state") == "operator_review"
        and it.get("id")
        and (it.get("direction") or {}).get("motion") == MOTION
        and it.get("model") in MODELS
        and file.get("storageVerified") is True
        and file.get("drive_file_id")
        and file.get("qaStatus") == "pending_review"
        and video
        and video == file.get("sha256")
        and (not visual.get("sha256") or visual.get("sha256") == video)
        and it.get("main")
        and (not visual.get("main") or visual.get("main") == it["main"])
    )


def verified(it):
    return reviewed_copy(it)


def publishable(entry, job):
    if not job or not getattr(job, "artwork_sha256", None):
        return False
    video = entry.get("sha256")
    file = entry.get("reviewDrive") or {}
    visual = entry.get("visual") or {}
    if _superseded_visual(visual):
        return False
    expected_folder = f"listing_{job.listing_key}/design_{job.artwork_sha256[:16]}_front/video_ugc"
    return bool(
        entry.get("campaign") == CAMPAIGN
        and entry.get("state") == "operator_review"
        and entry.get("id")
        and entry.get("listing") == job.listing_key
        and entry.get("artwork") == job.artwork_sha256
        and entry.get("model") in MODELS
        and (entry.get("direction") or {}).get("motion") == MOTION
        and video
        and video == file.get("sha256")
        and (not visual.get("sha256") or visual.get("sha256") == video)
        and entry.get("main")
        and (not visual.get("main") or visual.get("main") == entry["main"])
        and file.get("storageVerified") is True
        and file.get("storage_provider") == "google_drive_managed"
        and file.get("drive_file_id")
        and file.get("drive_folder_id")
        and file.get("relativeFolder") == expected_folder
    )


def stored_upload_entry(saved):
    return {
        **saved,
        "storyVersion": op.bridge.STORY_VERSION,
        "storyOutputContract": op.bridge.LITE_OUTPUT,
        "storySourceContract": op.bridge.LITE_SOURCE,
        "creativePolicy": op.bridge.LITE_POLICY,
        "storyQaStatus": "pending_review",
        "characterQaStatus": "pending_review",
        "sourcePlacementQa": "not_required",
        "sourceVisualContentIndependentlyVerified": True,
        "garmentSkuContract": op.bridge.GARMENT_SKU,
        "garmentPolicyVersion": op.bridge.GARMENT_POLICY_VERSION,
        "garmentQaStatus": "pending_independent_visual_review",
        "motionPromptVersion": MOTION,
        "motionVersionSource": CAMPAIGN,
    }


def _apply_verified_upload(receipts, entry):
    uploads = dict(receipts.get("drive_uploads") or {})
    existing = uploads.get(op.RATIO)
    if isinstance(existing, dict) and existing.get("storageVerified") is True:
        return False
    uploads[op.RATIO] = stored_upload_entry(entry["reviewDrive"])
    receipts["drive_uploads"] = uploads
    receipts.setdefault("videoContentQa", "pending_review")
    receipts.setdefault("videoGarmentQa", "pending_independent_visual_review")
    receipts.setdefault("camLinked", False)
    receipts["videoLastStoredAtUtc"] = op.bridge._utc().isoformat()
    receipts.setdefault("videoStoryQa", "pending_review")
    receipts.setdefault("videoCharacterQa", "pending_review")
    receipts.setdefault("video150mmPlacementQa", "not_required")
    return True


def _has_open_video_command(db, tenant, listing_key, command_id=None):
    base = select(Command.command_id).where(
        Command.tenant_id == tenant,
        Command.listing_key == listing_key,
        Command.phase == "create_video",
        Command.status.in_(("pending", "claimed")),
    )
    if command_id and db.scalar(base.where(Command.command_id == command_id).limit(1)) is not None:
        return True
    return db.scalar(base.limit(1)) is not None


def _close_video_command(db, tenant, listing_key, entry, job, now):
    command_id = entry.get("command")
    base = select(Command).where(
        Command.tenant_id == tenant,
        Command.listing_key == listing_key,
        Command.phase == "create_video",
        Command.status.in_(("pending", "claimed")),
    )
    cmd = None
    if command_id:
        cmd = db.scalar(
            base.where(Command.command_id == command_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
    if cmd is None:
        cmd = db.scalar(base.with_for_update().execution_options(populate_existing=True))
    if cmd is None:
        return False
    verified_ratios = op.bridge._verified_video_ratios(job) | {op.RATIO}
    required = (cmd.details or {}).get("requiredVideoAspectRatios")
    completed = required if isinstance(required, list) and required and set(required) <= verified_ratios else [op.RATIO]
    linked = bool((job.output_receipts or {}).get("camLinked"))
    cmd.status = "receipt_submitted"
    cmd.lease_hash = None
    cmd.lease_expires_at = None
    cmd.finished_at = now
    cmd.updated_at = now
    cmd.details = {
        **(cmd.details or {}),
        "completedVideoAspectRatios": completed,
        "allVideoAspectsComplete": verified_ratios == {"9:16", "16:9"},
        "deferredVideoAspectRatios": [r for r in ("9:16", "16:9") if r not in verified_ratios],
        "videoReceiptNotCamLinked": not linked,
        "outcome": "success",
        "completedPhase": "create_video",
        "lastCompletedAtUtc": now.isoformat(),
    }
    return True


def attach_finished(db, tenant, a, expected, *, visual, review_drive):
    job, item = op._locked(db, tenant, a)
    _check(item == expected)
    now = op.bridge._utc()
    updated = {**item, "visual": visual, "reviewDrive": review_drive}
    receipts = dict(job.output_receipts or {})
    receipts[v.JOURNAL] = {**receipts.get(v.JOURNAL, {}), op.RATIO: updated}
    can_publish = publishable(updated, job)
    if can_publish and _apply_verified_upload(receipts, updated):
        job.updated_at = now
    job.output_receipts = receipts
    if can_publish:
        _close_video_command(db, tenant, job.listing_key, updated, job, now)
    db.commit()


def promote_existing_verified(db, tenant):
    from . import jenca_batch as batch
    promoted = []
    rows = db.scalars(select(Job).where(
        Job.tenant_id == tenant,
        Job.output_receipts[v.JOURNAL][op.RATIO]["campaign"].as_string() == CAMPAIGN,
        Job.output_receipts[v.JOURNAL][op.RATIO]["state"].as_string() == "operator_review",
    ).order_by(Job.picked_at, Job.listing_key)).all()
    for candidate in rows:
        entry = batch.item(candidate)
        if not publishable(entry, candidate):
            continue
        already_uploaded = (
            ((candidate.output_receipts or {}).get("drive_uploads") or {})
            .get(op.RATIO, {})
            .get("storageVerified") is True
        )
        if already_uploaded and not _has_open_video_command(db, tenant, candidate.listing_key, entry.get("command")):
            continue
        locked = db.scalar(select(Job).where(
            Job.tenant_id == tenant, Job.listing_key == candidate.listing_key,
            Job.artwork_sha256 == candidate.artwork_sha256,
        ).with_for_update().execution_options(populate_existing=True))
        if not locked:
            continue
        live_entry = batch.item(locked)
        if not publishable(live_entry, locked):
            db.rollback()
            continue
        now = op.bridge._utc()
        receipts = dict(locked.output_receipts or {})
        upload_changed = _apply_verified_upload(receipts, live_entry)
        if upload_changed:
            locked.output_receipts = receipts
            locked.updated_at = now
        cmd_closed = _close_video_command(db, tenant, locked.listing_key, live_entry, locked, now)
        if upload_changed or cmd_closed:
            db.commit()
            promoted.append(locked.listing_key)
        else:
            db.rollback()
    return promoted


async def stage_existing_r2_cache(tenant, listings=None, *, db=None):
    """Stage verified Jenca 9:16 MP4s from managed Google Drive into R2 cache when enabled."""
    from contextlib import nullcontext
    from app.core.database import SessionLocal
    from app.domain.providers.contracts import OpenStoredAssetInput
    from app.modules.etsy_spy.imagegen_drive import provider_and_folder
    from app.modules.etsy_spy.listing_drive_folders import ROOT_FOLDER_ID, verify_listing_file_provenance
    from app.modules.muse_bridge.ugc_media_cache import available, config_for_tenant, stage_uploaded
    from app.modules.muse_bridge.video_asset_identity import video_asset_id

    config = config_for_tenant(tenant)
    if config is None:
        return {"configured": False, "staged": [], "already_cached": [], "failed": []}
    ctx = nullcontext(db) if db is not None else SessionLocal()
    with ctx as session:
        stmt = select(Job.listing_key, Job.artwork_sha256, Job.output_receipts).where(
            Job.tenant_id == tenant,
            Job.output_receipts[v.JOURNAL][op.RATIO]["campaign"].as_string() == CAMPAIGN,
        )
        if listings:
            stmt = stmt.where(Job.listing_key.in_(list(listings)))
        snapshots = session.execute(stmt.order_by(Job.listing_key)).all()
        if db is None:
            session.rollback()
    if not snapshots:
        return {"configured": True, "staged": [], "already_cached": [], "failed": []}
    provider, root = provider_and_folder()
    if root != ROOT_FOLDER_ID:
        return {"configured": True, "staged": [], "already_cached": [], "failed": [r.listing_key for r in snapshots]}
    staged, cached, failed = [], [], []
    max_bytes = 40 * 1024 * 1024
    for row in snapshots:
        upload = ((row.output_receipts or {}).get("drive_uploads") or {}).get(op.RATIO)
        if not isinstance(upload, dict) or upload.get("storageVerified") is not True:
            continue
        digest = str(upload.get("sha256") or "")
        remote_id = str(upload.get("drive_file_id") or "")
        folder_id = str(upload.get("drive_folder_id") or "")
        if not (digest and remote_id and folder_id and row.artwork_sha256):
            failed.append(row.listing_key)
            continue
        if await available(config, tenant=tenant, sha=digest, kind="playback"):
            cached.append(row.listing_key)
            continue
        try:
            asset_id = video_asset_id(row.listing_key, row.artwork_sha256, "vertical", upload.get("storageRevision"))
            await verify_listing_file_provenance(
                provider=provider,
                remote_file_id=remote_id,
                folder_id=folder_id,
                tenant_id=tenant,
                asset_id=asset_id,
                sha256=digest,
            )
            media = await provider.open_asset(OpenStoredAssetInput(
                tenant_id=tenant,
                asset_id=asset_id,
                remote_file_id=remote_id,
                content_type="video/mp4",
            ))
            buf = bytearray()
            try:
                async for chunk in media.body:
                    buf.extend(chunk)
                    if len(buf) > max_bytes:
                        raise ValueError("video_too_large")
            finally:
                await media.close()
            mp4 = bytes(buf)
            if sha256(mp4).hexdigest() != digest:
                raise ValueError("video_checksum_mismatch")
            status = await stage_uploaded(config, tenant=tenant, sha=digest, mp4=mp4)
            if status.get("playback") or await available(config, tenant=tenant, sha=digest, kind="playback"):
                staged.append(row.listing_key)
            else:
                failed.append(row.listing_key)
        except Exception:
            failed.append(row.listing_key)
    return {"configured": True, "staged": staged, "already_cached": cached, "failed": failed}


HELD_PILOT = ("1664806389", "9403", "d253954f126e81d94fdbf4b0f4773a3503841e470f12f69922cb80d32690b7e6")


def rollout_ready(pilot):
    return verified(pilot)


def _terminal_time(it):
    return it.get("failedAt") or int(datetime.fromisoformat(it["at"]).timestamp())


def route(pilot, history, now):
    """Replay durable results, including replaced attempts. Return model, wait and reason."""
    primary = v.MODEL
    enabled = bool(pilot and rollout_ready(pilot) and
                   (pilot.get("listing"), pilot.get("id"), pilot.get("sha256")) == HELD_PILOT)
    strikes = {primary: 0, BACKUP: 0}
    until = {primary: 0, BACKUP: 0}
    down = set()
    blocked = credit = 0
    seen = set()
    for it in sorted(history, key=_terminal_time):
        model = it.get("model")
        if model not in MODELS or not it.get("id") or it["id"] in seen:
            continue
        seen.add(it["id"])
        if it.get("state") == "operator_review" and (it.get("reviewDrive") or {}).get("storageVerified") is True:
            # A finished render can still be quarantined by visual QA. Never publish it here.
            down.clear()
            blocked = credit = 0
            strikes[model] = until[model] = 0
            continue
        if it.get("state") != "operator_failed" or it.get("failure") != "provider_failed":
            continue
        stamp, kind = _terminal_time(it), it.get("failureKind")
        if kind == "credit":
            credit = stamp + CREDIT_SECONDS
            continue
        if kind in ("content", "reference", "settings"):
            continue
        if model == LEGACY_BACKUP:
            # This was a different endpoint. Carry a recent outage forward for
            # the first Server 2 probe, without counting it as a Server 2 failure.
            if primary in down and strikes[primary] >= 2 and BACKUP not in down:
                until[primary] = stamp + MODEL_SECONDS
            continue
        strikes[model] += 1
        down.add(model)
        if strikes[model] >= 2:
            until[model] = stamp + MODEL_SECONDS
        if len(down) == 2:
            # A failed probe extends the pause. Only a completed job clears it.
            blocked = stamp + BOTH_SECONDS
    if credit > max(now, blocked):
        return None, credit - now, "credit"
    if blocked > now:
        return None, blocked - now, "both_servers"
    if blocked:
        return primary, 0, "probe"
    if until[primary] > now:
        if enabled and until[BACKUP] <= now:
            return BACKUP, 0, "primary_cooldown"
        return None, until[primary] - now, "model_cooldown"
    return primary, 0, "primary"


def history_for(db, tenant, listings):
    if not listings:
        return []
    allowed = set(listings)
    history = []
    for entry in (Job.output_receipts[v.JOURNAL][op.RATIO], Job.output_receipts[REFUND]):
        rows = db.execute(select(Job.listing_key, entry).where(
            Job.tenant_id == tenant,
            entry["campaign"].as_string() == CAMPAIGN,
            entry["model"].as_string().in_(MODELS),
        )).all()
        history.extend(item for key, item in rows if key in allowed and isinstance(item, dict))
    return history


def pick_model(db, tenant, listings, pilot):
    return route(pilot, history_for(db, tenant, listings), int(time.time()))[0]


REFUND = "jencaRefundedAttemptV1"


def refund_matches(it, remote):
    return (it.get("state") == "operator_failed" and it.get("pilot") is False
            and it.get("campaign") == CAMPAIGN and it.get("model") in MODELS
            and it.get("failure") == "provider_failed" and not it.get("sha256") and not it.get("reviewDrive")
            and it.get("failureKind") in (None, "unknown", "refunded")
            and it.get("id") and str(remote.get("id", remote.get("jobId"))) == it["id"]
            and remote.get("model") == it["model"] and v.mcp.confirmed_refund(remote)
            and type(remote.get("cost_credits")) is int and remote["cost_credits"] > 0
            and remote["cost_credits"] == it.get("quotedCredits"))


def archive_refund(job, cmd, original):
    """Replace only inside the new claim transaction. No intermediate commit."""
    from . import jenca_batch as batch
    old = batch.item(job)
    receipts, details = job.output_receipts, cmd.details
    mark = details.get(op.MARK) or {}
    _check(original and old.get("id") == original and old.get("state") == "operator_failed"
           and old.get("failure") == "provider_failed" and old.get("pilot") is False
           and old.get("campaign") == CAMPAIGN and old.get("model") in MODELS
           and old.get("failureKind") in (None, "unknown", "refunded")
           and old.get("command") == cmd.command_id and old.get("listing") == job.listing_key
           and old.get("artwork") == job.artwork_sha256 and not old.get("sha256")
           and not old.get("reviewDrive") and set(receipts[v.JOURNAL]) == {op.RATIO}
           and mark.get("campaign") == CAMPAIGN and all(old.get(k) == val for k,val in mark.items())
           and REFUND not in receipts and REFUND not in details)
    job.output_receipts = {**{k:val for k,val in receipts.items() if k != v.JOURNAL},
                           REFUND: dict(old, failureKind="refunded")}
    cmd.details = {**{k:val for k,val in details.items() if k != op.MARK},
                   REFUND: dict(mark, id=original, failureKind="refunded")}


def preview_refund(db, tenant, job, old):
    from . import jenca_batch as batch
    cmd = db.get(Command, (tenant, old["command"]))
    if not cmd or cmd.listing_key != job.listing_key or REFUND in cmd.details:
        return False
    receipts, details = job.output_receipts, cmd.details
    with db.no_autoflush:
        try:
            archive_refund(job, cmd, old["id"])
            return batch.eligible(db, tenant, job, automatic=True)
        finally:
            job.output_receipts, cmd.details = receipts, details


def refunded_candidate(db, tenant, listings):
    if not listings:
        return None
    allowed = set(listings)
    from . import jenca_batch as batch
    journal = Job.output_receipts[v.JOURNAL][op.RATIO]
    rows = db.scalars(select(Job).where(Job.tenant_id == tenant,
        Job.status == "pending", Job.source_state == "ready_for_muse", Job.attempts == 0,
        journal["campaign"].as_string() == CAMPAIGN, journal["state"].as_string() == "operator_failed"
        ).order_by(journal["at"].as_string())).all()
    for job in rows:
        if job.listing_key not in allowed:
            continue
        old = batch.item(job)
        if (REFUND in job.output_receipts or old.get("failureKind") not in (None,"unknown","refunded")
                or batch.opening_blocked(job.listing_key) or not preview_refund(db,tenant,job,old)):
            continue
        when = old.get("failedAt") or int(datetime.fromisoformat(old["at"]).timestamp())
        if time.time() - when < CREDIT_SECONDS:
            continue
        db.rollback()
        try:
            remote = v.mcp.Jenca(v.render_key()).job_status(old["id"], old["model"])
        except (v.mcp.Refusal, ValueError, KeyError, TypeError):
            continue  # Inconclusive history never authorizes a replacement.
        except (v.mcp.Unavailable, v.mcp.Rejected):
            return None
        if refund_matches(old, remote):
            return job, old["id"]
    return None


def snapshot(db, tenant):
    # Reservation and proof are read from the same tenant. Never infer success from a status file.
    from . import jenca_batch as batch
    rows = db.execute(select(Command.details[op.MARK], Job).outerjoin(Job,
        (Job.tenant_id == Command.tenant_id) & (Job.listing_key == Command.listing_key)).where(
        Command.tenant_id == tenant, Command.details[op.MARK]["campaign"].as_string() == CAMPAIGN)
        .execution_options(populate_existing=True)).all()
    pilots, pending, listings, artwork = [], [], set(), set()
    for mark, job in rows:
        _check(job and job.listing_key == mark["listing"] and mark["listing"] not in listings)
        it = batch.item(job)
        _check(it.get("campaign") == CAMPAIGN and all(it.get(k) == mark[k] for k in
               ("listing", "artwork", "hero", "pilot", "main", "reserved")))
        _check(it.get("model") == mark.get("model", v.MODEL)
               and it.get("model") in MODELS
               and (not mark["pilot"] or it["model"] == v.MODEL))
        listings.add(mark["listing"])
        artwork.add(mark["artwork"])
        if mark["pilot"] is True:
            pilots.append(it)
        state = it.get("state")
        if state == "operator_failed":
            _check(it.get("id") and it.get("pilot") is False and not it.get("sha256")
                   and it.get("failure") == "provider_failed")
            continue  # Retain both reservations, never repeat or release this product.
        if state == "operator_quarantined":
            _check(it.get("id") and it.get("pilot") is False and not it.get("reviewDrive")
                   and it.get("failure") == "invalid_media")
            continue
        if state == "operator_ambiguous":
            _check(not it.get("id") and it.get("pilot") is False and not it.get("sha256")
                   and not it.get("reviewDrive") and it.get("failure") == "ambiguous_submit")
            continue
        if not it.get("reviewDrive"):
            pending.append(job)
    _check(len(pending) <= 1 and len(pilots) == int(bool(rows)))
    return listings, artwork, pilots[0] if pilots else None, pending[0] if pending else None


def record_decline(db, tenant, a, intent, mark, retry_after):
    """Archive only a definitive no-job 402. Ambiguous POSTs stay reserved forever."""
    op.bridge._serialize_video_command_claim(db, tenant)
    cmd = db.scalar(select(Command).where(Command.tenant_id == tenant, Command.listing_key == a.listing,
        Command.command_id == intent["command"]).with_for_update().execution_options(populate_existing=True))
    job, current = op._locked(db, tenant, a)
    _check(cmd and current == intent and current["state"] == "operator_submitting" and not current.get("id")
           and cmd.details.get(op.MARK) == mark and mark["campaign"] == CAMPAIGN)
    details = dict(cmd.details)
    details.pop(op.MARK)
    now = int(time.time())
    audit = "jencaDeclinedForCreditV1"
    details[audit] = dict(last=intent, at=now, nextCheck=now + max(CREDIT_SECONDS, retry_after),
                          count=1 + (details.get(audit) or {}).get("count", 0))
    cmd.details = details
    receipts = dict(job.output_receipts)
    receipts[v.JOURNAL] = {key: value for key, value in receipts[v.JOURNAL].items() if key != op.RATIO}
    job.output_receipts = receipts
    from . import jenca_batch as batch
    # Persist the cooldown before committing the release of this confirmed decline.
    batch.report("waiting_for_credit", a.listing, wait=max(CREDIT_SECONDS, retry_after),
                 quote=mark["reserved"])
    db.commit()


def authorize(db, tenant, a, quote, job):
    # Called with the CAM video claim lock held, immediately before the durable reservation.
    grant(tenant)
    listings, artwork, pilot, pending = snapshot(db, tenant)
    _check(a.campaign == CAMPAIGN and a.listing != single.PILOT and a.listing not in listings
           and a.artwork not in artwork and pending is None and (pilot is None or rollout_ready(pilot))
           and type(quote) is int and quote > 0 and main_photo(db, tenant, job)[2] == a.main)
    # A replacement already checked the model against the intact history while
    # holding the ordinary claim lock. The original mark is now archived.
    if getattr(a, "retry_of", ""):
        _check(job.output_receipts[REFUND]["id"] == a.retry_of)
        model = a.model
    else:
        model = pick_model(db, tenant, listings, pilot)
    _check(model in (v.MODEL, BACKUP) and getattr(a, "model", v.MODEL) == model
           and (model != BACKUP or quote <= v.mcp.SERVER2_CAP))
    return {"pilot": pilot is None, "main": a.main, "reserved": quote,
            **({"model": BACKUP} if model == BACKUP else {})}


async def advance(db, tenant, auth):
    from . import jenca_batch as batch
    grant(tenant)
    if isinstance(db, Session):
        reconcile_muse_handoff(db, tenant)
    listings, artwork, pilot, pending = snapshot(db, tenant)
    if pending is not None:
        return await batch.finish(db, tenant, auth, pending)
    if pilot is not None and not rollout_ready(pilot):
        return batch.report("pilot_hold", pilot["listing"], job=pilot.get("id"), starts=len(listings),
                            issues=(pilot.get("visual") or {}).get("issues", []))
    _check(v.configured() and v.mode() == v.FIRST and op.bridge._continuous_gen_enabled()
           and op.bridge._video_aspect_phase() == "vertical_only")
    circuit = op.bridge.renderer_circuit(db, tenant)
    _check(not circuit["open"] and not circuit.get("probeRequired"))
    status = batch.previous()
    if batch.remaining(status, int(time.time())):
        return
    history = history_for(db, tenant, listings)
    model, wait, reason = route(pilot, history, int(time.time()))
    if model is None:
        last = max(history, key=_terminal_time)
        db.rollback()
        return batch.report("waiting_for_credit" if reason == "credit" else "provider_backoff",
                            last["listing"], job=last["id"], reason=reason, wait=wait)
    # One supervisor lock and one tenant reservation. No second probe while
    # an accepted, ambiguous or uncollected request is present in snapshot().
    if listings and pilot and pilot.get("id") == HELD_PILOT[1]:
        choice = refunded_candidate(db, tenant, listings)
        if choice:
            job, original = choice
            return await batch.start(db, tenant, auth, job, automatic=True, model=model, retry_of=original)
    # Skip previously attempted listings even if a later CAM reset replaced the job receipt.
    older = select(Command.listing_key).where(Command.tenant_id == tenant,
        Command.listing_key.is_not(None), Command.details[op.MARK]["campaign"].as_string().is_not(None))
    rows = db.scalars(select(Job).where(Job.tenant_id == tenant, Job.status == "pending",
        Job.listing_key.not_in(older),
        Job.source_state == "ready_for_muse", Job.attempts == 0, Job.listing_key != single.PILOT)
        .order_by(Job.picked_at, Job.listing_key)).all()
    for row in rows:
        if (row.listing_key in listings or row.artwork_sha256 in artwork or
                batch.opening_blocked(row.listing_key) or not batch.eligible(db, tenant, row, automatic=True)):
            continue
        return await batch.start(db, tenant, auth, row, automatic=True, model=model)
    batch.report("waiting_for_sources", starts=len(listings), candidates=len(rows))
