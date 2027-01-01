"""Wallet-funded single-take CAM video. Private Drive review, one reservation per product."""
from dataclasses import dataclass
from datetime import datetime
from hashlib import sha256
import time
from uuid import uuid4

from sqlalchemy import or_, select
from sqlalchemy.orm import Session

from app.modules.etsy_spy import picked_fleet
from app.modules.etsy_spy.imagegen_drive import read_design_from_drive
from app.modules.muse_bridge import jenca_control as control
from . import jenca_design_story as design_story, jenca_occasion as occasions, jenca_portrait as op, jenca_single as single
from .jenca_portrait import Job, Command, Photo, v, _check

CAMPAIGN = "cam-vertical-auto-v1"
APPROVAL = CAMPAIGN + ".json"
LEGACY_MOTION = design_story.LEGACY_MOTION
MOTION = design_story.MOTION
AUTO_MOTIONS = design_story.AUTO_MOTIONS
STORY_PROFILE = design_story.TREATMENT
CREDIT_SECONDS = 600
# December 23 owner amendment. Only this existing approved wallet and reviewed
# pilot can use this Jenca model. A new tenant or campaign retains its primary.
PRIMARY = v.mcp.VEO_LITE_8S
BACKUP = v.mcp.MUSE_2_8S
LEGACY_PRIMARY = v.MODEL
LEGACY_SERVER2 = v.mcp.SERVER2
LEGACY_BACKUP = "xai/grok-imagine-video"  # collect/refund only
SUBMIT_MODELS = (PRIMARY, BACKUP, LEGACY_PRIMARY, LEGACY_SERVER2)
MODELS = (*SUBMIT_MODELS, LEGACY_BACKUP, v.mcp.GROK_15_FULL)  # Keep archived Grok receipts readable.
AUTO_BOUNDS = (5.5, 15.5)
MODEL_SECONDS = 1800
BOTH_SECONDS = 3600
AMBIGUOUS_SUBMIT_SECONDS = 900
STALE_RENDER_SECONDS = 4 * 3600
FRAME = design_story.DEFAULT_FRAME
MAX_STORY_VARIANT = design_story.MAX_STORY_VARIANT


RETIRED_TRIAL_CAMPAIGNS = ("cam-picked-portrait-20261222",)
LEGACY_TRIAL_ARCHIVE = "jencaLegacyTrialArchiveV1"


@dataclass(frozen=True)
class AutoSource:
    mode: str
    pack: str
    placement: str
    main_remote: str
    main_sha: str
    main_asset_id: str
    source_remote: str
    source_sha: str
    source_kind: str
    garment_color: str = ""
    stock_renderer: str = ""


def _bundle_key(value: str, garment_code: str = "C1717") -> str:
    sku = str(garment_code or "C1717").strip().upper()
    return value if sku == "C1717" else f"{value}:{sku}"


def _base_listing_key(bundle_token: str) -> str:
    return str(bundle_token or "").split(":", 1)[0]


def _item_for_mark(job, mark_sku: str) -> dict:
    from . import jenca_batch as batch
    from app.modules.etsy_spy.garment_bundles import job_active_garment
    sku = str(mark_sku or "C1717").strip().upper()
    if job_active_garment(job) == sku:
        cur = batch.item(job)
        if cur:
            return cur
    bundles = (job.output_receipts or {}).get("garment_bundles") if job else None
    if isinstance(bundles, dict) and isinstance(bundles.get(sku), dict):
        archived = ((bundles[sku].get(v.JOURNAL) or {}).get(op.RATIO) or {})
        if isinstance(archived, dict) and archived:
            return archived
    return batch.item(job)


def plan(
    job,
    theme,
    *,
    tenant="",
    main_sha="",
    placement="front",
    source_kind="drive_slot4",
    garment_color="",
    stock_renderer="",
    story_variant=0,
    garment_code="C1717",
):
    return design_story.plan_for_job(
        job,
        theme,
        tenant=tenant,
        main_sha=main_sha,
        placement=placement,
        source_kind=source_kind,
        garment_color=garment_color,
        stock_renderer=stock_renderer,
        story_variant=story_variant,
        garment_code=garment_code,
    )


def pack_stock_renderer(db, tenant, listing, artwork, *, lock=False, garment_code="C1717") -> str:
    from app.modules.etsy_spy.garment_bundles import plan_entity_id
    sku = str(garment_code or "C1717").strip().upper()
    if sku not in ("C1717", "G180", "G185", "G500") or not isinstance(db, Session) or not (tenant and listing and artwork):
        return ""
    try:
        query = picked_fleet.rows(tenant).where(picked_fleet.Job.entity_id == plan_entity_id(listing, sku))
        if lock:
            query = query.with_for_update(read=True)
        plan_row = db.scalars(query.execution_options(populate_existing=True)).one_or_none()
    except Exception:
        return ""
    data = plan_row.payload_json if (plan_row and isinstance(plan_row.payload_json, dict)) else None
    if not data or data.get("design") != artwork:
        return ""
    stock = data.get("stock_main")
    return str(stock.get("renderer") or "") if isinstance(stock, dict) else ""



def grant(tenant):
    from . import jenca_batch as batch
    data = control.read_private(batch.folder().joinpath(APPROVAL))
    _check(bool(tenant) and data.get("enabled") is True and data.get("tenant") == tenant and data.get("campaign") == CAMPAIGN
           and data.get("scope") == "all_eligible_front_c1717" and data.get("model") in (v.MODEL, PRIMARY)
           and data.get("motion") in AUTO_MOTIONS and data.get("budget") == "available_wallet"
           and data.get("creditCheckSeconds") == CREDIT_SECONDS and data.get("pilotRequired") is True
           and data.get("delivery") == "private_drive_review" and data.get("recharge") is False)
    return data


