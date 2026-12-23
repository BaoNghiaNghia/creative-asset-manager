"""Wallet-funded single-take CAM video. Private Drive review, one reservation per product."""
from datetime import datetime
from hashlib import sha256
import time

from sqlalchemy import select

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
BACKUP = "xai/grok-imagine-video"
BACKUP_SECONDS = 3600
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


def reviewed_copy(it):
    video = it.get("sha256")
    file = it.get("reviewDrive") or {}
    visual = it.get("visual") or {}
    return bool(it.get("campaign") == CAMPAIGN and it.get("state") == "operator_review" and it.get("id")
                and it.get("direction", {}).get("motion") == MOTION and it.get("model") == v.MODEL
                and file.get("storageVerified") is True and file.get("drive_file_id")
                and file.get("qaStatus") == "pending_review" and visual.get("samples") == 90
                and video and video == file.get("sha256") == visual.get("sha256")
                and it.get("main") and it["main"] == visual.get("main"))


def verified(it):
    return reviewed_copy(it) and it["visual"].get("issues") == []


# Owner rollout on 23 December. Keep this completed pilot quarantined, with its
# original QA result. It cannot be published, relabelled as passed or rendered again.
HELD_PILOT = ("1664806389", "9403", "d253954f126e81d94fdbf4b0f4773a3503841e470f12f69922cb80d32690b7e6")


def rollout_ready(pilot):
    if verified(pilot):
        return True
    return (reviewed_copy(pilot) and pilot.get("pilot") is True
            and (pilot["listing"], pilot["id"], pilot["sha256"]) == HELD_PILOT
            and pilot["visual"].get("method") == "cam_visual_v2"
            and pilot["visual"].get("issues") == ["design", "unbroken", "handheld"])


def choose_model(pilot, history, now):
    if (not pilot or not rollout_ready(pilot) or
            (pilot.get("listing"), pilot.get("id"), pilot.get("sha256")) != HELD_PILOT):
        return v.MODEL
    if len(history) != 3 or not all(
            row.get("model") == v.MODEL and row.get("state") == "operator_failed"
            and row.get("failure") == "provider_failed" and row.get("id")
            and row.get("failureKind") not in ("credit", "content", "reference", "settings")
            for row in history):
        return v.MODEL
    last = history[0]
    stamp = last.get("failedAt") or int(datetime.fromisoformat(last["at"]).timestamp())
    return BACKUP if 0 <= now - stamp < BACKUP_SECONDS else v.MODEL


def pick_model(db, tenant, listings, pilot):
    if not pilot or pilot.get("id") != HELD_PILOT[1] or len(listings) < 4:
        return v.MODEL
    journal = Job.output_receipts[v.JOURNAL][op.RATIO]
    history = db.scalars(select(journal).where(
        Job.tenant_id == tenant, Job.listing_key.in_(listings),
        journal["campaign"].as_string() == CAMPAIGN,
        journal["model"].as_string() == v.MODEL
    ).order_by(journal["at"].as_string().desc()).limit(3)).all()
    return choose_model(pilot, history, int(time.time()))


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
               and it.get("model") in (v.MODEL, BACKUP)
               and (not mark["pilot"] or it["model"] == v.MODEL))
        listings.add(mark["listing"])
        artwork.add(mark["artwork"])
        if mark["pilot"] is True:
            pilots.append(it)
        if it.get("state") == "operator_failed":
            _check(it.get("id") and it.get("pilot") is False and not it.get("sha256")
                   and it.get("failure") == "provider_failed")
            continue  # Retain both reservations, never repeat or release this product.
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
    model = pick_model(db, tenant, listings, pilot)
    _check(getattr(a, "model", v.MODEL) == model)
    return {"pilot": pilot is None, "main": a.main, "reserved": quote,
            **({"model": BACKUP} if model == BACKUP else {})}


def backoff_after_failures(db, tenant, listings, now, model=v.MODEL):
    """Space new products after consecutive final failures. Never replay a prior job."""
    from . import jenca_batch as batch
    if not listings:
        return False
    journal = Job.output_receipts[v.JOURNAL][op.RATIO]
    recent = db.scalars(select(journal).where(
        Job.tenant_id == tenant, Job.listing_key.in_(listings),
        journal["campaign"].as_string() == CAMPAIGN
    ).order_by(journal["at"].as_string().desc()).limit(3)).all()
    if not recent or recent[0].get("state") != "operator_failed":
        return False
    last = recent[0]
    kind = last.get("failureKind")
    if last.get("model", v.MODEL) != model and kind != "credit":
        return False  # An outage on Lite need not delay the first approved backup.
    consecutive = len(recent) == 3 and all(x.get("state") == "operator_failed" for x in recent)
    if not consecutive and kind != "credit":
        return False
    failed = last.get("failedAt") or int(datetime.fromisoformat(last["at"]).timestamp())
    wait = failed + CREDIT_SECONDS - now
    if wait <= 0:
        return False
    db.rollback()
    if kind is None:
        # Pre-upgrade terminal records did not include the cause. Read status only.
        try:
            job = v.mcp.Jenca(v.render_key()).job_status(last["id"], model)
            kind = v.mcp.failure_kind(job) if job["status"] == "failed" else "unknown"
        except (v.mcp.Unavailable, v.mcp.Rejected, v.mcp.Refusal, ValueError, KeyError, TypeError):
            kind = "unknown"
    batch.report("waiting_for_credit" if kind == "credit" else "provider_backoff",
                 last["listing"], job=last["id"], reason=kind, wait=wait)
    return True


async def advance(db, tenant, auth):
    from . import jenca_batch as batch
    grant(tenant)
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
    model = pick_model(db, tenant, listings, pilot)
    if backoff_after_failures(db, tenant, listings, int(time.time()), model):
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
                batch.opening_blocked(row.listing_key) or not batch.eligible(db, tenant, row)):
            continue
        return await batch.start(db, tenant, auth, row, automatic=True, model=model)
    batch.report("waiting_for_sources", starts=len(listings), candidates=len(rows))
