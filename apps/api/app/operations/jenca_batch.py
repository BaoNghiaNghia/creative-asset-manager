"""Finite 9:16 backfill. Runs only with an explicit private service-account grant."""
import asyncio
import fcntl
from hashlib import sha256
import os
from pathlib import Path
import sys
import subprocess
import time

from sqlalchemy import select
from sqlalchemy.orm import Session
from fastapi import HTTPException

from app.core.config import get_settings
from app.core.database import SessionLocal
from app.modules.etsy_spy import picked_fleet
from app.modules.muse_bridge import jenca_pack
from app.modules.muse_bridge import jenca_control as control
from . import jenca_frames
from . import jenca_delivery as drive, jenca_inspection as vision, jenca_opening, jenca_portrait as op
from . import jenca_single as single, jenca_auto as auto
from .jenca_portrait import Job, Command, Photo, _check, bridge, v

APPROVAL = op.BATCH + ".json"
STATUS = op.BATCH + "-status.json"
PILOT = single.PILOT
RESERVATION = op.MAX_QUOTE
BATCH_LIMIT = op.BATCH_LIMIT


def folder():
    return control.directory(os.environ)


def grant(tenant):
    permit = control.read_private(folder().joinpath(APPROVAL))
    _check(permit.get("tenant") == tenant and permit.get("enabled") is True
           and permit.get("model") == v.MODEL and permit.get("motion") == single.MOTION
           and permit.get("campaign") == op.BATCH and permit.get("maxStarts") == BATCH_LIMIT
           and permit.get("credits") == RESERVATION * BATCH_LIMIT and permit.get("pilot") == PILOT
           and isinstance(permit.get("listings"), list) and PILOT in permit["listings"]
           and all(bridge.LISTING_ID.fullmatch(x) for x in permit["listings"]))
    _check(permit.get("pilotRetakeOf") == single.FIRST_ID and permit.get("take") == single.MOTION)
    return permit


def ledger(db, tenant):
    rows = db.scalars(select(Command.details).where(Command.tenant_id == tenant,
        Command.details[op.MARK]["campaign"].as_string() == op.BATCH).limit(BATCH_LIMIT + 1)).all()
    return [row[op.MARK] for row in rows]


def item(job):
    return ((job.output_receipts or {}).get(v.JOURNAL) or {}).get(op.RATIO) or {}


def report(state, listing=None, *, wait=0, **extra):
    now = int(time.time())
    if wait:
        extra["nextCheck"] = now + wait
    control.write_private(folder().joinpath(STATUS), dict(state=state, at=now, listing=listing, **extra))


def cleared(receipt):
    review = receipt.get("visual") or {}
    file = receipt.get("reviewDrive") or {}
    return (receipt.get("campaign") == op.BATCH and receipt.get("state") == "operator_review"
            and receipt.get("direction", {}).get("motion") == single.MOTION
            and review.get("issues") == [] and review.get("samples") == 90
            and file.get("storageVerified") is True and file.get("drive_file_id")
            and bool(receipt.get("sha256")) and receipt["sha256"] == review.get("sha256") == file.get("sha256"))


def within_limit(marks, listing, quote, pilot):
    return bool(type(quote) is int and 0 < quote <= RESERVATION and len(marks) + 1 < BATCH_LIMIT
            and all(row.get("reserved") == RESERVATION and row.get("listing") != listing for row in marks)
            and marks and listing != PILOT and cleared(pilot.get(single.KEY) or {}))


def authorize_start(db, tenant, a, quote):
    # Called inside the ordinary CAM claim transaction, again after the provider preflight.
    permit = grant(tenant)
    pilot = db.get(Job, (tenant, PILOT), populate_existing=True)
    _check(a.listing in permit["listings"] and pilot
           and within_limit(ledger(db, tenant), a.listing, quote, item(pilot)))


def source(db, tenant, job, *, automatic=True):
    from app.modules.etsy_spy.garment_bundles import job_active_garment
    sku = job_active_garment(job) if automatic else "C1717"
    placements = op.PLACEMENTS if automatic else ("front",)
    images = db.scalars(select(Photo).where(Photo.tenant_id == tenant, Photo.listing_key == job.listing_key,
        Photo.design_sha256 == job.artwork_sha256, Photo.garment_code == sku, Photo.placement.in_(placements),
        Photo.slot.in_((1, 4)), picked_fleet.active_image(tenant))).all()
    if (len(images) == 2 and {i.slot for i in images} == {1, 4}
            and images[0].pack_id == images[1].pack_id
            and images[0].placement == images[1].placement):
        row = next(i for i in images if i.slot == 4)
        return row.pack_id, row.drive_file_id, row.output_sha256
    if automatic:
        bundle = auto.resolve_auto_source(
            db, tenant, job.listing_key, job.artwork_sha256,
            **({"garment_code": sku} if sku != "C1717" else {}),
        )
        if bundle is not None:
            return bundle.pack, bundle.source_remote, bundle.source_sha


