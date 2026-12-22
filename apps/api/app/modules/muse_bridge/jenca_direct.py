"""CAM-owned portrait dispatcher. No remote worker, command lease or impersonation."""
from __future__ import annotations

import asyncio
from datetime import timedelta, timezone
import logging
import os
import time

from sqlalchemy import select, text

from app.core.database import SessionLocal, engine
from app.modules.etsy_spy import picked_fleet as fleet, sms_listing_idea_lifecycle as lifecycle
from app.modules.etsy_spy.imagegen_drive import read_design_from_drive
from app.operations import jenca_portrait as op
from . import jenca_control, jenca_direct_qa as qa, jenca_video as v
from . import queue_recovery, router as bridge, video_storage
from .model import CamMuseCommand as Command, CamMuseJob as Job

LOG = logging.getLogger("uvicorn.error")
TENANT = "creative-assets-prod"
CAMPAIGN = "cam-picked-portrait-20261222"
POLICY = "cam-jenca-direct-1"
RATIO = "9:16"
LOCK = 78422021220317
# The current reviewed front-print cohort only. Exclude old trials, reworked art,
# ambiguous placements and the explicitly excluded listing.
COHORT = frozenset("""
4623348326 1036348282 1398901846 1664297524 1835686325
4323297985 4374428657 4410128235 4453941282 4459045077
4463883219 4465724103 4465725497 4485147041 4487269371
4516896120 4517917480 4521833903 4530019217 4540503129
4550718908 4555368663 4566169128 4631174530 4633187076
4633448979 4633824270 4634747658 4634935374 4634976491
4636645151 4638460518 4639083443 4640212242
""".split())
VN = timezone(timedelta(hours=7))
CONTROL = "jencaDirectV1"


def enabled():
    # Authorizing the leased worker path does not authorize this batch.
    return (os.getenv("CAM_JENCA_DIRECT") == "true" and jenca_control.monitor_enabled()
            and os.getenv("CAM_MUSE_TENANT_ID") == TENANT
            and v.mode() == v.FIRST and v.configured() and bridge._continuous_gen_enabled()
            and bridge._video_aspect_phase() == "vertical_only" and bridge._story_lite_enabled()
            and bridge._story_v33_bulk_enabled() and engine.dialect.name == "postgresql")


def require(condition, code="scope_changed"):
    if not condition:
        raise qa.Hold(code)


def campaign_budget(rows):
    require(len(rows) < op.MAX_JOBS, "budget_reached")
    require(all(type(r.get("reserved")) is int and 0 < r["reserved"] <= op.MAX_QUOTE
                for r in rows), "invalid_ledger")
    require(sum(r["reserved"] for r in rows) + op.MAX_QUOTE <= op.MAX_CREDITS, "budget_reached")


def budget(db):
    marks = db.scalars(select(Command.details).where(
        Command.tenant_id == TENANT,
        Command.details[op.MARK]["campaign"].as_string() == CAMPAIGN).limit(op.MAX_JOBS))
    rows = [row[op.MARK] for row in marks]
    campaign_budget(rows)


def photo_pair(db, job):
    rows = db.scalars(select(fleet.Image).where(
        fleet.Image.tenant_id == TENANT, fleet.Image.listing_key == job.listing_key,
        fleet.Image.slot.in_((1, 4)), fleet.Image.placement == "front",
        fleet.Image.garment_code == "C1717", fleet.Image.design_sha256 == job.artwork_sha256,
        fleet.active_image(TENANT)).order_by(fleet.Image.slot)).all()
    require([p.slot for p in rows] == [1, 4] and rows[0].pack_id == rows[1].pack_id
            and rows[0].output_sha256 != rows[1].output_sha256, "waiting_photos")
    return tuple((p.pack_id, p.slot, p.drive_file_id, p.output_sha256) for p in rows)


def current(db, k):
    require(k in COHORT)
    job = db.get(Job, (TENANT, k))
    require(job and job.status == "pending" and job.source_state == "ready_for_muse"
            and job.artwork_sha256 and not job.attempts and not job.lease_hash
            and not job.lease_expires_at and not lifecycle.render_blocked(db, TENANT, k)
            and bridge.latest_artwork.current(db, TENANT, job))
    rec = job.output_receipts or {}
    require(not any(rec.get(x) for x in ("videos", "drive_uploads", "videoWorkScope",
        "hero_sources", "videoCapabilityHold", "artworkVersionHistory", "story_action_v1",
        "gatewayProviderSubmissions")) and not bridge._gateway_record(rec)
        and not bridge.skips.active(job) and not bridge.skips.park_active(job)
        and not bridge._automation_soft_hold_active(rec))
    return job, photo_pair(db, job)


