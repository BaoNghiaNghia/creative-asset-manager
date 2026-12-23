"""Single-take backfill policy and one explicitly approved, non-replayable pilot retake."""
from hashlib import sha256
import os

from sqlalchemy import select

from app.modules.etsy_spy.sms_listing_idea_lifecycle import render_blocked
from . import jenca_portrait as op
from .jenca_portrait import _check, bridge, v

MOTION = "CAM_JENCA_SINGLE_TAKE_1"
KEY = "singleTakePilotV1"
PILOT = "4634935374"
FIRST_ID = "9390"
FIRST_SHA = "a758e167ae1c16817596931b1016408d95fc08e124571b4d47098a5a2c9e1575"
HERO = "eeee3881f31788a394ecc18838aa7d4b9075d59728223d51a0a32de4714165d6"


def beats(scene):
    if scene == "romance":
        return ("She looks down at the red rose, smiles, and gently lifts it a few inches to the side "
                "using only her RIGHT hand (screen LEFT). Keep that fist on the stem, always outside "
                "her torso, below shoulder height. Her LEFT arm stays down on screen RIGHT.",
                "She looks back at the lens and gives a warm little nod. The same hand lowers the rose "
                "back to exactly its starting position. Both hands remain visible, far apart.")
    entry = v.story.SCENES[scene]
    return entry.event, entry.payoff


def brief(job, theme):
    plan = v.story.plan(job, theme)
    scene = plan["scene"]
    action, ending = beats(scene)
    prompt = (
        "ONE UNBROKEN TAKE. A single real-time 15s 9:16 phone recording starting from this exact frame. "
        "Maintain the same medium shot from above the head through both hands. Gentle natural handheld "
        "sway only. Keep initial distance. No cut, transition, dissolve, overlay, zoom, insert or reframing. "
        "Always face the camera. Keep the ENTIRE original chest print legible with margins at all times. "
        "Do not change any letters, colors, shapes, placement or scale. Keep hands and objects outside the art. "
        "Keep each prop on its starting side in the original hand. No hand changes or crossing the torso. "
        + v.story.BODY + action + " " + ending + " Location sound only: " + v.story.SCENES[scene].audio
        + " No music or captions. " + v.story.RULE)
    direction = {key: plan[key] for key in ("scene", "openingSha", "topic", "occasion")}
    direction.update(motion=MOTION, plannedCutsSeconds=[], promptSha=sha256(prompt.encode()).hexdigest())
    return prompt, direction


def allowed(old):
    return (old.get("id") == FIRST_ID and old.get("campaign") == op.BATCH
            and old.get("listing") == PILOT and old.get("state") == "operator_review"
            and old.get("hero") == HERO and old.get("sha256") == FIRST_SHA
            and (old.get("reviewDrive") or {}).get("sha256") == FIRST_SHA
            and (old.get("reviewDrive") or {}).get("storageVerified") is True
            and bool((old.get("visual") or {}).get("issues")) and KEY not in old)


def lock(db, tenant, a):
    bridge._serialize_video_command_claim(db, tenant)
    commands = db.scalars(select(op.Command).where(op.Command.tenant_id == tenant,
        op.Command.listing_key == PILOT, op.Command.status.in_(("pending", "claimed")))
        .with_for_update().execution_options(populate_existing=True)).all()
    _check(len(commands) == 1)
    c = commands[0]
    j, old = op._locked(db, tenant, a)
    r = j.output_receipts or {}
    d = c.details or {}
    _check(allowed(old) and KEY not in d and j.listing_key == a.listing == PILOT and a.hero == HERO
           and j.status == c.status == "pending" and j.attempts == c.attempts == 0
           and c.command_id == old["command"] and c.artwork_sha256 == a.artwork
           and c.phase == c.action == "create_video" and j.source_state == "ready_for_muse"
           and (d.get(op.MARK) or {}).get("campaign") == op.BATCH
           and not any((j.lease_hash, j.lease_expires_at, c.lease_hash, c.lease_expires_at))
           and not any(r.get(k) for k in ("videos", "drive_uploads", "videoWorkScope",
                       "gatewayProviderSubmissions", "videoCapabilityHold", "artworkVersionHistory"))
           and not bridge._gateway_record(d) and not bridge._gateway_record(r)
           and not d.get("gatewayProviderSubmissions") and not bridge.skips.active(j)
           and not bridge.skips.park_active(j) and not bridge._automation_soft_hold_active(r)
           and not bridge._render_retry_wait_seconds(r) and not render_blocked(db, tenant, PILOT)
           and bridge.latest_artwork.current(db, tenant, j) and not bridge._verified_video_ratios(j)
           and bridge._job_required_aspects(j) == [op.RATIO] and v.configured() and v.mode() == v.FIRST
           and bridge._continuous_gen_enabled() and bridge._video_aspect_phase() == "vertical_only")
    circuit = bridge.renderer_circuit(db, tenant)
    _check(not circuit["open"] and not circuit.get("probeRequired"))
    op._photo(db, tenant, a)
    candidate = bridge._story_candidate_v33(j)
    _check(candidate and candidate["creativePolicy"] == bridge.LITE_POLICY)
    prompt, direction = brief(j, candidate["storyTheme"])
    _check(direction["openingSha"] == a.opening_sha and direction["scene"] == "romance")
    return c, j, old, prompt, direction


def submit(db, auth, a, image, *, execute=False):
    from . import jenca_batch as batch
    tenant = op._authorize(auth, a)
    _check(a.collar_clear and a.limbs_natural and a.scene_matches and sha256(image).hexdigest() == HERO)
    _, _, before, prompt, direction = lock(db, tenant, a)
    db.rollback()
    if execute is not True:
        return direction
    api = v.mcp.Jenca(v.render_key())
    cap = min(op.MAX_QUOTE, int(os.environ["CAM_JENCA_MAX_CREDITS"]))
    args, price = api.prepare(v.MODEL, op.RATIO, cap, image, "image/png", prompt)
    c, j, old, current, check = lock(db, tenant, a)
    _check(type(price) is int and 0 < price <= cap and before == old and current == prompt and check == direction)
    _check(batch.grant(tenant).get("pilotRetakeOf") == FIRST_ID and len(batch.ledger(db, tenant)) == 1)
    mark = dict(campaign=op.BATCH, listing=PILOT, previous=FIRST_ID, reserved=op.MAX_QUOTE, hero=a.hero)
    c.details = {**c.details, KEY: mark}
    intent = dict(mark, direction=direction, model=v.MODEL, at=bridge._utc().isoformat(),
                  state="operator_submitting", quotedCredits=price)
    op.v._save(db, j, op.RATIO, {**old, KEY: intent})
    new_id = api.create(args)
    op._attach(db, tenant, a, {**old, KEY: intent}, **{KEY: dict(intent, state="operator_accepted", id=new_id)})
    return new_id