def eligible(db, tenant, job, *, automatic=False):
    r = job.output_receipts or {}
    forbidden = (
        v.JOURNAL, "videos", "drive_uploads", "hero_sources", "story_action_v1", "videoWorkScope",
        "videoCapabilityHold", "gatewayProviderSubmissions",
        *(() if automatic else ("artworkVersionHistory",)),
    )
    if (job.status != "pending" or job.source_state != "ready_for_muse" or job.attempts
            or not job.artwork_sha256 or job.lease_hash or job.lease_expires_at
            or bridge._verified_video_ratios(job) or any(r.get(k) for k in forbidden)
            or bridge._gateway_record(r) or bridge._render_retry_wait_seconds(r)
            or bridge._fresh_action_story_v1(job) or bridge._job_required_aspects(job) != [op.RATIO]):
        return False
    commands = db.scalars(select(Command).where(Command.tenant_id == tenant, Command.listing_key == job.listing_key,
        Command.status.in_(("pending", "claimed")))).all()
    if len(commands) != 1:
        return False
    c = commands[0]
    phase_ok = (
        auto.auto_phase_ready(db, tenant, job, c)
        if automatic
        else bridge._eligible_phase(db, tenant, job, c) == "create_video"
    )
    return bool(c.action == c.phase == "create_video" and c.status == "pending" and not c.attempts
                and not c.lease_hash and not c.lease_expires_at and not (c.details or {}).get(op.MARK)
                and not bridge._gateway_record(c.details or {}) and phase_ok
                and source(db, tenant, job, automatic=automatic)
                and (auto.has_auto_source(db, tenant, job) if automatic
                     else jenca_pack.complete(db, tenant, job.listing_key, job.artwork_sha256)))


CONTENT_BACKUP_RETRY_SECONDS = 300
OPENING_BACKUP_RETRY_SECONDS = 600


def plan_for(
    job,
    *,
    automatic=False,
    tenant="",
    main_sha="",
    placement="front",
    source_kind="drive_slot4",
    garment_color="",
    stock_renderer="",
    story_variant=0,
    garment_code="C1717",
):
    candidate = bridge._story_candidate_v33(job)
    _check(candidate and candidate["creativePolicy"] == bridge.LITE_POLICY)
    if automatic:
        return auto.plan(
            job,
            candidate["storyTheme"],
            tenant=tenant,
            main_sha=main_sha,
            placement=placement,
            source_kind=source_kind,
            garment_color=garment_color,
            stock_renderer=stock_renderer,
            story_variant=story_variant,
            **({"garment_code": garment_code} if garment_code and garment_code != "C1717" else {}),
        )
    plan = v.story.plan(job, candidate["storyTheme"])
    prompt, direction = single.brief(job, candidate["storyTheme"])
    return {**plan, **direction, "prompt": prompt}


def reviewed(listing, artwork, source_sha, hero_sha, opening_sha, *, campaign=op.BATCH, main="", model=v.MODEL, retry_of="", story_variant=0, garment_code="C1717"):
    # Used only after pixel review or to poll a previously approved recorded task.
    return op.Approval(campaign, listing, artwork, source_sha, hero_sha, adult=True,
                       print_matches=True, opening_sha=opening_sha, scene_matches=True,
                       collar_clear=True, limbs_natural=True, main=main, model=model,
                       retry_of=retry_of, story_variant=story_variant,
                       garment_code=str(garment_code or "C1717").strip().upper())


def hold_name(l, garment_code="C1717"):
    _check(bridge.LISTING_ID.fullmatch(l))
    sku = str(garment_code or "C1717").strip().upper()
    suffix = "" if sku == "C1717" else f"-{sku.lower()}"
    return folder().joinpath(op.BATCH + "-hold-" + l + suffix + ".json")


def active_story_variant(listing, artwork="", *, job=None, retry_of="", garment_code="C1717") -> int:
    hold_variant = 0
    if "STATE_DIRECTORY" in os.environ and bridge.LISTING_ID.fullmatch(str(listing or "")):
        try:
            path = hold_name(listing, garment_code)
            if path.exists():
                record = control.read_private(path)
                saved_art = record.get("artwork")
                same_art = not (artwork and isinstance(saved_art, str) and saved_art and saved_art != artwork)
                nxt = record.get("nextStoryVariant")
                if same_art and type(nxt) is int and 0 <= nxt <= auto.MAX_STORY_VARIANT:
                    hold_variant = nxt
        except (KeyError, ValueError, FileNotFoundError, OSError):
            hold_variant = 0
    refund_variant = auto.refund_story_variant(job, artwork, retry_of=retry_of) if retry_of else 0
    return min(auto.MAX_STORY_VARIANT, max(hold_variant, refund_variant))


def clear_transient_hold(listing, garment_code="C1717"):
    if "STATE_DIRECTORY" not in os.environ or not bridge.LISTING_ID.fullmatch(str(listing or "")):
        return
    try:
        path = hold_name(listing, garment_code)
        if not path.exists():
            return
        record = control.read_private(path)
        if isinstance(record, dict) and record.get("reason") in ("content_policy_rejected", "opening_unavailable"):
            path.unlink(missing_ok=True)
    except (KeyError, ValueError, FileNotFoundError, OSError):
        return