def _master_extraction_bundle(db, tenant, listing, artwork=None):
    try:
        history = db.scalars(select(picked_fleet.Job).where(
            picked_fleet.Job.tenant_id == tenant,
            picked_fleet.Job.job_type == picked_fleet.EXTRACTION_JOB_TYPE,
            picked_fleet.Job.entity_type == "etsy_listing",
            picked_fleet.Job.entity_id == listing,
            picked_fleet.Job.cancellation_requested.is_(False),
        ).order_by(picked_fleet.Job.created_at.desc(), picked_fleet.Job.id.desc())).all()
    except Exception:
        return None
    master, why = picked_fleet.design(history)
    if not master or why != "ready" or master.get("placement") not in op.PLACEMENTS:
        return None
    art = str(master.get("design") or "")
    if not picked_fleet.SHA.fullmatch(art) or (artwork and art != artwork):
        return None
    payload = (history[0].payload_json or {}) if history else {}
    raw_asset = next(
        (
            a for a in (payload.get("design_assets") or [])
            if isinstance(a, dict)
            and a.get("id") == master["asset"]
            and a.get("output_sha256") == art
        ),
        None,
    )
    if not raw_asset or raw_asset.get("storage_provider") != "google_drive_managed":
        return None
    drive_id = str(raw_asset.get("drive_file_id") or "").strip()
    if not drive_id:
        return None
    cm = raw_asset.get("color_match") if isinstance(raw_asset.get("color_match"), dict) else {}
    rec_colors = cm.get("recommended") or cm.get("eligible_colors") or []
    g_color = str(rec_colors[0]).strip() if isinstance(rec_colors, list) and rec_colors else ""
    src_obj = payload.get("source") if isinstance(payload.get("source"), dict) else {}
    return master, drive_id, g_color, src_obj


def resolve_auto_source(db, tenant, listing, artwork, *, lock=False, garment_code: str | None = None) -> AutoSource | None:
    from app.modules.etsy_spy.garment_bundles import job_active_garment, picked_garments
    from app.modules.etsy_spy.sms_listing_idea_lifecycle import render_allowed
    from app.modules.muse_bridge import jenca_pack
    if not isinstance(db, Session) or not (tenant and listing and artwork):
        return None
    if not picked_fleet.SHA.fullmatch(str(artwork)):
        return None

    def _run(query):
        if lock:
            query = query.with_for_update(read=True)
        return db.scalars(query.execution_options(populate_existing=True))

    picked = _run(select(picked_fleet.Picked).where(
        picked_fleet.Picked.tenant_id == tenant,
        picked_fleet.Picked.listing_key == listing,
        render_allowed(tenant, picked_fleet.Picked.listing_key),
    )).one_or_none()
    if picked is None:
        return None

    garments = picked_garments(picked)
    existing_job = db.get(Job, (tenant, listing))
    if garment_code:
        sku = str(garment_code).strip().upper()
    else:
        sku = job_active_garment(existing_job, picked) if existing_job is not None else garments[0]
    gkw = {"garment_code": sku} if sku != "C1717" else {}

    # Tier 1: Complete 10-photo garment bundle pack.
    if jenca_pack.complete(db, tenant, listing, artwork, lock=lock, **gkw):
        rows = _run(select(Photo).where(
            Photo.tenant_id == tenant,
            Photo.listing_key == listing,
            Photo.slot.in_((1, 4)),
            Photo.design_sha256 == artwork,
            Photo.placement.in_(op.PLACEMENTS),
            Photo.garment_code == sku,
            picked_fleet.active_image(tenant),
        )).all()
        if (len(rows) == 2 and {r.slot for r in rows} == {1, 4}
                and rows[0].pack_id == rows[1].pack_id
                and rows[0].placement == rows[1].placement):
            s1 = next(r for r in rows if r.slot == 1)
            s4 = next(r for r in rows if r.slot == 4)
            if s4.output_sha256 != artwork:
                return AutoSource(
                    mode="c1717_pack" if sku == "C1717" else f"{sku.lower()}_pack",
                    pack=s4.pack_id,
                    placement=s4.placement,
                    main_remote=s1.drive_file_id,
                    main_sha=s1.output_sha256,
                    main_asset_id=f"{s4.pack_id}:listing-01:original",
                    source_remote=s4.drive_file_id,
                    source_sha=s4.output_sha256,
                    source_kind="drive_slot4",
                    stock_renderer=pack_stock_renderer(db, tenant, listing, artwork, lock=lock, **gkw),
                )

    # Do not fall through to an incomplete pack or artwork-only render after
    # the production admission check rejected the ten views or print receipt.
    if tenant == picked_fleet.neck.TENANT:
        return None
    # Sequential multi-garment bundles and non-C1717 SKUs strictly require 10/10 listing images first.
    if sku != "C1717" or garments != ["C1717"]:
        return None

    # Tier 2: Partial C1717 pack when 10-image fleet generation is paused.
    plan_row = _run(picked_fleet.rows(tenant).where(picked_fleet.Job.entity_id == listing)).one_or_none()
    plan_data = plan_row.payload_json if (plan_row and isinstance(plan_row.payload_json, dict)) else None
    if (
        (plan_data and isinstance(plan_data.get("renewal"), dict))
        or (
            existing_job is not None
            and isinstance(existing_job.output_receipts, dict)
            and existing_job.output_receipts.get("requireV2PackForVideo") is True
        )
    ):
        return None
    slot1_candidate = None
    if (plan_data
            and plan_data.get("design") == artwork
            and isinstance(plan_data.get("pack"), str)
            and plan_data["pack"]
            and plan_data.get("picked_at") == picked_fleet.when(picked.picked_at).isoformat()):
        pack_id = plan_data["pack"]
        saved_photos = _run(select(Photo).where(
            Photo.tenant_id == tenant,
            Photo.listing_key == listing,
            Photo.pack_id == pack_id,
            Photo.design_sha256 == artwork,
            Photo.garment_code == "C1717",
            Photo.placement.in_(op.PLACEMENTS),
            Photo.slot.in_((1, 4)),
            picked_fleet.active_image(tenant),
        )).all()
        valid_photos = [
            p for p in saved_photos
            if p.drive_file_id
            and p.drive_file_id != p.drive_thumbnail_id
            and picked_fleet.SHA.fullmatch(p.output_sha256 or "")
        ]
        by_slot = {p.slot: p for p in valid_photos}
        if (1 in by_slot and 4 in by_slot
                and by_slot[1].placement == by_slot[4].placement
                and by_slot[4].output_sha256 != artwork):
            s1, s4 = by_slot[1], by_slot[4]
            stock_obj = plan_data.get("stock_main") if isinstance(plan_data.get("stock_main"), dict) else {}
            return AutoSource(
                mode="c1717_partial",
                pack=pack_id,
                placement=s4.placement,
                main_remote=s1.drive_file_id,
                main_sha=s1.output_sha256,
                main_asset_id=f"{pack_id}:listing-01:original",
                source_remote=s4.drive_file_id,
                source_sha=s4.output_sha256,
                source_kind="drive_slot4",
                stock_renderer=str(stock_obj.get("renderer") or ""),
            )
        if 1 in by_slot and by_slot[1].output_sha256 != artwork:
            slot1_candidate = by_slot[1]

    # Tier 3: Direct verified extracted master design PNG on Google Drive (+ slot 1 or verified Etsy garment source).
    ext_info = _master_extraction_bundle(db, tenant, listing, artwork)
    if ext_info is None:
        return None
    master, drive_id, g_color, src_obj = ext_info
    main_asset_id = f"{master["job"]}:{master["asset"]}:original"
    if slot1_candidate is not None and slot1_candidate.placement == master["placement"]:
        stock_obj = (plan_data or {}).get("stock_main") if isinstance((plan_data or {}).get("stock_main"), dict) else {}
        return AutoSource(
            mode="c1717_partial",
            pack=slot1_candidate.pack_id,
            placement=slot1_candidate.placement,
            main_remote=drive_id,
            main_sha=artwork,
            main_asset_id=main_asset_id,
            source_remote=slot1_candidate.drive_file_id,
            source_sha=slot1_candidate.output_sha256,
            source_kind="drive_slot1",
            garment_color=g_color,
            stock_renderer=str(stock_obj.get("renderer") or ""),
        )
    src_sha = str(master.get("source") or "")
    if (src_obj.get("type") == "etsy_cdn"
            and picked_fleet.SHA.fullmatch(src_sha)
            and src_sha != artwork):
        from app.modules.etsy_spy.service import verified_image_url
        url = verified_image_url(src_obj.get("url"))
        if url:
            return AutoSource(
                mode="master_design",
                pack=f"master-{master["job"]}",
                placement=master["placement"],
                main_remote=drive_id,
                main_sha=artwork,
                main_asset_id=main_asset_id,
                source_remote=url,
                source_sha=src_sha,
                source_kind="etsy_cdn",
                garment_color=g_color,
            )
    return None