async def pictures(pair):
    pics = []
    for pack, slot, remote, sha in pair:
        raw = await read_design_from_drive(tenant_id=TENANT,
            asset_id=f"{pack}:listing-{slot:02d}:original", remote_id=remote,
            sha256=sha, max_bytes=32*1024*1024)
        require(qa.digest(raw) == sha, "photo_digest")
        pics.append(await asyncio.to_thread(qa.image, raw))
    pics.append(await asyncio.to_thread(qa.portrait, pics[1]))
    return pics


def entry(job):
    return ((job.output_receipts or {}).get(v.JOURNAL) or {}).get(RATIO) or {}


def lock_pair(db, k, pair, expected):
    bridge._serialize_video_command_claim(db, TENANT)
    cmd = db.scalars(select(Command).where(Command.tenant_id == TENANT,
        Command.listing_key == k, Command.status.in_(("pending", "claimed"))).with_for_update()).one()
    db.scalar(select(Job).where(Job.tenant_id == TENANT, Job.listing_key == k).with_for_update())
    job, actual = current(db, k)
    require(actual == pair and entry(job) == expected and cmd.status == "pending"
            and cmd.action == cmd.phase == "create_video" and not cmd.attempts
            and not cmd.lease_hash and not cmd.lease_expires_at
            and cmd.artwork_sha256 == job.artwork_sha256)
    if expected:
        mark = (cmd.details or {}).get(op.MARK) or {}
        require(expected.get("owner") == mark.get("owner") == POLICY
                and expected["campaign"] == mark.get("campaign") == CAMPAIGN
                and expected["command"] == cmd.command_id and expected["listing"] == k
                and expected["model"] == v.MODEL and expected["profile"] == v.story.VERSION
                and expected["artwork"] == mark.get("artwork") == job.artwork_sha256
                and expected["hero"] == mark.get("hero")
                and expected["source"] == pair[1][-1]
                and expected.get("main") == pair[0][-1])
    return cmd, job


def reserve(k, pair, approval, command_id, script, proof, cost):
    with SessionLocal() as db:
        cmd, job, actual, direction = op._candidate(db, TENANT, approval, cost)
        require(cmd.command_id == command_id and actual == script
                and pair == photo_pair(db, job) and enabled())
        budget(db)
        now = bridge._utc()
        mark = dict(campaign=CAMPAIGN, listing=k, artwork=approval.artwork, hero=approval.hero,
                    reserved=op.MAX_QUOTE, owner=POLICY, day=str(now.astimezone(VN).date()))
        cmd.details = {**(cmd.details or {}), op.MARK: mark}
        item = {**mark, "command": cmd.command_id, "source": approval.source,
                "main": pair[0][-1], "sourceReview": proof, "direction": direction,
                "model": v.MODEL, "profile": v.story.VERSION, "quotedCredits": cost,
                "at": now.isoformat(), "state": "direct_submitting"}
        v._save(db, job, RATIO, item)
        return item


def change(k, pair, old, **fields):
    with SessionLocal() as db:
        _, job = lock_pair(db, k, pair, old)
        item = {**old, **fields}
        v._save(db, job, RATIO, item)
        return item