def opening_blocked(listing, artwork=None, *, garment_code="C1717"):
    path = hold_name(listing, garment_code)
    if not path.exists():
        return False
    record = control.read_private(path)
    if record.get("reason") == "already_on_drive":
        saved_art = record.get("artwork")
        if artwork and isinstance(saved_art, str) and saved_art and saved_art != artwork:
            return False
        return True
    if record.get("reason") == "content_policy_rejected":
        saved_art = record.get("artwork")
        if artwork and isinstance(saved_art, str) and saved_art and saved_art != artwork:
            return False
        if record.get("exhausted") is False and type(record.get("retryAt")) is int:
            return time.time() < record["retryAt"]
        return True
    if record.get("reason") == "opening_unavailable" and type(record.get("retryAt")) is int:
        saved_art = record.get("artwork")
        if artwork and isinstance(saved_art, str) and saved_art and saved_art != artwork:
            return False
        return time.time() < record["retryAt"]
    # Pre-submit visual review holds never block automatic 24/7 rendering.
    return False


CREDIT_INTERVAL = auto.CREDIT_SECONDS
PREFLIGHT_DELAYS = {"provider_backoff": 600, "waiting_for_credit": CREDIT_INTERVAL, "price_above_cap": 600,
                    "authentication_failed": 900, "provider_rate_limit": 300, "provider_wait": 300}


def remaining(status, now):
    # A restart cannot shorten Retry-After. The journal always takes priority over this hint.
    if status.get("state") not in PREFLIGHT_DELAYS:
        return 0
    if status.get("state") == "price_above_cap" and status.get("model") != v.mcp.MUSE_2_8S:
        saved_quote = status.get("quote")
        if type(saved_quote) is int and 0 < saved_quote <= v.mcp.VEO_LITE_8S_CAP:
            return 0
    at, due = status.get("at"), status.get("nextCheck")
    if type(at) is not int or type(due) is not int or not at <= now or not at < due <= at + 86400:
        return 0
    return max(0, due - now)


def previous():
    try:
        return control.read_private(folder().joinpath(STATUS))
    except FileNotFoundError:
        return {}


def defer_start(listing, exc, *, model=None):
    seconds = max(PREFLIGHT_DELAYS[exc.reason], exc.delay)
    report(exc.reason, listing, wait=seconds, quote=exc.cost, phase=exc.phase, model=model)


def hold_content_rejected(listing, artwork, exc, *, story_variant=None, garment_code="C1717"):
    now = int(time.time())
    permanent_default = story_variant is None
    cur_v = auto.MAX_STORY_VARIANT if permanent_default else max(0, min(int(story_variant or 0), auto.MAX_STORY_VARIANT))
    prior_history = []
    path = hold_name(listing, garment_code)
    if path.exists():
        try:
            prev_rec = control.read_private(path)
            if isinstance(prev_rec, dict) and prev_rec.get("artwork") == (artwork or ""):
                prior_history = [h for h in (prev_rec.get("history") or []) if isinstance(h, dict)][-7:]
        except (ValueError, FileNotFoundError, OSError):
            prior_history = []
    entry_hist = [
        *prior_history,
        {
            "storyVariant": cur_v,
            "source": exc.source,
            "category": exc.category,
            "at": now,
        },
    ]
    exhausted = cur_v >= auto.MAX_STORY_VARIANT
    if exhausted:
        control.write_private(
            path,
            {
                "reason": "content_policy_rejected",
                "artwork": artwork or "",
                "source": exc.source,
                "category": exc.category,
                "at": now,
                "storyVariant": cur_v,
                "exhausted": True,
                "history": entry_hist,
            },
        )
        report(
            "content_rejected",
            listing,
            reason="content",
            policySource=exc.source,
            policyCategory=exc.category,
            storyVariant=cur_v,
            backupExhausted=True,
        )
        return
    next_v = cur_v + 1
    control.write_private(
        path,
        {
            "reason": "content_policy_rejected",
            "artwork": artwork or "",
            "source": exc.source,
            "category": exc.category,
            "at": now,
            "storyVariant": cur_v,
            "nextStoryVariant": next_v,
            "retryAt": now + CONTENT_BACKUP_RETRY_SECONDS,
            "exhausted": False,
            "history": entry_hist,
        },
    )
    report(
        "content_rejected",
        listing,
        reason="content",
        policySource=exc.source,
        policyCategory=exc.category,
        storyVariant=cur_v,
        nextStoryVariant=next_v,
        backupExhausted=False,
    )


def hold_opening_unavailable(listing, artwork="", *, story_variant=0, phase="", garment_code="C1717"):
    now = int(time.time())
    cur_v = max(0, min(int(story_variant or 0), auto.MAX_STORY_VARIANT))
    if phase == "reading_sources":
        next_v = cur_v
        wait_s = 900
    else:
        next_v = (cur_v + 1) if cur_v < auto.MAX_STORY_VARIANT else 1
        wait_s = OPENING_BACKUP_RETRY_SECONDS
    control.write_private(
        hold_name(listing, garment_code),
        {
            "reason": "opening_unavailable",
            "artwork": artwork or "",
            "at": now,
            "phase": phase or "",
            "storyVariant": cur_v,
            "nextStoryVariant": next_v,
            "retryAt": now + wait_s,
        },
    )
    report("opening_deferred", listing, storyVariant=cur_v, nextStoryVariant=next_v)


