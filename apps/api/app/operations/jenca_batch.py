"""Finite 9:16 backfill. Runs only with an explicit private service-account grant."""
import asyncio
import fcntl
from hashlib import sha256
import os
from pathlib import Path
import sys
import time

from sqlalchemy import select
from fastapi import HTTPException

from app.core.config import get_settings
from app.core.database import SessionLocal
from app.modules.etsy_spy import picked_fleet
from app.modules.muse_bridge import jenca_control as control
from . import jenca_delivery as drive, jenca_inspection as vision, jenca_opening, jenca_portrait as op
from .jenca_portrait import Job, Command, Photo, _check, bridge, v

APPROVAL = op.BATCH + ".json"
STATUS = op.BATCH + "-status.json"
PILOT = "4634935374"
RESERVATION = op.MAX_QUOTE
BATCH_LIMIT = op.BATCH_LIMIT


def folder():
    return control.directory(os.environ)


def grant(tenant):
    permit = control.read_private(folder().joinpath(APPROVAL))
    _check(permit.get("tenant") == tenant and permit.get("enabled") is True
           and permit.get("model") == v.MODEL and permit.get("motion") == v.story.MOTION
           and permit.get("campaign") == op.BATCH and permit.get("maxStarts") == BATCH_LIMIT
           and permit.get("credits") == RESERVATION * BATCH_LIMIT and permit.get("pilot") == PILOT
           and isinstance(permit.get("listings"), list) and PILOT in permit["listings"]
           and all(bridge.LISTING_ID.fullmatch(x) for x in permit["listings"]))
    return permit


def ledger(db, tenant):
    rows = db.scalars(select(Command.details).where(Command.tenant_id == tenant,
        Command.details[op.MARK]["campaign"].as_string() == op.BATCH).limit(BATCH_LIMIT + 1)).all()
    return [row[op.MARK] for row in rows]


def item(job):
    return ((job.output_receipts or {}).get(v.JOURNAL) or {}).get(op.RATIO) or {}


def report(state, listing=None, **extra):
    control.write_private(folder().joinpath(STATUS), dict(state=state, at=int(time.time()), listing=listing, **extra))


def cleared(receipt):
    review = receipt.get("visual") or {}
    file = receipt.get("reviewDrive") or {}
    return (receipt.get("campaign") == op.BATCH and receipt.get("state") == "operator_review"
            and receipt.get("direction", {}).get("motion") == v.story.MOTION
            and review.get("issues") == [] and review.get("samples") == 90
            and file.get("storageVerified") is True and file.get("drive_file_id")
            and bool(receipt.get("sha256")) and receipt["sha256"] == review.get("sha256") == file.get("sha256"))


def within_limit(marks, listing, quote, pilot):
    return bool(type(quote) is int and 0 < quote <= RESERVATION and len(marks) < BATCH_LIMIT
            and all(row.get("reserved") == RESERVATION and row.get("listing") != listing for row in marks)
            and ((not marks and listing == PILOT) or (marks and listing != PILOT and cleared(pilot))))


def authorize_start(db, tenant, a, quote):
    # Called inside the ordinary CAM claim transaction, again after the provider preflight.
    permit = grant(tenant)
    pilot = db.get(Job, (tenant, PILOT), populate_existing=True)
    _check(a.listing in permit["listings"] and pilot
           and within_limit(ledger(db, tenant), a.listing, quote, item(pilot)))


def source(db, tenant, job):
    images = db.scalars(select(Photo).where(Photo.tenant_id == tenant, Photo.listing_key == job.listing_key,
        Photo.design_sha256 == job.artwork_sha256, Photo.garment_code == "C1717", Photo.placement == "front",
        Photo.slot.in_((1, 4)), picked_fleet.active_image(tenant))).all()
    if len(images) == 2 and {i.slot for i in images} == {1, 4} and images[0].pack_id == images[1].pack_id:
        row = next(i for i in images if i.slot == 4)
        return row.pack_id, row.drive_file_id, row.output_sha256


def eligible(db, tenant, job):
    r = job.output_receipts or {}
    if (job.status != "pending" or job.source_state != "ready_for_muse" or job.attempts
            or not job.artwork_sha256 or job.lease_hash or job.lease_expires_at
            or bridge._verified_video_ratios(job) or any(r.get(k) for k in (
                v.JOURNAL, "videos", "drive_uploads", "hero_sources", "story_action_v1", "videoWorkScope",
                "artworkVersionHistory", "videoCapabilityHold", "gatewayProviderSubmissions"))
            or bridge._gateway_record(r) or bridge._render_retry_wait_seconds(r)
            or bridge._fresh_action_story_v1(job) or bridge._job_required_aspects(job) != [op.RATIO]):
        return False
    commands = db.scalars(select(Command).where(Command.tenant_id == tenant, Command.listing_key == job.listing_key,
        Command.status.in_(("pending", "claimed")))).all()
    if len(commands) != 1:
        return False
    c = commands[0]
    return bool(c.action == c.phase == "create_video" and c.status == "pending" and not c.attempts
                and not c.lease_hash and not c.lease_expires_at and not (c.details or {}).get(op.MARK)
                and not bridge._gateway_record(c.details or {}) and bridge._eligible_phase(db, tenant, job, c)
                == "create_video" and source(db, tenant, job))


def plan_for(job):
    candidate = bridge._story_candidate_v33(job)
    _check(candidate and candidate["creativePolicy"] == bridge.LITE_POLICY)
    return v.story.plan(job, candidate["storyTheme"])


def reviewed(listing, artwork, source_sha, hero_sha, opening_sha):
    # Used only after pixel review or to poll a previously approved recorded task.
    return op.Approval(op.BATCH, listing, artwork, source_sha, hero_sha, adult=True,
                       print_matches=True, opening_sha=opening_sha, scene_matches=True,
                       collar_clear=True, limbs_natural=True)