def has_auto_source(db, tenant, job) -> bool:
    from app.modules.etsy_spy.garment_bundles import job_active_garment
    sku = job_active_garment(job)
    gkw = {"garment_code": sku} if sku != "C1717" else {}
    return bool(
        job
        and getattr(job, "artwork_sha256", None)
        and resolve_auto_source(db, tenant, job.listing_key, job.artwork_sha256, **gkw) is not None
    )


def source_tier(db, tenant, job) -> int:
    from app.modules.etsy_spy.garment_bundles import job_active_garment
    if not job or not getattr(job, "artwork_sha256", None):
        return 9
    sku = job_active_garment(job)
    gkw = {"garment_code": sku} if sku != "C1717" else {}
    bundle = resolve_auto_source(db, tenant, job.listing_key, job.artwork_sha256, **gkw)
    mode = bundle.mode if bundle else ""
    if mode.endswith("_pack"):
        return 0
    return {"c1717_partial": 1, "master_design": 2}.get(mode, 9)


def source_matches_intent(db, tenant, job, approval) -> bool:
    if not job or getattr(job, "artwork_sha256", None) != approval.artwork:
        return False
    sku = getattr(approval, "garment_code", "C1717") or "C1717"
    gkw = {"garment_code": sku} if sku != "C1717" else {}
    bundle = resolve_auto_source(db, tenant, job.listing_key, approval.artwork, **gkw)
    if bundle is not None and bundle.source_sha == approval.source and bundle.main_sha == approval.main:
        return True
    if sku == "C1717":
        ext_info = _master_extraction_bundle(db, tenant, job.listing_key, approval.artwork)
        if ext_info is not None:
            master = ext_info[0]
            if master.get("source") == approval.source and approval.main == approval.artwork:
                return True
    return False


def main_photo(db, tenant, job):
    from app.modules.etsy_spy.garment_bundles import job_active_garment
    from . import jenca_batch as batch
    sku = job_active_garment(job)
    gkw = {"garment_code": sku} if sku != "C1717" else {}
    src = batch.source(db, tenant, job, automatic=True)
    if src is not None:
        pack = src[0]
        photo = db.scalars(select(Photo).where(
            Photo.tenant_id == tenant,
            Photo.listing_key == job.listing_key,
            Photo.design_sha256 == job.artwork_sha256,
            Photo.garment_code == sku,
            Photo.placement.in_(op.PLACEMENTS),
            Photo.slot == 1,
            Photo.pack_id == pack,
            picked_fleet.active_image(tenant),
        )).one_or_none()
        if photo is not None and src[2] != photo.output_sha256:
            return pack, photo.drive_file_id, photo.output_sha256
    bundle = resolve_auto_source(db, tenant, job.listing_key, job.artwork_sha256, **gkw)
    _check(bundle is not None)
    return bundle.main_asset_id, bundle.main_remote, bundle.main_sha


def placement_for(db, tenant, job, pack=None):
    from app.modules.etsy_spy.garment_bundles import job_active_garment
    if not isinstance(db, Session) or not tenant or not job:
        return "front"
    sku = job_active_garment(job)
    gkw = {"garment_code": sku} if sku != "C1717" else {}
    stmt = select(Photo.placement).where(
        Photo.tenant_id == tenant,
        Photo.listing_key == job.listing_key,
        Photo.design_sha256 == job.artwork_sha256,
        Photo.garment_code == sku,
        Photo.placement.in_(op.PLACEMENTS),
        Photo.slot == 4,
        picked_fleet.active_image(tenant),
    )
    if pack is not None:
        stmt = stmt.where(Photo.pack_id == pack)
    found = db.scalar(stmt.limit(1))
    if found in op.PLACEMENTS:
        return found
    bundle = resolve_auto_source(db, tenant, job.listing_key, getattr(job, "artwork_sha256", ""), **gkw)
    return bundle.placement if (bundle and bundle.placement in op.PLACEMENTS) else "front"


def ensure_story(
    db,
    settings,
    tenant,
    job,
    *,
    main_bytes,
    main_sha,
    source_bytes,
    placement="front",
    source_kind="drive_slot4",
    garment_code="C1717",
):
    return design_story.ensure_design_story(
        db,
        settings,
        tenant,
        job,
        main_bytes=main_bytes,
        main_sha=main_sha,
        source_bytes=source_bytes,
        placement=placement,
        source_kind=source_kind,
        garment_code=garment_code,
    )