async def start(db, tenant, auth, job, *, automatic=False, model=None, retry_of=""):
    if remaining(previous(), int(time.time())):
        return
    if model is None:
        model = auto.PRIMARY if automatic else v.MODEL
    from app.modules.etsy_spy.garment_bundles import job_active_garment
    listing = job.listing_key
    art = getattr(job, "artwork_sha256", "") or ""
    sku = job_active_garment(job) if automatic else "C1717"
    gkw = {"garment_code": sku} if sku != "C1717" else {}
    cur_variant = active_story_variant(listing, art, job=job, retry_of=retry_of, **gkw) if automatic else 0
    try:
        await _start(db, tenant, auth, job, automatic=automatic, model=model, retry_of=retry_of)
    except v.mcp.ContentRejected as exc:
        if db is not None:
            db.rollback()
        if automatic:
            hold_content_rejected(listing, art, exc, story_variant=cur_variant, **gkw)
        else:
            hold_content_rejected(listing, art, exc)
    except v.mcp.PreflightHold as exc:
        # Covers both the initial free check and a balance change while preparing the opening.
        defer_start(listing, exc, model=model)
    except (ValueError, TimeoutError, HTTPException, subprocess.TimeoutExpired, subprocess.CalledProcessError):
        last = previous()
        if not automatic or last.get("listing") != listing or last.get("state") not in (
                "reading_sources", "story_planning", "content_check", "opening", "opening_qa"):
            raise
        db.rollback()
        # No paid request yet. Rotate to the next backup story and give other listings a turn.
        hold_opening_unavailable(listing, art, story_variant=cur_variant, phase=str(last.get("state") or ""), **gkw)


async def _start(db, tenant, auth, job, *, automatic=False, model=None, retry_of="", story_variant=None):
    if model is None:
        model = auto.PRIMARY if automatic else v.MODEL
    from app.modules.etsy_spy.garment_bundles import job_active_garment
    listing, art = job.listing_key, job.artwork_sha256
    sku = job_active_garment(job) if automatic else "C1717"
    gkw = {"garment_code": sku} if sku != "C1717" else {}
    active_variant = (
        (active_story_variant(listing, art, job=job, retry_of=retry_of, **gkw) if story_variant is None else int(story_variant or 0))
        if automatic else 0
    )
    if automatic:
        if not auto.has_auto_source(db, tenant, job):
            return report("waiting_for_ten_images", listing)
    elif not jenca_pack.complete(db, tenant, listing, art):
        return report("waiting_for_ten_images", listing)
    pack, remote, digest = source(db, tenant, job, automatic=automatic)
    bundle = auto.resolve_auto_source(db, tenant, listing, art, **gkw) if automatic else None
    placement = (
        bundle.placement if bundle is not None
        else (auto.placement_for(db, tenant, job, pack) if automatic else "front")
    )
    s_kind = bundle.source_kind if bundle is not None else "drive_slot4"
    g_color = bundle.garment_color if bundle is not None else ""
    s_renderer = bundle.stock_renderer if bundle is not None else ""
    main_ref = auto.main_photo(db, tenant, job) if automatic else None
    plan = plan_for(
        job,
        automatic=automatic,
        tenant=tenant if automatic else "",
        main_sha=main_ref[2] if automatic else "",
        placement=placement,
        source_kind=s_kind,
        garment_color=g_color,
        stock_renderer=s_renderer,
        story_variant=active_variant,
        **gkw,
    )
    db.rollback()
    if automatic:
        auto.grant(tenant)
        _check(listing != PILOT)
        report("preflight", listing, storyVariant=active_variant)
    cap = None if automatic else min(RESERVATION, int(os.environ["CAM_JENCA_MAX_CREDITS"]))
    _check(model == v.MODEL or (automatic and model in auto.SUBMIT_MODELS))
    _, cost = v.mcp.Jenca(v.render_key()).funded_quote(model, op.RATIO, cap)
    if listing == PILOT:
        _check(single.allowed(item(job)))
    elif not await drive.available(tenant, listing, **({"artwork": art} if automatic and art else {}), **gkw):
        if automatic and isinstance(db, Session) and art:
            reconciled = await drive.existing_vertical_receipt(tenant, listing, art, **gkw)
            if reconciled and auto.reconcile_existing_drive_video(db, tenant, listing, art, reconciled, **gkw):
                hold_name(listing, sku).unlink(missing_ok=True)
                return report("drive_reconciled", listing)
        control.write_private(hold_name(listing, sku), {"reason": "already_on_drive", **({"artwork": art} if art else {})})
        return report("already_on_drive", listing)
    report("reading_sources", listing, storyVariant=active_variant)
    main = await auto.main_bytes(tenant, main_ref) if automatic else None
    data = await drive.original(tenant, pack, remote, digest)
    settings = get_settings()
    if automatic:
        from app.modules.etsy_spy import tiktok_music_mcp
        if tiktok_music_mcp.is_enabled(settings):
            tiktok_music_mcp.maybe_auto_sync_pool(settings)
        if active_variant == 0:
            report("story_planning", listing, storyVariant=0)
            auto.ensure_story(
                db,
                settings,
                tenant,
                job,
                main_bytes=main,
                main_sha=main_ref[2],
                source_bytes=data,
                placement=placement,
                source_kind=s_kind,
                **gkw,
            )
        plan = plan_for(
            job,
            automatic=True,
            tenant=tenant,
            main_sha=main_ref[2],
            placement=placement,
            source_kind=s_kind,
            garment_color=g_color,
            stock_renderer=s_renderer,
            story_variant=active_variant,
            **gkw,
        )
    report("opening", listing, storyVariant=active_variant)
    key = opening = None
    reused = False
    if automatic:
        key = jenca_frames.identity(tenant, listing, art, pack, main_ref[2], digest, plan["openingSha"])
        if retry_of:
            old = item(job)
            _check(old.get("id") == retry_of and old.get("campaign") == auto.CAMPAIGN)
            db.rollback()
            opening = jenca_frames.load(folder(), key)
            if (opening is None and old.get("artwork") == art and old.get("source") == digest
                    and old.get("main") == main_ref[2]
                    and old.get("direction", {}).get("openingSha") == plan["openingSha"]
                    and old.get("hero")):
                opening = jenca_frames.load(folder(), key, old["hero"])
                if opening is None:
                    prior = v.mcp.Jenca(v.render_key()).job_status(retry_of, old["model"])
                    _check(auto.refund_matches(old, prior))
                    opening = jenca_frames.recover(old, prior)
        else:
            opening = jenca_frames.load(folder(), key)
        reused = opening is not None
    prechecked = folder().joinpath(op.BATCH + "-pilot.png")
    if listing == PILOT:
        meta = control.read_private(folder().joinpath(op.BATCH + "-pilot.json"))
        _check(meta["source"] == digest and meta["opening"] == plan["openingSha"]
               and not prechecked.is_symlink() and prechecked.stat().st_size <= 8388608)
        opening = prechecked.read_bytes()
        _check(sha256(opening).hexdigest() == meta["sha256"])
    elif opening is None:
        report("content_check", listing, storyVariant=active_variant)
        v.mcp.Jenca(v.render_key()).preflight_content(prompt=plan["prompt"])
        report("opening", listing, storyVariant=active_variant)
        gen_extra = {**({"story_variant": active_variant} if active_variant else {}), **gkw}
        generated = await jenca_opening.generate(db, settings, auth, listing, art, automatic=automatic, main=main, **gen_extra)
        _check(generated.opening_sha == plan["openingSha"] and generated.source_sha == digest)
        opening = generated.png
    if automatic:
        hero_meta = v.validate_hero_image(opening, "vertical", "image/png")
        _check((hero_meta["width"], hero_meta["height"]) == (720, 1280)
               and hero_meta["sha256"] not in (art, digest))
        evidence = {
            "sha256": hero_meta["sha256"],
            "main": main_ref[2],
            "samples": 1,
            "issues": [],
            "warnings": [],
            "method": "cam_auto_opening_v1",
        }
        jenca_frames.save(folder(), key, evidence["sha256"], opening)
    else:
        report("opening_qa", listing)
        evidence = vision.inspect(db, settings, tenant, data, opening, plan, main=main)
        if evidence["issues"]:
            control.write_private(hold_name(listing), evidence)
            return report("opening_rejected", listing, issues=evidence["issues"])
    approval = reviewed(listing, art, digest, evidence["sha256"], plan["openingSha"],
                        campaign=auto.CAMPAIGN if automatic else op.BATCH, main=evidence.get("main", ""),
                        model=model, retry_of=retry_of, story_variant=active_variant, **gkw)
    submit = single.submit if listing == PILOT else op.submit
    direction = submit(db, auth, approval, opening)
    _check(direction["promptSha"] == plan["promptSha"])
    if listing != PILOT:
        _check(await drive.available(tenant, listing, **({"artwork": art} if automatic and art else {}), **gkw))
    report("reserving", listing, storyVariant=active_variant)
    submit(db, auth, approval, opening, execute=True, **({"live_quote": cost} if automatic else {}))
    report("accepted", listing, model=model, reusedOpening=reused, storyVariant=active_variant)


