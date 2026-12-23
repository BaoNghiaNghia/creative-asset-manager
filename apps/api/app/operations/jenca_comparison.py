"""Isolated operator comparison against five reviewed originals. Never a scheduled job."""
import hashlib
import os

from sqlalchemy import select

from app.modules.etsy_spy.sms_listing_idea_lifecycle import render_blocked
from app.operations.jenca_portrait import (
    Approval, Command, Job, MARK, RATIO, _authorize, _check, _photo, bridge, v,
)

CAMPAIGN = "cam-ugc-20261223"
JOURNAL = "jencaUgcComparison20261223"
# Reviewed product/previous provider ID and verified scene, never inferred from a free-form title.
CASES = {
    "4421186722": ("8788", "books"),
    "1835686325": ("8974", "romance"),
    "4641257484": ("8801", "faith"),
    "4641316349": ("8798", "game"),
    "4622453799": ("8803", "memorial"),
}
CAP = 480
LIMIT = 2400


Review = Approval


def _case(a):
    _check(a.campaign == CAMPAIGN and a.listing in CASES and a.scene_matches is True)
    return CASES[a.listing]


def _load(db, tenant, a):
    old_id, _ = _case(a)
    bridge._serialize_video_command_claim(db, tenant)
    rows = db.scalars(select(Command).where(
        Command.tenant_id == tenant, Command.listing_key == a.listing,
        Command.status.in_(("pending", "claimed"))).with_for_update()
        .execution_options(populate_existing=True)).all()
    _check(len(rows) == 1)
    cmd = rows[0]
    job = db.scalar(select(Job).where(
        Job.tenant_id == tenant, Job.listing_key == a.listing, Job.artwork_sha256 == a.artwork
    ).with_for_update().execution_options(populate_existing=True))
    _check(job and cmd.artwork_sha256 == a.artwork)
    receipts, details = job.output_receipts or {}, cmd.details or {}
    old = (receipts.get(v.JOURNAL) or {}).get(RATIO) or {}
    _check(old.get("state") == "operator_review" and str(old.get("id")) == old_id
           and old.get("command") == cmd.command_id and old.get("artwork") == a.artwork
           and old.get("source") == a.source and old.get("hero") != a.hero
           and old.get("sha256") and old.get("model") == v.MODEL
           and (details.get(MARK) or {}).get("hero") == old.get("hero"))
    return cmd, job, receipts, details


def _check_budget(marks, a, quote):
    _check(type(quote) is int and 0 < quote <= CAP and
           (len(marks) + 1) * CAP <= LIMIT)
    for entry in marks:
        _check(entry["listing"] != a.listing and entry["hero"] != a.hero
               and entry["artwork"] != a.artwork and entry["reserved"] == CAP)


def _candidate(db, tenant, a, quote):
    cmd, job, r, d = _load(db, tenant, a)
    _check(cmd.phase == cmd.action == "create_video" and cmd.status == job.status == "pending"
           and cmd.attempts == job.attempts == 0 and job.source_state == "ready_for_muse"
           and not any((cmd.lease_hash, cmd.lease_expires_at, job.lease_hash, job.lease_expires_at))
           and JOURNAL not in d and JOURNAL not in r and d.get("requiredVideoAspectRatios") == [RATIO]
           and not any(r.get(k) for k in ("videos", "drive_uploads", "hero_sources", "story_action_v1",
                                           "videoWorkScope", "videoCapabilityHold", "gatewayProviderSubmissions"))
           and not bridge._gateway_record(r) and not bridge._gateway_record(d)
           and not d.get("gatewayProviderSubmissions") and not bridge._verified_video_ratios(job)
           and bridge._job_required_aspects(job) == [RATIO]
           and bridge.latest_artwork.current(db, tenant, job)
           and not bridge.skips.active(job) and not bridge.skips.park_active(job)
           and not bridge._automation_soft_hold_active(r) and not bridge._render_retry_wait_seconds(r)
           and not render_blocked(db, tenant, a.listing) and not bridge._fresh_action_story_v1(job)
           and v.configured() and v.mode() == v.FIRST and bridge._continuous_gen_enabled()
           and bridge._video_aspect_phase() == "vertical_only")
    circuit = bridge.renderer_circuit(db, tenant)
    _check(not circuit["open"] and not circuit.get("probeRequired"))
    _photo(db, tenant, a)
    story = bridge._story_candidate_v33(job)
    _check(story and story["creativePolicy"] == bridge.LITE_POLICY)
    ledger = db.scalars(select(Command.details).where(
        Command.tenant_id == tenant, Command.details[JOURNAL]["campaign"].as_string() == CAMPAIGN
    ).limit(len(CASES))).all()
    _check_budget([row[JOURNAL] for row in ledger], a, quote)
    plan = v.story.plan(job, story["storyTheme"], reviewed_scene=_case(a)[1])
    _check(plan["openingSha"] == a.opening_sha)
    return cmd, job, plan