def hold_name(l):
    _check(bridge.LISTING_ID.fullmatch(l))
    return folder().joinpath(op.BATCH + "-hold-" + l + ".json")


async def start(db, tenant, auth, job):
    listing, art = job.listing_key, job.artwork_sha256
    pack, remote, digest = source(db, tenant, job)
    plan = plan_for(job)
    db.rollback()
    if not await drive.available(tenant, listing):
        control.write_private(hold_name(listing), {"reason": "already_on_drive"})
        return report("already_on_drive", listing)
    client = v.mcp.Jenca(v.render_key())
    client.connect()
    _, cost = client.quote(v.MODEL, op.RATIO)
    if not (0 < cost <= RESERVATION and client.balance() >= cost):
        return report("wallet_or_price_hold", listing)
    data = await drive.original(tenant, pack, remote, digest)
    settings = get_settings()
    report("opening", listing)
    prechecked = folder().joinpath(op.BATCH + "-pilot.png")
    if listing == PILOT and prechecked.exists():
        meta = control.read_private(folder().joinpath(op.BATCH + "-pilot.json"))
        _check(meta["source"] == digest and meta["opening"] == plan["openingSha"]
               and not prechecked.is_symlink() and prechecked.stat().st_size <= 8388608)
        opening = prechecked.read_bytes()
        _check(sha256(opening).hexdigest() == meta["sha256"])
    else:
        generated = await jenca_opening.generate(db, settings, auth, listing, art)
        _check(generated.opening_sha == plan["openingSha"] and generated.source_sha == digest)
        opening = generated.png
    report("opening_qa", listing)
    evidence = vision.inspect(db, settings, tenant, data, opening, plan)
    if evidence["issues"]:
        control.write_private(hold_name(listing), evidence)
        return report("opening_rejected", listing, issues=evidence["issues"])
    approval = reviewed(listing, art, digest, evidence["sha256"], plan["openingSha"])
    direction = op.submit(db, auth, approval, opening)
    _check(direction["promptSha"] == plan["promptSha"])
    _check(await drive.available(tenant, listing))
    report("reserving", listing)
    op.submit(db, auth, approval, opening, execute=True)
    report("accepted", listing)

async def finish(db, tenant, auth, job):
    it = item(job)
    listing = job.listing_key
    if it["state"] not in ("operator_accepted", "operator_review") or not it.get("id"):
        return report("reconciliation_required", listing)
    a = reviewed(listing, it["artwork"], it["source"], it["hero"], it["direction"]["openingSha"])
    pack, remote, digest = source(db, tenant, job)
    _check(digest == a.source and it["direction"]["motion"] == v.story.MOTION)
    report("poll", listing, job=it["id"])
    mp4 = op.collect(db, auth, a)
    if mp4 is None:
        return
    _, current = op._locked(db, tenant, a)
    db.rollback()
    _check(current["sha256"] == sha256(mp4).hexdigest() and current["width"] == 720
           and current["height"] == 1280 and v.story.BOUNDS[0] <= current["durationSeconds"] <= v.story.BOUNDS[1])
    original = await drive.original(tenant, pack, remote, digest)
    report("visual_review", listing, job=it["id"])
    evidence = vision.inspect(db, get_settings(), tenant, original, mp4, current["direction"], video=True)
    _check(evidence["sha256"] == current["sha256"])
    grant(tenant)
    report("drive_transfer", listing, job=it["id"])
    saved = await drive.save(tenant, a, mp4)
    op._attach(db, tenant, a, current, visual=evidence, reviewDrive=saved)
    report("visual_hold" if evidence["issues"] else "drive_verified", listing, job=it["id"],
           issues=evidence["issues"])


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
        if marks:
            pilot = db.get(Job, (tenant, PILOT))
            if not pilot or not cleared(item(pilot)):
                return report("pilot_hold", PILOT, issues=(item(pilot).get("visual") or {}).get("issues", []) if pilot else [])
        if len(marks) >= BATCH_LIMIT:
            return report("budget_reached", starts=len(marks))
        _check(v.configured() and v.mode() == v.FIRST and bridge._continuous_gen_enabled()
               and bridge._video_aspect_phase() == "vertical_only")
        circuit = bridge.renderer_circuit(db, tenant)
        _check(not circuit["open"] and not circuit.get("probeRequired"))
        scope = config["listings"] if marks else [PILOT]
        rows = db.scalars(select(Job).where(Job.tenant_id == tenant, Job.listing_key.in_(scope),
            Job.status == "pending", Job.source_state == "ready_for_muse", Job.attempts == 0)
            .order_by(Job.picked_at, Job.listing_key)).all()
        for row in rows:
            if not hold_name(row.listing_key).exists() and eligible(db, tenant, row):
                return await start(db, tenant, token, row)
        report("waiting_for_sources" if marks else "pilot_blocked", starts=len(marks))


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
            report("safe_wait", error=tag)
    finally:
        os.close(lock)


def delay():
    try:
        state = control.read_private(folder().joinpath(STATUS))["state"]
    except FileNotFoundError:
        return 10
    return {"safe_wait": 300, "budget_reached": 3600, "pilot_hold": 1800, "pilot_blocked": 900,
            "waiting_for_sources": 600, "wallet_or_price_hold": 900, "reconciliation_required": 900,
            "poll": 25}.get(state, 15)


async def supervise():
    # Keep provider calls and visual inference off the API event loop and out of the key monitor.
    while True:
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
        except Exception:
            wait = 300
        await asyncio.sleep(wait)


if __name__ == "__main__":
    once()