def _started_at(it):
    stamp = it.get("at")
    if isinstance(stamp, str) and stamp:
        try:
            from datetime import datetime
            return int(datetime.fromisoformat(stamp).timestamp())
        except ValueError:
            return None
    return None


async def finish(db, tenant, auth, job):
    from app.modules.etsy_spy.garment_bundles import job_active_garment
    it = item(job)
    listing = job.listing_key
    automatic = it.get("campaign") == auto.CAMPAIGN
    sku = str(it.get("garmentCode") or (job_active_garment(job) if automatic else "C1717") or "C1717").strip().upper()
    gkw = {"garment_code": sku} if sku != "C1717" else {}
    now = int(time.time())
    started = _started_at(it)
    if it.get("state") not in ("operator_accepted", "operator_review") or not it.get("id"):
        if (automatic and it.get("pilot") is False and it.get("state") == "operator_submitting"
                and not it.get("id") and not it.get("sha256") and not it.get("reviewDrive")
                and started is not None and now - started >= auto.AMBIGUOUS_SUBMIT_SECONDS):
            a = reviewed(listing, it["artwork"], it["source"], it["hero"], it["direction"]["openingSha"],
                         campaign=auto.CAMPAIGN, main=it.get("main", ""), model=it.get("model", v.MODEL), **gkw)
            _check(op._authorize(auth, a) == tenant)
            op._attach_listing(db, tenant, listing, a, it, state="operator_ambiguous",
                               failure="ambiguous_submit", failedAt=now)
            return report("ambiguous_submit_quarantined", listing)
        return report("reconciliation_required", listing)
    a = reviewed(listing, it["artwork"], it["source"], it["hero"], it["direction"]["openingSha"],
                 campaign=auto.CAMPAIGN if automatic else op.BATCH, main=it.get("main", ""), model=it.get("model", v.MODEL), **gkw)
    _check(it["direction"]["motion"] in auto.AUTO_MOTIONS if automatic else it["direction"]["motion"] == single.MOTION)
    non_pilot_auto = automatic and it.get("pilot") is False
    stale = non_pilot_auto and started is not None and now - started >= auto.STALE_RENDER_SECONDS
    superseded = False
    pack = remote = digest = main_ref = None
    if non_pilot_auto:
        if getattr(job, "artwork_sha256", a.artwork) != a.artwork:
            superseded = True
        else:
            src = source(db, tenant, job, automatic=automatic)
            try:
                main_ref = auto.main_photo(db, tenant, job)
            except Exception:
                main_ref = None
            if src and src[2] == a.source and main_ref and main_ref[2] == a.main:
                pack, remote, digest = src
            elif auto.source_matches_intent(db, tenant, job, a):
                pack, remote, digest = "intent", "", a.source
                main_ref = ("intent", "", a.main)
            else:
                superseded = True
    else:
        pack, remote, digest = source(db, tenant, job, automatic=automatic)
        main_ref = auto.main_photo(db, tenant, job) if automatic else None
        _check(not automatic or main_ref[2] == a.main)
        _check(digest == a.source)

    if superseded:
        _check(op._authorize(auth, a) == tenant)
        db.rollback()
        report("poll", listing, job=it["id"])
        try:
            mp4 = v.mcp.Jenca(v.render_key()).poll(it["id"], a.model)
        except v.mcp.FailedJob as exc:
            _check(it["state"] == "operator_accepted" and not it.get("sha256"))
            op._attach_listing(db, tenant, listing, a, it, state="operator_failed",
                               failure="provider_failed", failureKind=exc.kind, failedAt=now)
            return report("provider_failed", listing, job=it["id"], reason=exc.kind)
        except v.mcp.Refusal:
            if stale and it["state"] == "operator_accepted" and not it.get("sha256"):
                op._attach_listing(db, tenant, listing, a, it, state="operator_failed",
                                   failure="provider_failed", failureKind="timeout", failedAt=now)
                return report("provider_failed", listing, job=it["id"], reason="timeout")
            raise
        if mp4 is None:
            if stale and it["state"] == "operator_accepted" and not it.get("sha256"):
                op._attach_listing(db, tenant, listing, a, it, state="operator_failed",
                                   failure="provider_failed", failureKind="timeout", failedAt=now)
                return report("provider_failed", listing, job=it["id"], reason="timeout")
            return
        bounds = auto.AUTO_BOUNDS if automatic else v.story.BOUNDS
        try:
            meta = v.validate_mp4(mp4, "vertical")
            if automatic:
                mp4 = vision.sanitize_mp4_audio(mp4)
                meta = v.validate_mp4(mp4, "vertical")
        except (HTTPException, subprocess.CalledProcessError, ValueError) as exc:
            if not isinstance(exc, HTTPException) or exc.status_code == 422:
                op._attach_listing(db, tenant, listing, a, it, state="operator_quarantined",
                                   failure="invalid_media", failureReason="mp4_container", failedAt=now)
                return report("media_quarantined", listing, job=it["id"], reason="mp4_container")
            raise
        if ((meta.get("width"), meta.get("height")) != (720, 1280)
                or not (bounds[0] <= (meta.get("durationSeconds") or 0) <= bounds[1])):
            op._attach_listing(db, tenant, listing, a, it, state="operator_quarantined",
                               failure="invalid_media", failureReason="mp4_bounds", failedAt=now)
            return report("media_quarantined", listing, job=it["id"], reason="mp4_bounds")
        digest_mp4 = sha256(mp4).hexdigest()
        _check(it.get("sha256", digest_mp4) == digest_mp4)
        auto.grant(tenant)
        report("drive_transfer", listing, job=it["id"])
        saved = await drive.save(tenant, a, mp4)
        evidence = {"sha256": digest_mp4, "main": a.main, "samples": 0,
                    "issues": ["source_superseded"], "warnings": [], "method": "source_superseded_hold"}
        op._attach_listing(db, tenant, listing, a, it, state="operator_review", sha256=digest_mp4,
                           width=meta.get("width"), height=meta.get("height"),
                           durationSeconds=meta.get("durationSeconds"),
                           visual=evidence, reviewDrive=saved)
        return report("source_superseded", listing, job=it["id"], issues=evidence["issues"], warnings=[])

    report("poll", listing, job=it["id"])
    try:
        mp4 = op.collect(db, auth, a)
    except v.mcp.FailedJob as exc:
        _check(automatic and it.get("pilot") is False and it["state"] == "operator_accepted"
               and not it.get("sha256"))
        op._attach(db, tenant, a, it, state="operator_failed", failure="provider_failed", failureKind=exc.kind, failedAt=now)
        return report("provider_failed", listing, job=it["id"], reason=exc.kind)
    except v.mcp.Refusal:
        if stale and it["state"] == "operator_accepted" and not it.get("sha256"):
            op._attach(db, tenant, a, it, state="operator_failed", failure="provider_failed", failureKind="timeout", failedAt=now)
            return report("provider_failed", listing, job=it["id"], reason="timeout")
        raise
    except HTTPException as exc:
        if non_pilot_auto and exc.status_code == 422:
            op._attach(db, tenant, a, it, state="operator_quarantined",
                       failure="invalid_media", failureReason="mp4_container", failedAt=now)
            return report("media_quarantined", listing, job=it["id"], reason="mp4_container")
        raise
    if mp4 is None:
        if stale and it["state"] == "operator_accepted" and not it.get("sha256"):
            op._attach(db, tenant, a, it, state="operator_failed", failure="provider_failed", failureKind="timeout", failedAt=now)
            return report("provider_failed", listing, job=it["id"], reason="timeout")
        return
    _, current = op._locked(db, tenant, a)
    db.rollback()
    _check(current["sha256"] == sha256(mp4).hexdigest())
    bounds = auto.AUTO_BOUNDS if automatic else v.story.BOUNDS
    valid_bounds = (current.get("width") == 720 and current.get("height") == 1280
                    and bounds[0] <= (current.get("durationSeconds") or 0) <= bounds[1])
    if not valid_bounds:
        if non_pilot_auto:
            op._attach(db, tenant, a, current, state="operator_quarantined",
                       failure="invalid_media", failureReason="mp4_bounds", failedAt=now)
            return report("media_quarantined", listing, job=it["id"], reason="mp4_bounds")
        _check(False)
    if automatic:
        report("media_verify", listing, job=it["id"])
        try:
            evidence = vision.verify_mp4_media(mp4, main_sha=main_ref[2])
        except subprocess.CalledProcessError:
            if non_pilot_auto:
                op._attach(db, tenant, a, current, state="operator_quarantined",
                           failure="invalid_media", failureReason="video_decode", failedAt=now)
                return report("media_quarantined", listing, job=it["id"], reason="video_decode")
            raise
        except ValueError as exc:
            if non_pilot_auto and str(exc) in ("incomplete_sampling", "missing_detail"):
                op._attach(db, tenant, a, current, state="operator_quarantined",
                           failure="invalid_media", failureReason=str(exc), failedAt=now)
                return report("media_quarantined", listing, job=it["id"], reason=str(exc))
            raise
        _check(evidence["sha256"] == current["sha256"])
        auto.grant(tenant)
        report("drive_transfer", listing, job=it["id"])
        saved = await drive.save(tenant, a, mp4)
        await drive.stage_cache(tenant, saved["sha256"], mp4)
        auto.attach_finished(db, tenant, a, current, visual=evidence, review_drive=saved)
        clear_transient_hold(listing, sku)
        return report("drive_verified", listing, job=it["id"],
                      issues=evidence.get("issues", []), warnings=evidence.get("warnings", []))
    original = await drive.original(tenant, pack, remote, digest)
    report("visual_review", listing, job=it["id"])
    evidence = vision.inspect(db, get_settings(), tenant, original, mp4, current["direction"], video=True)
    _check(evidence["sha256"] == current["sha256"])
    grant(tenant)
    report("drive_transfer", listing, job=it["id"])
    saved = await drive.save(tenant, a, mp4)
    op._attach(db, tenant, a, current, visual=evidence, reviewDrive=saved)
    report("drive_verified", listing, job=it["id"],
           issues=evidence.get("issues", []), warnings=evidence.get("warnings", []))