async def start(k, pair, pics, artwork, api):
    require(enabled())
    raw = await asyncio.to_thread(qa.png, pics[2])
    hero = qa.digest(raw)
    require(len(raw) <= v.mcp.MAX_REFERENCE and len({hero, artwork, pair[1][-1]}) == 3)
    # Check command, budget, circuit and prior attempts before sending any photos.
    def preflight(candidate):
        with SessionLocal() as db:
            cmd, job, script, _ = op._candidate(db, TENANT, candidate, op.MAX_QUOTE)
            require(pair == photo_pair(db, job) and enabled())
            budget(db)
            return cmd.command_id, script

    candidate = op.Approval(CAMPAIGN, k, artwork, pair[1][-1], hero, False, False)
    command_id, script = preflight(candidate)
    proof = await qa.review(TENANT, pics)
    require(proof["checks"]["adultConfirmed"] is True
            and proof["checks"]["matchesMainLettersAndMotifs"] is True, "source_review")
    approval = op.Approval(CAMPAIGN, k, artwork, pair[1][-1], hero, True, True)
    require(preflight(approval) == (command_id, script))
    cap = min(int(os.environ["CAM_JENCA_MAX_CREDITS"]), op.MAX_QUOTE)
    args, cost = await asyncio.to_thread(api.prepare, v.MODEL, RATIO, cap, raw, "image/png", script)
    require(type(cost) is int and 0 < cost <= cap)
    item = reserve(k, pair, approval, command_id, script, proof, cost)
    # A lost response deliberately leaves direct_submitting blocked for reconciliation.
    try:
        ident = await asyncio.to_thread(api.create, args)
    except v.mcp.Rejected as exc:
        if exc.status not in (401, 402, 429):
            raise
        # Preserve the campaign reservation. The normal leased worker must
        # still pass all CAM checks to obtain its single Muse fallback.
        change(k, pair, item, state="direct_rejected", rejectionStatus=exc.status)
        return
    # Preserve the provider ID on this exact intent even if a source changes
    # during POST. Collection still requires current photos and command ownership.
    with SessionLocal() as db:
        op._attach(db, TENANT, approval, item, state="direct_accepted", id=ident)
    LOG.info("Jenca direct accepted listing=%s", k)


def verify_storage(k, pair, item, evidence, stored):
    with SessionLocal() as db:
        cmd, job = lock_pair(db, k, pair, item)
        require(stored.get("sha256") == evidence["sha256"] == item["sha256"]
                and stored.get("storageVerified") is True
                and stored.get("nativeBytesPreserved") is True
                and stored.get("aspectRatio") == RATIO, "storage_identity")
        now = bridge._utc()
        upload = {**stored, "directJencaReview": evidence, "provider": "jenca",
                  "qaStatus": "automated_checks_passed"}
        # Leave independent approval untouched. Never publish or change sharing here.
        pending = {**item, "state": "downloaded", "owner": POLICY}
        r = job.output_receipts or {}
        job.output_receipts = {**r, "drive_uploads": {RATIO: upload},
            v.JOURNAL: {**r[v.JOURNAL], RATIO: pending}, "videoLastStoredAtUtc": now.isoformat(),
            CONTROL: {"policy": POLICY, "state": "awaiting_sms_confirmation",
                      "videoSha": stored["sha256"], "reviewedAt": now.isoformat()}}
        require(bridge._verified_video_ratios(job) == {RATIO}
                and not v.pending(job.output_receipts), "storage_identity")
        require(queue_recovery.reconcile_command(cmd, job, now, bridge._verified_video_ratios)
                == "required_vertical_already_verified", "command_changed")
        job.updated_at = now
        db.commit()


async def collect(k, pair, pics, item, api):
    require(enabled())
    with SessionLocal() as db:
        _, job = lock_pair(db, k, pair, item)
        require(state_for(job, pair) == "collect")
    # Only look up the saved provider ID. Never re-create an accepted submission.
    raw = await asyncio.to_thread(api.poll, item["id"], v.MODEL)
    if raw is None:
        return 60
    sha = qa.digest(raw)
    require(item.get("sha256", sha) == sha, "video_digest")
    frames, evidence = await asyncio.to_thread(qa.inspect_video, raw)
    evidence["visual"] = await qa.review(TENANT, pics, frames)
    evidence["main"] = pair[0][-1]
    evidence["source"] = pair[1][-1]
    require(enabled())
    item = change(k, pair, item, state="direct_storing", sha256=sha, directEvidence=evidence)
    stored = await video_storage.store_muse_video(tenant_id=TENANT, listing_id=k,
        artwork_sha256=item["artwork"], aspect="vertical", mp4=raw,
        required_duration_seconds=v.story.BOUNDS, storage_revision=sha[:32])
    verify_storage(k, pair, item, evidence, stored)
    LOG.info("Jenca direct Drive verified, awaiting SMS confirmation listing=%s", k)
    return 0