def _attach(db, tenant, a, expected, **changes):
    cmd, job, r, d = _load(db, tenant, a)
    _check(r.get(JOURNAL) == expected and expected["hero"] == a.hero
           and expected["command"] == cmd.command_id and d[JOURNAL]["hero"] == a.hero)
    job.output_receipts = {**r, JOURNAL: {**expected, **changes}}
    db.commit()


def submit(db, authorization, a, image, *, execute=False):
    tenant = _authorize(authorization, a)
    _case(a)
    _check(a.collar_clear is True and a.limbs_natural is True)
    source = v.validate_hero_image(image, "vertical", "image/png")
    _check(source["sha256"] == a.hero and (source["width"], source["height"]) == (720, 1280))
    cmd, _, plan = _candidate(db, tenant, a, CAP)
    command_id = cmd.command_id
    db.rollback()
    if execute is not True:
        return plan
    api = v.mcp.Jenca(v.render_key())
    cap = min(CAP, int(os.environ["CAM_JENCA_MAX_CREDITS"]))
    args, quote = api.prepare(v.MODEL, RATIO, cap, image, "image/png", plan["prompt"])
    cmd, job, check = _candidate(db, tenant, a, quote)
    _check(cmd.command_id == command_id and check == plan and quote <= cap)
    mark = dict(campaign=CAMPAIGN, listing=a.listing, artwork=a.artwork, hero=a.hero, reserved=CAP)
    intent = {**mark, "command": command_id, "source": a.source, "previous": _case(a)[0],
              "direction": {k: val for k, val in plan.items() if k not in ("prompt", "referenceImagePrompt")},
              "model": v.MODEL, "quotedCredits": quote, "at": bridge._utc().isoformat(),
              "state": "submitting"}
    cmd.details = {**cmd.details, JOURNAL: mark}
    job.output_receipts = {**job.output_receipts, JOURNAL: intent}
    db.commit()
    job_id = api.create(args)
    _attach(db, tenant, a, intent, state="accepted", id=job_id)
    return job_id


def collect(db, authorization, a):
    tenant = _authorize(authorization, a)
    _, _, r, _ = _load(db, tenant, a)
    item = r.get(JOURNAL) or {}
    _check(item.get("state") in ("accepted", "operator_review") and item.get("id")
           and item.get("hero") == a.hero and item.get("model") == v.MODEL
           and item.get("campaign") == CAMPAIGN)
    db.rollback()
    data = v.mcp.Jenca(v.render_key()).poll(item["id"], v.MODEL)
    if data is None:
        return None
    digest = hashlib.sha256(data).hexdigest()
    meta = v.validate_mp4(data, "vertical")
    lo, hi = v.story.BOUNDS
    _check(item.get("sha256", digest) == digest and (meta["width"], meta["height"]) == (720, 1280)
           and lo <= meta["durationSeconds"] <= hi)
    if item["state"] == "accepted":
        _attach(db, tenant, a, item, state="operator_review", sha256=digest,
                width=meta["width"], height=meta["height"], durationSeconds=meta["durationSeconds"])
    return data