async def finish_retake(db, tenant, auth, job, parent, it):
    if it.get("state") != "operator_accepted" or not it.get("id"):
        return report("reconciliation_required", PILOT)
    a = reviewed(PILOT, parent["artwork"], parent["source"], parent["hero"], parent["direction"]["openingSha"])
    _check(op._authorize(auth, a) == tenant and it.get("previous") == single.FIRST_ID
           and it.get("model") == v.MODEL and it["direction"]["motion"] == single.MOTION)
    pack, remote, digest = source(db, tenant, job, automatic=False)
    _check(digest == a.source)
    db.rollback()
    report("poll", PILOT, job=it["id"])
    video = v.mcp.Jenca(v.render_key()).poll(it["id"], v.MODEL)
    if video is None:
        return
    meta = v.validate_mp4(video, "vertical")
    _check((meta["width"], meta["height"]) == (720, 1280)
           and v.story.BOUNDS[0] <= meta["durationSeconds"] <= v.story.BOUNDS[1])
    original = await drive.original(tenant, pack, remote, digest)
    report("visual_review", PILOT, job=it["id"])
    verdict = vision.inspect(db, get_settings(), tenant, original, video, it["direction"], video=True)
    _check(verdict["sha256"] == sha256(video).hexdigest())
    grant(tenant)
    saved = await drive.save(tenant, a, video)
    result = dict(it, visual=verdict, reviewDrive=saved, sha256=verdict["sha256"],
                  state="operator_review", durationSeconds=meta["durationSeconds"])
    op._attach(db, tenant, a, parent, **{single.KEY: result})
    return report("drive_verified" if cleared(result) else "pilot_hold", PILOT,
                  job=it["id"], issues=verdict["issues"])