def state_for(job, pair):
    item = entry(job)
    info = (job.output_receipts or {}).get(CONTROL) or {}
    if (info.get("state") == "review" and info.get("main") == pair[0][-1]
            and info.get("source") == pair[1][-1] and info.get("attempt") == item.get("at")):
        return "review"
    if item:
        if (item.get("state") == "direct_accepted" and item.get("owner") == POLICY
                and item.get("campaign") == CAMPAIGN and item.get("id")
                and item.get("source") == pair[1][-1]
                and item.get("main") == pair[0][-1]):
            return "collect"
        return "blocked"
    return "new"


def discover(db, delay):
    available = []
    now = time.monotonic()
    rows = db.execute(select(Job, Command).join(Command,
        (Command.tenant_id == Job.tenant_id) & (Command.listing_key == Job.listing_key)
    ).where(Job.tenant_id == TENANT, Job.listing_key.in_(COHORT),
            Command.tenant_id == TENANT, Command.status == "pending",
            Command.phase == "create_video", Job.status == "pending").order_by(Job.picked_at)).all()
    for job, cmd in rows:
        k = job.listing_key
        if delay.get(k, 0) > now:
            continue
        try:
            _, pair = current(db, k)
            state = state_for(job, pair)
            if state == "collect":
                available.append((0, k, pair))
            elif (state == "new" and not (cmd.details or {}).get(op.MARK)
                  and bridge._eligible_phase(db, TENANT, job, cmd) == "create_video"):
                available.append((1, k, pair))
        except qa.Hold:
            continue
    return sorted(available)


def hold(k, pair, old, reason):
    with SessionLocal() as db:
        _, job = lock_pair(db, k, pair, old)
        job.output_receipts = {**(job.output_receipts or {}), CONTROL: {
            "policy": POLICY, "state": "review", "reason": reason,
            "main": pair[0][-1], "source": pair[1][-1], "attempt": old.get("at"),
            "at": bridge._utc().isoformat()}}
        db.commit()


async def handle(k, pair):
    with SessionLocal() as db:
        job, actual = current(db, k)
        require(pair == actual)
        old = entry(job)
        mode = state_for(job, pair)
        artwork = job.artwork_sha256
        if mode == "new":
            budget(db)
        elif mode != "collect":
            return 300
    try:
        pics = await pictures(pair)
        api = v.mcp.Jenca(v.render_key())
        if mode == "new":
            await start(k, pair, pics, artwork, api)
            return 45
        return await collect(k, pair, pics, old, api)
    except (qa.Hold, v.mcp.Refusal) as exc:
        reason = str(exc) if isinstance(exc, qa.Hold) else "provider_review_required"
        if reason in ("scope_changed", "budget_reached"):
            return 300
        hold(k, pair, old, reason)
        LOG.info("Jenca direct review listing=%s reason=%s", k, reason)
        return 3600


async def tick(delay):
    # Session lock elects one dispatcher across all API processes. Keep network
    # calls outside SQL transactions. Per-item intent guards survive process loss.
    with engine.connect() as conn:
        acquired = conn.scalar(text("SELECT pg_try_advisory_lock(:key)"), {"key": LOCK})
        conn.commit()
        if not acquired:
            return
        try:
            with SessionLocal() as db:
                choices = discover(db, delay)
            if not choices:
                return
            _, k, pair = choices[0]
            delay[k] = time.monotonic() + 600
            try:
                seconds = await asyncio.wait_for(handle(k, pair), timeout=420)
                delay[k] = time.monotonic() + seconds
            except qa.Hold as exc:
                LOG.info("Jenca direct deferred listing=%s reason=%s", k, exc)
            except Exception as exc:
                LOG.warning("Jenca direct deferred listing=%s error=%s", k, type(exc).__name__)
        finally:
            try:
                conn.execute(text("SELECT pg_advisory_unlock(:key)"), {"key": LOCK})
                conn.commit()
            except Exception:
                conn.invalidate()


async def serve():
    delay = {}
    LOG.info("Jenca VPS dispatcher started campaign=%s", CAMPAIGN)
    while True:
        await asyncio.sleep(45)
        try:
            if enabled():
                await tick(delay)
        except Exception as exc:
            LOG.warning("Jenca direct unavailable error=%s", type(exc).__name__)
