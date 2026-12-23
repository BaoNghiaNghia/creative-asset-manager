"""Wallet-funded single-take CAM video. Private Drive review, one reservation per product."""
from hashlib import sha256
import time

from sqlalchemy import select

from app.modules.etsy_spy import picked_fleet
from app.modules.etsy_spy.imagegen_drive import read_design_from_drive
from app.modules.muse_bridge import jenca_control as control
from . import jenca_portrait as op, jenca_single as single
from .jenca_portrait import Job, Command, Photo, v, _check

CAMPAIGN = "cam-vertical-auto-v1"
APPROVAL = CAMPAIGN + ".json"
MOTION = "CAM_JENCA_NATURAL_1"
CREDIT_SECONDS = 600
FRAME = (
    "One clearly adult wearer, front-facing, in the original setting. Both hands empty and "
    "resting at the sides below the ink. The entire print is clearly visible with fabric margins."
)
ACTION = "The wearer looks briefly to one side with just the eyes and head, keeping the chest facing us."
PAYOFF = "Looking back into the phone lens, the wearer gives one clear small nod."
OPENING = (
    "Extend this on-body photograph vertically into a native 9:16 first frame. Retain the original "
    "pixels of the shirt, lettering and graphic, including precise size, spelling and placement. "
    "Preserve identity, lighting and setting. " + FRAME + " Show the head, collar, full shirt and "
    "both hands to upper thighs. Frame the torso large and centered. Sharp detail in the ink, soft "
    "daylight, relaxed expression, gaze near the camera. " + v.story.BODY + v.story.RULE
)


def plan(job, theme):
    topic, occasion, scene = v.story.direction(theme, title=job.title, keyword=job.keyword,
                                              identity=f"{job.listing_key}:{job.artwork_sha256}")
    mood = "A quiet, reflective expression." if topic == "memorial" else "A small warm smile follows."
    prompt = (
        "One continuous 15-second real-time phone clip. A friend films at chest height. "
        "Natural small handheld drift left and gently back, constant distance and framing. "
        "0-6s: " + ACTION + " 6-12s: " + PAYOFF + " 12-15s: " + mood +
        " Arms stay relaxed down at the sides. Keep the entire shirt front centered, still and sharp. "
        "The original print stays identical, including every letter and ink edge. "
        "Soft audible ambience from the same location throughout. " + v.story.RULE
    )
    return dict(motion=MOTION, topic=topic, occasion=occasion, scene=scene, plannedCutsSeconds=[],
                openingSha=sha256(OPENING.encode()).hexdigest(), promptSha=sha256(prompt.encode()).hexdigest(),
                referenceImagePrompt=OPENING, prompt=prompt)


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
    pack, _, _ = batch.source(db, tenant, job)
    photo = db.scalars(select(Photo).where(Photo.tenant_id == tenant, Photo.listing_key == job.listing_key,
        Photo.design_sha256 == job.artwork_sha256, Photo.garment_code == "C1717", Photo.placement == "front",
        Photo.slot == 1, Photo.pack_id == pack, picked_fleet.active_image(tenant))).one()
    return pack, photo.drive_file_id, photo.output_sha256


async def main_bytes(tenant, ref):
    pack, remote, digest = ref
    data = await read_design_from_drive(tenant_id=tenant, asset_id=f"{pack}:listing-01:original",
        remote_id=remote, sha256=digest, max_bytes=24*1024*1024)
    _check(sha256(data).hexdigest() == digest)
    return data


def verified(it):
    video = it.get("sha256")
    file = it.get("reviewDrive") or {}
    visual = it.get("visual") or {}
    return bool(it.get("campaign") == CAMPAIGN and it.get("state") == "operator_review" and it.get("id")
                and it.get("direction", {}).get("motion") == MOTION and it.get("model") == v.MODEL
                and file.get("storageVerified") is True and file.get("drive_file_id")
                and file.get("qaStatus") == "pending_review" and visual.get("samples") == 90
                and visual.get("issues") == [] and video and video == file.get("sha256") == visual.get("sha256")
                and it.get("main") and it["main"] == visual.get("main"))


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
        listings.add(mark["listing"])
        artwork.add(mark["artwork"])
        if mark["pilot"] is True:
            pilots.append(it)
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
           and a.artwork not in artwork and pending is None and (pilot is None or verified(pilot))
           and type(quote) is int and quote > 0 and main_photo(db, tenant, job)[2] == a.main)
    return {"pilot": pilot is None, "main": a.main, "reserved": quote}


async def advance(db, tenant, auth):
    from . import jenca_batch as batch
    grant(tenant)
    listings, artwork, pilot, pending = snapshot(db, tenant)
    if pending is not None:
        return await batch.finish(db, tenant, auth, pending)
    if pilot is not None and not verified(pilot):
        return batch.report("pilot_hold", pilot["listing"], job=pilot.get("id"), starts=len(listings),
                            issues=(pilot.get("visual") or {}).get("issues", []))
    _check(v.configured() and v.mode() == v.FIRST and op.bridge._continuous_gen_enabled()
           and op.bridge._video_aspect_phase() == "vertical_only")
    circuit = op.bridge.renderer_circuit(db, tenant)
    _check(not circuit["open"] and not circuit.get("probeRequired"))
    status = batch.previous()
    if batch.remaining(status, int(time.time())):
        return
    # Skip previously attempted listings even if a later CAM reset replaced the job receipt.
    older = select(Command.listing_key).where(Command.tenant_id == tenant,
        Command.listing_key.is_not(None), Command.details[op.MARK]["campaign"].as_string().is_not(None))
    rows = db.scalars(select(Job).where(Job.tenant_id == tenant, Job.status == "pending",
        Job.listing_key.not_in(older),
        Job.source_state == "ready_for_muse", Job.attempts == 0, Job.listing_key != single.PILOT)
        .order_by(Job.picked_at, Job.listing_key)).all()
    for row in rows:
        if (row.listing_key in listings or row.artwork_sha256 in artwork or
                batch.hold_name(row.listing_key).exists() or not batch.eligible(db, tenant, row)):
            continue
        return await batch.start(db, tenant, auth, row, automatic=True)
    batch.report("waiting_for_sources", starts=len(listings), candidates=len(rows))