async def step():
    token = "Bearer " + os.environ["CAM_MUSE_COMMAND_TOKEN"]
    tenant = bridge._operator(token)
    config = grant(tenant)
    with SessionLocal() as db:
        marks = ledger(db, tenant)
        pending = []
        for mark in marks:
            j = db.get(Job, (tenant, mark["listing"]))
            _check(j and item(j).get("campaign") == op.BATCH and item(j).get("hero") == mark["hero"])
            if not item(j).get("reviewDrive"):
                pending.append(j)
        _check(len(pending) <= 1)
        if pending:
            return await finish(db, tenant, token, pending[0])
        pilot = db.get(Job, (tenant, PILOT))
        _check(marks and pilot and item(pilot).get("id") == single.FIRST_ID)
        parent = item(pilot)
        if single.KEY not in parent:
            _check(single.allowed(parent) and len(marks) == 1)
            if hold_name(PILOT).exists():
                return report("pilot_blocked", PILOT)
            return await start(db, tenant, token, pilot)
        retake = parent[single.KEY]
        if not retake.get("reviewDrive"):
            return await finish_retake(db, tenant, token, pilot, parent, retake)
        if folder().joinpath(auto.APPROVAL).exists():
            # Never run both campaigns. Drain any existing historical submissions first.
            return await auto.advance(db, tenant, token)
        if not cleared(retake):
            return report("pilot_hold", PILOT, issues=(retake.get("visual") or {}).get("issues", []))
        if len(marks) + 1 >= BATCH_LIMIT:
            return report("budget_reached", starts=len(marks) + 1)
        _check(v.configured() and v.mode() == v.FIRST and bridge._continuous_gen_enabled()
               and bridge._video_aspect_phase() == "vertical_only")
        circuit = bridge.renderer_circuit(db, tenant)
        _check(not circuit["open"] and not circuit.get("probeRequired"))
        scope = [key for key in config["listings"] if key != PILOT]
        rows = db.scalars(select(Job).where(Job.tenant_id == tenant, Job.listing_key.in_(scope),
            Job.status == "pending", Job.source_state == "ready_for_muse", Job.attempts == 0)
            .order_by(Job.picked_at, Job.listing_key)).all()
        for row in rows:
            if not hold_name(row.listing_key).exists() and eligible(db, tenant, row):
                return await start(db, tenant, token, row)
        report("waiting_for_sources", starts=len(marks) + 1)