def auto_phase_ready(db, tenant, job, cmd):
    from app.modules.etsy_spy.sms_listing_idea_lifecycle import render_blocked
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
    return has_auto_source(db, tenant, job)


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

    # 2b. Archive retired pre-auto Dec-22 trial reservations that never uploaded a Drive video.
    retired_cmds = db.scalars(select(Command).where(
        Command.tenant_id == tenant,
        Command.details[op.MARK]["campaign"].as_string().in_(RETIRED_TRIAL_CAMPAIGNS),
    )).all()
    for rc_cmd in retired_cmds:
        lk = rc_cmd.listing_key
        if not lk or lk == single.PILOT:
            continue
        j = db.get(Job, (tenant, lk))
        if j is not None:
            jrec = dict(j.output_receipts or {})
            if b._verified_video_ratios(j) or jrec.get("drive_uploads") or jrec.get("videos"):
                continue
            jentry = ((jrec.get(v.JOURNAL) or {}).get(op.RATIO) or {})
            if jentry.get("reviewDrive") or (jentry and jentry.get("campaign") not in RETIRED_TRIAL_CAMPAIGNS):
                continue
            if jentry.get("state") not in (None, "operator_review", "operator_refused", "operator_failed"):
                continue
            if v.JOURNAL in jrec:
                old_j = dict(jrec.get(v.JOURNAL) or {})
                popped_entry = old_j.pop(op.RATIO, None)
                if old_j:
                    jrec[v.JOURNAL] = old_j
                else:
                    jrec.pop(v.JOURNAL, None)
                if popped_entry is not None:
                    arch_j = list(jrec.get(LEGACY_TRIAL_ARCHIVE) or [])[-9:]
                    arch_j.append({"at": now.isoformat(), "entry": popped_entry})
                    jrec[LEGACY_TRIAL_ARCHIVE] = arch_j
                    j.output_receipts = jrec
                    j.updated_at = now
        cdet = dict(rc_cmd.details or {})
        popped_mark = cdet.pop(op.MARK, None)
        if popped_mark is not None:
            arch_c = list(cdet.get(LEGACY_TRIAL_ARCHIVE) or [])[-9:]
            arch_c.append({"at": now.isoformat(), "mark": popped_mark})
            cdet[LEGACY_TRIAL_ARCHIVE] = arch_c
            rc_cmd.details = cdet
            rc_cmd.updated_at = now
            handoff_listings.add(lk)

    # 3. Transfer all completed 10-photo, partial C1717, and verified direct-design Picked listings over to Jenca.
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
    from collections import defaultdict as _dd
    from app.modules.etsy_spy.garment_bundles import (
        active_bundle_garment,
        bundle_overrides,
        garment_has_verified_vertical_video,
        job_active_garment,
        parse_plan_entity_id,
        picked_garments,
    )
    try:
        snap_picked, snap_ext, snap_gallery, _, snap_gone = picked_fleet.snapshot(db, tenant)
        snap_titles = picked_fleet.catalog_titles(db, tenant, set(snap_picked) - snap_gone) if snap_picked else {}
    except Exception:
        snap_picked, snap_ext, snap_gallery, snap_gone, snap_titles = {}, {}, {}, set(), {}

    active_sku_by_listing: dict[str, str] = {}
    for lk, prow in snap_picked.items():
        if lk in snap_gone:
            continue
        gs = picked_garments(prow)
        if len(gs) == 1:
            active_sku_by_listing[lk] = gs[0]
        else:
            slots_by_sku = _dd(set)
            for img in snap_gallery.get(lk, ()):
                if isinstance(img.slot, int) and 1 <= img.slot <= 10:
                    slots_by_sku[img.garment_code].add(img.slot)
            mjob = db.get(Job, (tenant, lk))
            master_row, master_why = picked_fleet.design(snap_ext.get(lk, []))
            exp_art = (
                str(master_row.get("design") or "")
                if isinstance(master_row, dict) and master_why == "ready"
                else None
            ) or getattr(mjob, "artwork_sha256", None)
            active_sku_by_listing[lk] = active_bundle_garment(
                prow,
                image_slots_by_sku=slots_by_sku,
                muse_job=mjob,
                expected_artwork_sha=exp_art,
            )

    candidate_targets: dict[str, tuple[str, str, str, str]] = {}
    completed_plans = db.scalars(picked_fleet.rows(tenant).where(
        picked_fleet.Job.payload_json["state"].as_string() == "complete",
    )).all()
    for plan_row in completed_plans:
        listing, plan_sku = parse_plan_entity_id(plan_row.entity_id)
        expected_sku = active_sku_by_listing.get(listing, "C1717")
        if plan_sku != expected_sku:
            continue
        plan_data = plan_row.payload_json if isinstance(plan_row.payload_json, dict) else {}
        art = str(plan_data.get("design") or "")
        gkw = {"garment_code": plan_sku} if plan_sku != "C1717" else {}
        if (listing == single.PILOT
                or not b.LISTING_ID.fullmatch(listing or "")
                or not b.HEX64.fullmatch(art)
                or not jenca_pack.complete(db, tenant, listing, art, **gkw)):
            continue
        src_job, src_asset = plan_data.get("job"), plan_data.get("asset")
        c_path = (
            f"/api/v1/etsy-spy/image-agents/designs/{src_job}/{src_asset}/original"
            if isinstance(src_job, str) and isinstance(src_asset, str)
            else ""
        )
        candidate_targets[listing] = (art, str(plan_data.get("title") or "").strip(), c_path, plan_sku)

    for listing in sorted(snap_picked):
        if listing in candidate_targets or listing in snap_gone or listing == single.PILOT:
            continue
        if not b.LISTING_ID.fullmatch(listing or ""):
            continue
        target_sku = active_sku_by_listing.get(listing, "C1717")
        master, why = picked_fleet.design(snap_ext.get(listing, []))
        if not master or why != "ready":
            continue
        art = str(master.get("design") or "")
        gkw = {"garment_code": target_sku} if target_sku != "C1717" else {}
        if not b.HEX64.fullmatch(art) or resolve_auto_source(db, tenant, listing, art, **gkw) is None:
            continue
        c_path = f"/api/v1/etsy-spy/image-agents/designs/{master["job"]}/{master["asset"]}/original"
        candidate_targets[listing] = (art, str(snap_titles.get(listing) or "").strip(), c_path, target_sku)

    for listing, (art, plan_title, candidate_path, target_sku) in candidate_targets.items():
        prow = snap_picked.get(listing) or db.get(picked_fleet.Picked, (tenant, listing))
        if prow is not None and target_sku in bundle_overrides(prow):
            continue
        all_cmds = db.scalars(select(Command).where(
            Command.tenant_id == tenant,
            Command.listing_key == listing,
        ).order_by(Command.created_at.desc(), Command.command_id.desc())).all()
        sku_cmds = [
            c for c in all_cmds
            if (((c.details or {}).get(op.MARK) or (c.details or {}).get(REFUND) or (c.details or {})).get("garmentCode") or "C1717") == target_sku
        ]
        if any((c.details or {}).get(op.MARK) or (c.details or {}).get(REFUND) for c in sku_cmds):
            continue
        job = db.get(Job, (tenant, listing))
        changed = False
        if job is not None:
            rec = dict(job.output_receipts or {})
            prev_sku = job_active_garment(job)
            if prev_sku != target_sku:
                # Never rotate away from an uncollected paid submission on prev_sku
                prev_journal = ((rec.get(v.JOURNAL) or {}).get(op.RATIO) or {})
                if prev_journal.get("state") in ("operator_submitting", "operator_accepted") and not prev_journal.get("reviewDrive"):
                    continue
                if garment_has_verified_vertical_video(job, target_sku, expected_artwork_sha=art):
                    continue
                gb = dict(rec.get("garment_bundles") or {})
                prev_arch = dict(gb.get(prev_sku) or {})
                for akey in ("drive_uploads", "videos", v.JOURNAL, REFUND, REFUND_HISTORY, "independentVideoReviewV33"):
                    if rec.get(akey):
                        if akey == "drive_uploads" and isinstance(prev_arch.get("drive_uploads"), dict):
                            prev_arch["drive_uploads"] = {**prev_arch["drive_uploads"], **rec["drive_uploads"]}
                        else:
                            prev_arch[akey] = rec[akey]
                if prev_arch:
                    if job.artwork_sha256:
                        prev_arch.setdefault("artworkSha256", job.artwork_sha256)
                    gb[prev_sku] = prev_arch
                for rkey in ("drive_uploads", "videos", v.JOURNAL, REFUND, REFUND_HISTORY, "independentVideoReviewV33", "videoRegeneration", "story_contract_v33", "story_action_v1", "hero_sources"):
                    rec.pop(rkey, None)
                if gb:
                    rec["garment_bundles"] = gb
                rec["activeGarment"] = target_sku
                job.output_receipts = rec
                changed = True
            else:
                if (b._verified_video_ratios(job) or rec.get("drive_uploads") or rec.get("videos")
                        or rec.get(v.JOURNAL) or rec.get(REFUND) or b.skips.park_active(job)):
                    continue
                if target_sku != "C1717" and rec.get("activeGarment") != target_sku:
                    rec["activeGarment"] = target_sku
                    job.output_receipts = rec
                    changed = True
        else:
            picked = prow
            if picked is None:
                continue
            raw_title = plan_title
            if len(raw_title) < 5:
                raw_title = f"{target_sku} Listing {listing}"
            init_rec = {"activeGarment": target_sku} if target_sku != "C1717" else {}
            job = Job(
                tenant_id=tenant,
                listing_key=listing,
                picked_at=picked.picked_at,
                title=raw_title[:700],
                artwork_sha256=art,
                source_state="ready_for_muse",
                status="pending",
                attempts=0,
                output_receipts=init_rec,
                created_at=now,
                updated_at=now,
            )
            db.add(job)
            db.flush()
            rec = dict(init_rec)
            changed = True

        valid_path = candidate_path if b.ARTWORK_PATH.fullmatch(candidate_path) else (job.artwork_asset_path or "")
        removed = {}
        for k in clear_keys:
            if rec.get(k) is not None:
                removed[k] = rec.pop(k)
        pin = rec.get("story_contract_v33")
        if pin is not None and not (
            b._story_lite_pin(pin)
            and pin.get("artworkSha256") == art
            and (pin.get("garmentSku") or "C1717") == target_sku
        ):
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
            (
                c for c in open_cmds
                if c.action == "create_video"
                and c.phase == "create_video"
                and not (c.details or {}).get(op.MARK)
                and not (c.details or {}).get(REFUND)
            ),
            None,
        )
        for extra_cmd in open_cmds:
            if extra_cmd is open_video:
                continue
            extra_cmd.status = "receipt_submitted" if (extra_cmd.details or {}).get(op.MARK) else "failed"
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
            expected_cmd_sku = d.get("garmentCode") or "C1717"
            cmd_dirty = (
                open_video.status != "pending"
                or open_video.attempts != 0
                or open_video.artwork_sha256 != art
                or open_video.lease_hash is not None
                or open_video.lease_expires_at is not None
                or open_video.finished_at is not None
                or d.get("requiredVideoAspectRatios") != [op.RATIO]
                or expected_cmd_sku != target_sku
                or any(k in d for k in cmd_clear_keys)
            )
            if cmd_dirty:
                for k in cmd_clear_keys:
                    d.pop(k, None)
                d["requiredVideoAspectRatios"] = [op.RATIO]
                if target_sku != "C1717":
                    d["garmentCode"] = target_sku
                else:
                    d.pop("garmentCode", None)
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
            req_tag = f"{listing}:{target_sku}" if target_sku != "C1717" else listing
            db.add(Command(
                tenant_id=tenant,
                command_id=cid,
                listing_key=listing,
                action="create_video",
                phase="create_video",
                request_id=f"jenca-handoff:{req_tag}:{art[:16]}:{cid[:8]}",
                artwork_sha256=art,
                status="pending",
                attempts=0,
                details={
                    "requiredVideoAspectRatios": [op.RATIO],
                    "museHandoffV1": True,
                    **({"garmentCode": target_sku} if target_sku != "C1717" else {}),
                },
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
    pack_or_asset, remote, digest = ref
    asset_id = (
        pack_or_asset
        if isinstance(pack_or_asset, str) and pack_or_asset.endswith(":original")
        else f"{pack_or_asset}:listing-01:original"
    )
    data = await read_design_from_drive(tenant_id=tenant, asset_id=asset_id,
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
        and (it.get("direction") or {}).get("motion") in AUTO_MOTIONS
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
    from app.modules.etsy_spy.garment_bundles import job_active_garment, video_folder_name
    if not job or not getattr(job, "artwork_sha256", None):
        return False
    video = entry.get("sha256")
    file = entry.get("reviewDrive") or {}
    visual = entry.get("visual") or {}
    if _superseded_visual(visual):
        return False
    sku = str(entry.get("garmentCode") or file.get("garmentCode") or job_active_garment(job) or "C1717").strip().upper()
    vfolder = video_folder_name(sku)
    expected_folder = f"listing_{job.listing_key}/design_{job.artwork_sha256[:16]}_front/{vfolder}"
    return bool(
        entry.get("campaign") == CAMPAIGN
        and entry.get("state") == "operator_review"
        and entry.get("id")
        and entry.get("listing") == job.listing_key
        and entry.get("artwork") == job.artwork_sha256
        and entry.get("model") in MODELS
        and (entry.get("direction") or {}).get("motion") in AUTO_MOTIONS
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


def stored_upload_entry(saved, *, motion=MOTION, campaign=CAMPAIGN, garment_code="C1717"):
    sku = str(garment_code or saved.get("garmentCode") or "C1717").strip().upper()
    allowed_motions = (*AUTO_MOTIONS, single.MOTION)
    return {
        **saved,
        **({"garmentCode": sku} if sku != "C1717" else {}),
        "storyVersion": op.bridge.STORY_VERSION,
        "storyOutputContract": op.bridge.LITE_OUTPUT,
        "storySourceContract": op.bridge.LITE_SOURCE,
        "creativePolicy": op.bridge.LITE_POLICY,
        "storyQaStatus": "pending_review",
        "characterQaStatus": "pending_review",
        "sourcePlacementQa": "not_required",
        "sourceVisualContentIndependentlyVerified": True,
        "garmentSkuContract": sku,
        "garmentPolicyVersion": op.bridge.GARMENT_POLICY_VERSION if sku == "C1717" else f"CAM_VIDEO_{sku}_GARMENT_LOCK_V1",
        "garmentQaStatus": "pending_independent_visual_review",
        "motionPromptVersion": motion if motion in allowed_motions else MOTION,
        "motionVersionSource": campaign,
    }


def _apply_verified_upload(receipts, entry, *, garment_code="", artwork_sha=""):
    uploads = dict(receipts.get("drive_uploads") or {})
    existing = uploads.get(op.RATIO)
    if isinstance(existing, dict) and existing.get("storageVerified") is True:
        return False
    sku = str(
        garment_code
        or entry.get("garmentCode")
        or (entry.get("reviewDrive") or {}).get("garmentCode")
        or receipts.get("activeGarment")
        or "C1717"
    ).strip().upper()
    entry_motion = ((entry.get("direction") or {}).get("motion") or MOTION)
    entry_campaign = entry.get("campaign") or CAMPAIGN
    stored_entry = stored_upload_entry(entry["reviewDrive"], motion=entry_motion, campaign=entry_campaign, garment_code=sku)
    uploads[op.RATIO] = stored_entry
    receipts["drive_uploads"] = uploads
    if sku != "C1717" or isinstance(receipts.get("garment_bundles"), dict):
        gb = dict(receipts.get("garment_bundles") or {})
        b_rec = dict(gb.get(sku) or {})
        b_uploads = dict(b_rec.get("drive_uploads") or {})
        b_uploads[op.RATIO] = stored_entry
        b_rec["drive_uploads"] = b_uploads
        art_val = artwork_sha or entry.get("artwork")
        if art_val:
            b_rec["artworkSha256"] = art_val
        if isinstance(receipts.get(v.JOURNAL), dict):
            b_rec[v.JOURNAL] = dict(receipts[v.JOURNAL])
        gb[sku] = b_rec
        receipts["garment_bundles"] = gb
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


def reconcile_existing_drive_video(db, tenant, listing_key, artwork_sha256, saved, *, garment_code="C1717"):
    if not isinstance(db, Session) or not isinstance(saved, dict) or saved.get("storageVerified") is not True:
        return False
    op.bridge._serialize_video_command_claim(db, tenant)
    job = db.scalar(
        select(Job)
        .where(Job.tenant_id == tenant, Job.listing_key == listing_key)
        .with_for_update()
        .execution_options(populate_existing=True)
    )
    if job is None or job.artwork_sha256 != artwork_sha256:
        return False
    now = op.bridge._utc()
    receipts = dict(job.output_receipts or {})
    sku = str(garment_code or saved.get("garmentCode") or receipts.get("activeGarment") or "C1717").strip().upper()
    synthetic_entry = {
        "campaign": CAMPAIGN,
        "artwork": artwork_sha256,
        **({"garmentCode": sku} if sku != "C1717" else {}),
        "direction": {"motion": MOTION},
        "reviewDrive": saved,
    }
    changed = _apply_verified_upload(receipts, synthetic_entry, garment_code=sku, artwork_sha=artwork_sha256)
    if changed:
        job.output_receipts = receipts
        job.updated_at = now
    closed = _close_video_command(db, tenant, listing_key, {}, job, now)
    if changed or closed:
        db.commit()
    else:
        db.rollback()
    return bool(changed or closed or ((receipts.get("drive_uploads") or {}).get(op.RATIO) or {}).get("storageVerified") is True)


def attach_finished(db, tenant, a, expected, *, visual, review_drive):
    job, item = op._locked(db, tenant, a)
    _check(item == expected)
    now = op.bridge._utc()
    updated = {**item, "visual": visual, "reviewDrive": review_drive}
    receipts = dict(job.output_receipts or {})
    receipts[v.JOURNAL] = {**receipts.get(v.JOURNAL, {}), op.RATIO: updated}
    can_publish = publishable(updated, job)
    if can_publish and _apply_verified_upload(receipts, updated, garment_code=getattr(a, "garment_code", "C1717"), artwork_sha=job.artwork_sha256):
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

    # Also promote single.PILOT (4634935374) if its singleTakePilotV1 reviewDrive is verified on Drive
    # while leaving jencaVideoV1 and Command.details[op.MARK] intact for jenca_batch.step().
    pilot_job = db.scalar(select(Job).where(
        Job.tenant_id == tenant,
        Job.listing_key == single.PILOT,
    ).with_for_update().execution_options(populate_existing=True))
    if pilot_job is not None and pilot_job.artwork_sha256:
        parent = batch.item(pilot_job)
        retake = parent.get(single.KEY) if isinstance(parent, dict) else None
        rfile = (retake.get("reviewDrive") or {}) if isinstance(retake, dict) else {}
        expected_pilot_folder = f"listing_{pilot_job.listing_key}{chr(47)}design_{pilot_job.artwork_sha256[:16]}_front{chr(47)}video_ugc"
        if (isinstance(retake, dict)
                and retake.get("state") == "operator_review"
                and retake.get("sha256")
                and retake.get("sha256") == rfile.get("sha256")
                and rfile.get("storageVerified") is True
                and rfile.get("drive_file_id")
                and rfile.get("relativeFolder") == expected_pilot_folder
                and not _superseded_visual(retake.get("visual"))):
            now = op.bridge._utc()
            receipts = dict(pilot_job.output_receipts or {})
            u_changed = _apply_verified_upload(receipts, retake)
            if u_changed:
                pilot_job.output_receipts = receipts
                pilot_job.updated_at = now
            c_closed = _close_video_command(db, tenant, pilot_job.listing_key, parent, pilot_job, now)
            if u_changed or c_closed:
                db.commit()
                promoted.append(pilot_job.listing_key)
            else:
                db.rollback()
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
            or_(
                Job.output_receipts[v.JOURNAL][op.RATIO]["campaign"].as_string() == CAMPAIGN,
                Job.listing_key == single.PILOT,
            ),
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
        rec_obj = row.output_receipts or {}
        upload_targets = []
        top_up = (rec_obj.get("drive_uploads") or {}).get(op.RATIO)
        if isinstance(top_up, dict) and top_up.get("storageVerified") is True:
            top_sku = str(top_up.get("garmentCode") or rec_obj.get("activeGarment") or "C1717").strip().upper()
            upload_targets.append((top_sku, top_up))
        gb = rec_obj.get("garment_bundles")
        if isinstance(gb, dict):
            seen_ids = {u.get("drive_file_id") for _, u in upload_targets}
            for b_sku, b_data in gb.items():
                if not isinstance(b_data, dict):
                    continue
                b_up = (b_data.get("drive_uploads") or {}).get(op.RATIO)
                if isinstance(b_up, dict) and b_up.get("storageVerified") is True and b_up.get("drive_file_id") not in seen_ids:
                    upload_targets.append((str(b_sku).strip().upper(), b_up))
                    seen_ids.add(b_up.get("drive_file_id"))
        for u_sku, upload in upload_targets:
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
                asset_id = video_asset_id(
                    row.listing_key, row.artwork_sha256, "vertical", upload.get("storageRevision"),
                    **({"garment_code": u_sku} if u_sku != "C1717" else {}),
                )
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
    primary = PRIMARY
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
            if model in strikes:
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
        if model not in strikes:
            if model == LEGACY_BACKUP and primary in down and strikes[primary] >= 2 and BACKUP not in down:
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
    allowed = {_base_listing_key(x) for x in listings}
    history = []
    for entry in (Job.output_receipts[v.JOURNAL][op.RATIO], Job.output_receipts[REFUND]):
        rows = db.execute(select(Job.listing_key, entry).where(
            Job.tenant_id == tenant,
            entry["campaign"].as_string() == CAMPAIGN,
            entry["model"].as_string().in_(MODELS),
        )).all()
        history.extend(item for key, item in rows if key in allowed and isinstance(item, dict))
    hist_rows = db.execute(select(Job.listing_key, Job.output_receipts[REFUND_HISTORY]).where(
        Job.tenant_id == tenant,
        Job.output_receipts[REFUND_HISTORY].as_string().is_not(None),
    )).all()
    for key, items in hist_rows:
        if key in allowed and isinstance(items, list):
            for it in items:
                if isinstance(it, dict) and it.get("campaign") == CAMPAIGN and it.get("model") in MODELS:
                    history.append(it)
    return history


def pick_model(db, tenant, listings, pilot):
    return route(pilot, history_for(db, tenant, listings), int(time.time()))[0]


REFUND = "jencaRefundedAttemptV1"
REFUND_HISTORY = "jencaRefundedAttemptsHistoryV1"
MAX_REFUND_RETRIES = 4


def _prior_refunds(container) -> list[dict]:
    if not isinstance(container, dict):
        return []
    items = [r for r in (container.get(REFUND_HISTORY) or []) if isinstance(r, dict)]
    latest = container.get(REFUND)
    if isinstance(latest, dict):
        lid = latest.get("id")
        if not lid or all(r.get("id") != lid for r in items):
            items.append(latest)
    return items


def refund_story_variant(job, artwork: str = "", *, retry_of: str = "") -> int:
    if not retry_of:
        return 0
    receipts = getattr(job, "output_receipts", None) if job is not None else None
    prior = [
        r for r in _prior_refunds(receipts)
        if not artwork or not r.get("artwork") or r.get("artwork") == artwork
    ]
    return min(MAX_STORY_VARIANT, len(prior) + 1)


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
    receipts, details = job.output_receipts or {}, cmd.details or {}
    mark = details.get(op.MARK) or {}
    prior_job = _prior_refunds(receipts)
    prior_cmd = _prior_refunds(details)
    _check(original and old.get("id") == original and old.get("state") == "operator_failed"
           and old.get("failure") == "provider_failed" and old.get("pilot") is False
           and old.get("campaign") == CAMPAIGN and old.get("model") in MODELS
           and old.get("failureKind") in (None, "unknown", "refunded")
           and old.get("command") == cmd.command_id and old.get("listing") == job.listing_key
           and old.get("artwork") == job.artwork_sha256 and not old.get("sha256")
           and not old.get("reviewDrive") and set(receipts[v.JOURNAL]) == {op.RATIO}
           and mark.get("campaign") == CAMPAIGN and all(old.get(k) == val for k,val in mark.items())
           and len(prior_job) < MAX_REFUND_RETRIES and len(prior_cmd) < MAX_REFUND_RETRIES
           and all(r.get("id") != original for r in prior_job)
           and all(r.get("id") != original for r in prior_cmd))
    new_job_rec = {
        **{k: val for k, val in receipts.items() if k != v.JOURNAL},
        REFUND: dict(old, failureKind="refunded"),
    }
    if prior_job:
        new_job_rec[REFUND_HISTORY] = prior_job
    new_cmd_det = {
        **{k: val for k, val in details.items() if k != op.MARK},
        REFUND: dict(mark, id=original, failureKind="refunded"),
    }
    if prior_cmd:
        new_cmd_det[REFUND_HISTORY] = prior_cmd
    job.output_receipts = new_job_rec
    cmd.details = new_cmd_det


def preview_refund(db, tenant, job, old):
    from . import jenca_batch as batch
    cmd = db.get(Command, (tenant, old["command"]))
    if not cmd or cmd.listing_key != job.listing_key or len(_prior_refunds(cmd.details)) >= MAX_REFUND_RETRIES:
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
    from app.modules.etsy_spy.garment_bundles import job_active_garment
    allowed = set(listings)
    from . import jenca_batch as batch
    journal = Job.output_receipts[v.JOURNAL][op.RATIO]
    rows = db.scalars(select(Job).where(Job.tenant_id == tenant,
        Job.status == "pending", Job.source_state == "ready_for_muse", Job.attempts == 0,
        journal["campaign"].as_string() == CAMPAIGN, journal["state"].as_string() == "operator_failed"
        ).order_by(journal["at"].as_string())).all()
    for job in rows:
        sku = job_active_garment(job)
        if _bundle_key(job.listing_key, sku) not in allowed and job.listing_key not in allowed:
            continue
        old = batch.item(job)
        gkw = {"garment_code": sku} if sku != "C1717" else {}
        if (len(_prior_refunds(job.output_receipts)) >= MAX_REFUND_RETRIES
                or old.get("failureKind") not in (None, "unknown", "refunded")
                or batch.opening_blocked(job.listing_key, job.artwork_sha256, **gkw) or not preview_refund(db, tenant, job, old)):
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
    rows = db.execute(select(Command.details[op.MARK], Job).outerjoin(Job,
        (Job.tenant_id == Command.tenant_id) & (Job.listing_key == Command.listing_key)).where(
        Command.tenant_id == tenant, Command.details[op.MARK]["campaign"].as_string() == CAMPAIGN)
        .execution_options(populate_existing=True)).all()
    pilots, pending, listings, artwork = [], [], set(), set()
    for mark, job in rows:
        mark_sku = str(mark.get("garmentCode") or "C1717").strip().upper()
        b_listing = _bundle_key(mark["listing"], mark_sku)
        b_artwork = _bundle_key(mark["artwork"], mark_sku)
        _check(job and job.listing_key == mark["listing"] and b_listing not in listings)
        it = _item_for_mark(job, mark_sku)
        _check(it.get("campaign") == CAMPAIGN and (it.get("garmentCode") or "C1717") == mark_sku
               and all(it.get(k) == mark[k] for k in ("listing", "artwork", "hero", "pilot", "main", "reserved")))
        _check(it.get("model") == mark.get("model", v.MODEL)
               and it.get("model") in MODELS
               and (not mark["pilot"] or it["model"] in (v.MODEL, PRIMARY)))
        listings.add(b_listing)
        artwork.add(b_artwork)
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
    sku = str(getattr(a, "garment_code", "C1717") or "C1717").strip().upper()
    listings, artwork, pilot, pending = snapshot(db, tenant)
    _check(a.campaign == CAMPAIGN and a.listing != single.PILOT
           and _bundle_key(a.listing, sku) not in listings
           and _bundle_key(a.artwork, sku) not in artwork
           and pending is None and (pilot is None or rollout_ready(pilot))
           and type(quote) is int and quote > 0 and main_photo(db, tenant, job)[2] == a.main)
    # A replacement already checked the model against the intact history while
    # holding the ordinary claim lock. The original mark is now archived.
    if getattr(a, "retry_of", ""):
        _check(job.output_receipts[REFUND]["id"] == a.retry_of)
        model = a.model
    else:
        model = pick_model(db, tenant, listings, pilot)
    _check(model in SUBMIT_MODELS and getattr(a, "model", v.MODEL) == model
           and (model not in v.mcp.EXTENDED_SPECS or quote <= v.mcp.EXTENDED_SPECS[model][0]))
    return {"pilot": pilot is None, "main": a.main, "reserved": quote,
            **({"model": model} if model != v.MODEL else {}),
            **({"garmentCode": sku} if sku != "C1717" else {})}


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
    from app.modules.etsy_spy.garment_bundles import job_active_garment
    # Skip previously attempted (listing, garment) bundles even if a later CAM reset replaced the job receipt.
    attempted_bundles = set()
    if isinstance(db, Session):
        for lk, g_mark in db.execute(select(
            Command.listing_key,
            Command.details[op.MARK]["garmentCode"].as_string(),
        ).where(
            Command.tenant_id == tenant,
            Command.listing_key.is_not(None),
            Command.details[op.MARK]["campaign"].as_string().is_not(None),
        )).all():
            attempted_bundles.add(_bundle_key(lk, g_mark or "C1717"))
        rows = db.scalars(select(Job).where(
            Job.tenant_id == tenant,
            Job.status == "pending",
            Job.source_state == "ready_for_muse",
            Job.attempts == 0,
            Job.listing_key != single.PILOT,
        ).order_by(Job.picked_at, Job.listing_key)).all()
    else:
        older = select(Command.listing_key).where(Command.tenant_id == tenant,
            Command.listing_key.is_not(None), Command.details[op.MARK]["campaign"].as_string().is_not(None))
        rows = db.scalars(select(Job).where(Job.tenant_id == tenant, Job.status == "pending",
            Job.listing_key.not_in(older),
            Job.source_state == "ready_for_muse", Job.attempts == 0, Job.listing_key != single.PILOT)
            .order_by(Job.picked_at, Job.listing_key)).all()
    ready_rows = []
    for idx, row in enumerate(rows):
        sku = job_active_garment(row)
        b_lk = _bundle_key(row.listing_key, sku)
        b_art = _bundle_key(row.artwork_sha256, sku)
        gkw = {"garment_code": sku} if sku != "C1717" else {}
        if (b_lk in attempted_bundles or b_lk in listings or b_art in artwork or
                batch.opening_blocked(row.listing_key, row.artwork_sha256, **gkw) or not batch.eligible(db, tenant, row, automatic=True)):
            continue
        tier = source_tier(db, tenant, row) if isinstance(db, Session) else 0
        ready_rows.append((tier, idx, row))
        if tier == 0:
            break
    if ready_rows:
        ready_rows.sort(key=lambda item_row: (item_row[0], item_row[1]))
        return await batch.start(db, tenant, auth, ready_rows[0][2], automatic=True, model=model)
    batch.report("waiting_for_sources", starts=len(listings), candidates=len(rows))