def once():
    # One process at a time across restarts. A lost response consumes a permanent reservation.
    lock = os.open(folder().joinpath(op.BATCH + ".lock"), os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW, 0o600)
    try:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return
        try:
            asyncio.run(step())
        except Exception as exc:
            tag = type(exc).__name__
            if isinstance(exc, HTTPException) and exc.detail == "portrait_review_required":
                tag = "approval_or_source_changed"
            last = previous()
            report("safe_wait", last.get("listing"), error=tag, phase=last.get("state"))
    finally:
        os.close(lock)


def state_is_legacy_hold(status):
    return (status.get("state") == "pilot_hold" and status.get("listing") == PILOT
            and not folder().joinpath(auto.APPROVAL).exists())


def delay():
    status = previous()
    if not status:
        return 10
    if state_is_legacy_hold(status):
        return 30
    state = status["state"]
    if state in PREFLIGHT_DELAYS:
        return max(1, remaining(status, int(time.time())))
    return {"safe_wait": 300, "budget_reached": 3600, "pilot_hold": 1800, "pilot_blocked": 900,
            "waiting_for_sources": 120, "wallet_or_price_hold": 600, "reconciliation_required": 900,
            "poll": 25}.get(state, 15)


async def supervise(stop):
    # SIGTERM drains the current child. Never schedule another step while stopping.
    while not stop.is_set():
        wait = 30
        try:
            if (folder().joinpath(APPROVAL)).is_file():
                proc = await asyncio.create_subprocess_exec(sys.executable, "-B", "-m",
                    "app.operations.jenca_batch", cwd=Path(__file__).resolve().parents[2],
                    stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.DEVNULL,
                    stderr=asyncio.subprocess.DEVNULL)
                try:
                    code = await proc.wait()
                except asyncio.CancelledError:
                    if proc.returncode is None:
                        proc.terminate()
                    raise
                wait = delay() if code == 0 else 300
                prev = previous() if code == 0 else {}
                state = prev.get("state") if code == 0 else "batch_error"
                if isinstance(state, str) and state.isascii() and state.replace("_", "").isalpha():
                    reason = (prev.get("reason") or prev.get("error") or "") if code == 0 else ""
                    if reason not in ("content", "credit", "rate", "capacity", "timeout", "reference", "refunded",
                                      "settings", "upstream", "render", "unknown", "both_servers", "model_cooldown",
                                      "mp4_container", "mp4_bounds", "video_decode", "incomplete_sampling", "missing_detail",
                                      "approval_or_source_changed", "portrait_review_required", "HTTPException"):
                        reason = "-"
                    control.LOG.info("Jenca queue state=%s next_seconds=%s category=%s", state[:40], wait, reason)
        except Exception:
            wait = 300
        try:
            await asyncio.wait_for(stop.wait(), timeout=wait)
        except asyncio.TimeoutError:
            pass


if __name__ == "__main__":
    once()
