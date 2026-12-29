"""Bounded, server-local Jenca operation for individually reviewed Picked photos.

No public route, Muse identity, synthetic worker event or delivery approval.
The operator receives a candidate for review, never a verified Drive receipt.
"""
from dataclasses import dataclass
import hashlib
import os
import re

from sqlalchemy import select

from app.modules.etsy_spy import picked_fleet
from app.modules.muse_bridge import jenca_pack
from app.modules.etsy_spy.model import EtsySpyListingImage as Photo
from app.modules.muse_bridge import jenca_video as v, router as bridge
from app.modules.muse_bridge.model import CamMuseCommand as Command, CamMuseJob as Job

RATIO = v.story.ASPECT
MARK = "jencaOperatorReservationV1"
MAX_JOBS = 37
MAX_QUOTE = 480
MAX_CREDITS = 17760
BATCH = "cam-vertical-20261223-v2"
BATCH_LIMIT = 27
PLACEMENTS = ("front", "back", "left_chest", "right_chest")


@dataclass(frozen=True)
class Approval:
    campaign: str
    listing: str
    artwork: str
    source: str
    hero: str
    adult: bool
    print_matches: bool
    opening_sha: str = ""
    scene_matches: bool = False
    collar_clear: bool = False
    limbs_natural: bool = False
    main: str = ""
    model: str = v.MODEL
    retry_of: str = ""
    story_variant: int = 0
    garment_code: str = "C1717"


def _check(ok):
    v.require(ok, "portrait_review_required")


def _authorize(authorization, a):
    from . import jenca_auto as auto
    tenant = bridge._operator(authorization)
    _check(a.model == v.MODEL or (a.campaign == auto.CAMPAIGN and a.model in auto.MODELS))
    _check(re.fullmatch(r"[a-z0-9-]{8,64}", a.campaign)
           and bridge.LISTING_ID.fullmatch(a.listing)
           and a.garment_code in ("C1717", "G180", "G185", "G500")
           and a.adult is True and a.print_matches is True
           and all(re.fullmatch("[0-9a-f]{64}", value) for value in (a.hero, a.source, a.artwork))
           and len({a.hero, a.source, a.artwork}) == 3)
    return tenant


def _check_budget(rows, approval, quote):
    _check(type(quote) is int and 0 < quote <= MAX_QUOTE and len(rows) < MAX_JOBS)
    if approval.campaign == BATCH:
        _check(len(rows) < BATCH_LIMIT)
    spent = 0
    for row in rows:
        _check(row["listing"] != approval.listing and row["artwork"] != approval.artwork
               and row["hero"] != approval.hero and type(row["reserved"]) is int
               and 0 < row["reserved"] <= MAX_QUOTE)
        spent += row["reserved"]
    _check(spent + MAX_QUOTE <= MAX_CREDITS)


def _photo(db, tenant, a):
    from . import jenca_auto as auto
    sku = getattr(a, "garment_code", "C1717") or "C1717"
    gkw = {"garment_code": sku} if sku != "C1717" else {}
    placements = PLACEMENTS if a.campaign == auto.CAMPAIGN else ("front",)
    _check(jenca_pack.complete(db, tenant, a.listing, a.artwork, lock=True, **gkw))
    rows = db.scalars(select(Photo).where(
        Photo.tenant_id == tenant, Photo.listing_key == a.listing, Photo.slot.in_((1, 4)),
        Photo.design_sha256 == a.artwork, Photo.placement.in_(placements),
        Photo.garment_code == sku, picked_fleet.active_image(tenant))).all()
    _check(len(rows) == 2 and {row.slot for row in rows} == {1, 4}
           and rows[0].pack_id == rows[1].pack_id
           and rows[0].placement == rows[1].placement
           and any(row.slot == 4 and row.output_sha256 == a.source for row in rows))
    return rows[0].placement


def _photo_source(db, tenant, a):
    from . import jenca_auto as auto
    sku = getattr(a, "garment_code", "C1717") or "C1717"
    gkw = {"garment_code": sku} if sku != "C1717" else {}
    if a.campaign != auto.CAMPAIGN:
        return _photo(db, tenant, a), "drive_slot4", "", ""
    if jenca_pack.complete(db, tenant, a.listing, a.artwork, lock=True, **gkw):
        return (
            _photo(db, tenant, a),
            "drive_slot4",
            "",
            auto.pack_stock_renderer(db, tenant, a.listing, a.artwork, lock=True, **gkw),
        )
    bundle = auto.resolve_auto_source(db, tenant, a.listing, a.artwork, lock=True, **gkw)
    _check(bundle is not None and bundle.placement in PLACEMENTS and bundle.source_sha == a.source)
    return bundle.placement, bundle.source_kind, bundle.garment_color, bundle.stock_renderer


def _candidate(db, tenant, a, quote):
    # Same transaction lock and row order as ordinary video command claims.
    bridge._serialize_video_command_claim(db, tenant)
    cmds = db.scalars(select(Command).where(
        Command.tenant_id == tenant, Command.listing_key == a.listing,
        Command.status.in_(("pending", "claimed"))).with_for_update()
        .execution_options(populate_existing=True)).all()
    _check(len(cmds) == 1)
    cmd = cmds[0]
    job = db.scalar(select(Job).where(Job.tenant_id == tenant, Job.listing_key == a.listing)
                    .with_for_update().execution_options(populate_existing=True))
    _check(job and cmd.phase == cmd.action == "create_video"
           and cmd.status == job.status == "pending" and cmd.attempts == job.attempts == 0
           and job.artwork_sha256 == cmd.artwork_sha256 == a.artwork
           and not any((cmd.lease_hash, cmd.lease_expires_at, job.lease_hash, job.lease_expires_at))
           and v.configured() and v.mode() == v.FIRST
           and bridge._continuous_gen_enabled() and bridge._video_aspect_phase() == "vertical_only")
    if a.retry_of:
        from . import jenca_auto as auto
        _check(a.campaign == auto.CAMPAIGN)
        auto.grant(tenant)
        listings, _, pilot, pending = auto.snapshot(db, tenant)
        _check(pilot and pilot.get("id") == auto.HELD_PILOT[1] and pending is None
               and auto.rollout_ready(pilot) and a.model == auto.pick_model(db, tenant, listings, pilot))
        auto.archive_refund(job, cmd, a.retry_of)
        db.flush()  # Same transaction as the new intent. A failed check restores the old mark.
    from . import jenca_auto as auto
    receipts, details = job.output_receipts or {}, cmd.details or {}
    forbidden = (
        v.JOURNAL, "videos", "drive_uploads", "hero_sources", "story_action_v1",
        "videoWorkScope", "videoCapabilityHold", "gatewayProviderSubmissions",
        *(() if a.campaign == auto.CAMPAIGN else ("artworkVersionHistory",)),
    )
    _check(not any(receipts.get(k) for k in forbidden)
        and not bridge._gateway_record(receipts) and not bridge._gateway_record(details)
        and not details.get("gatewayProviderSubmissions") and not details.get(MARK)
        and details.get("requiredVideoAspectRatios") == [RATIO]
        and not bridge._verified_video_ratios(job)
        and bridge._job_required_aspects(job) == [RATIO]
        and (auto.auto_phase_ready(db, tenant, job, cmd)
             if a.campaign == auto.CAMPAIGN
             else bridge._eligible_phase(db, tenant, job, cmd) == "create_video")
        and not bridge._fresh_action_story_v1(job))
    circuit = bridge.renderer_circuit(db, tenant)
    _check(not circuit["open"] and not circuit.get("probeRequired"))
    placement, source_kind, garment_color, stock_renderer = _photo_source(db, tenant, a)
    candidate = bridge._story_candidate_v33(job)
    _check(candidate and candidate["creativePolicy"] == bridge.LITE_POLICY)
    from . import jenca_auto as auto
    if a.campaign == auto.CAMPAIGN:
        auto.grant(tenant)
        sku = getattr(a, "garment_code", "C1717") or "C1717"
        gkw = {"garment_code": sku} if sku != "C1717" else {}
        _check((details.get("garmentCode") or "C1717") == sku)
        _check(re.fullmatch("[0-9a-f]{64}", a.main) and auto.main_photo(db, tenant, job)[2] == a.main)
        direction = auto.plan(
            job,
            candidate["storyTheme"],
            tenant=tenant,
            main_sha=a.main,
            placement=placement,
            source_kind=source_kind,
            garment_color=garment_color,
            stock_renderer=stock_renderer,
            story_variant=a.story_variant,
            **gkw,
        )
        prompt = direction.pop("prompt")
        direction.pop("referenceImagePrompt")
        return cmd, job, prompt, direction
    ledger = db.scalars(select(Command.details).where(
        Command.tenant_id == tenant,
        Command.details[MARK]["campaign"].as_string() == a.campaign).limit(MAX_JOBS)).all()
    _check_budget([row[MARK] for row in ledger], a, quote)
    script, direction = v.story.brief(candidate["storyTheme"], title=job.title,
        keyword=job.keyword, identity=f"{a.listing}:{a.artwork}")
    if a.campaign == BATCH:
        from .jenca_single import brief
        script, direction = brief(job, candidate["storyTheme"])
    return cmd, job, script, direction


def submit(db, authorization, approval, image, *, execute=False, live_quote=None):
    a = approval
    tenant = _authorize(authorization, a)
    source = v.validate_hero_image(image, "vertical", "image/png")
    _check(source["sha256"] == a.hero and (source["width"], source["height"]) == (720, 1280))
    cmd, checked_job, script, direction = _candidate(db, tenant, a, MAX_QUOTE)
    if a.retry_of:
        from . import jenca_auto as auto
        original = checked_job.output_receipts[auto.REFUND]
    _check(a.scene_matches is True and a.opening_sha == direction["openingSha"]
           and a.collar_clear is True and a.limbs_natural is True)
    command_id = cmd.command_id
    db.rollback()
    if execute is not True:
        return direction
    if a.retry_of:
        remote = v.mcp.Jenca(v.render_key()).job_status(a.retry_of, original["model"])
        _check(auto.refund_matches(original, remote))
    api = v.mcp.Jenca(v.render_key())
    cap = min(MAX_QUOTE, int(os.environ["CAM_JENCA_MAX_CREDITS"]))
    from . import jenca_auto as auto
    if a.campaign == auto.CAMPAIGN:
        _check(a.model in auto.SUBMIT_MODELS)
        _check(type(live_quote) is int and live_quote > 0)
        cap = live_quote  # Hold a price rise during image review until the next live check.
    args, quote = api.prepare(a.model, RATIO, cap, image, "image/png", script)
    if a.model != v.MODEL:
        _check(not args or args.get("model") == a.model)
    cmd, job, current, _ = _candidate(db, tenant, a, quote)
    _check(command_id == cmd.command_id and current == script and quote <= cap)
    if a.retry_of:
        _check(job.output_receipts[auto.REFUND] == original)
    if a.campaign == BATCH:
        from .jenca_batch import authorize_start
        authorize_start(db, tenant, a, quote)
    sku = getattr(a, "garment_code", "C1717") or "C1717"
    mark = dict(campaign=a.campaign, listing=a.listing, artwork=a.artwork,
                hero=a.hero, reserved=MAX_QUOTE,
                **({"garmentCode": sku} if sku != "C1717" else {}))
    if a.campaign == auto.CAMPAIGN:
        mark.update(auto.authorize(db, tenant, a, quote, job))
    cmd.details = {**cmd.details, MARK: mark}
    intent = {**mark, "command": command_id, "source": a.source, "direction": direction,
              "model": a.model, "profile": v.story.VERSION, "quotedCredits": quote,
              "openingReview": {"collar": True, "limbs": True, "sha256": a.hero},
              "at": bridge._utc().isoformat(), "state": "operator_submitting"}
    v._save(db, job, RATIO, intent)  # commit both records before the sole paid call
    try:
        job_id = api.create(args)
    except v.mcp.Rejected as exc:
        if a.campaign != auto.CAMPAIGN or exc.status != 402:
            raise
        auto.record_decline(db, tenant, a, intent, mark, exc.delay)
        raise v.mcp.PreflightHold.provider(exc) from None
    _attach(db, tenant, a, intent, state="operator_accepted", id=job_id)
    return direction


def _locked(db, tenant, a):
    sku = getattr(a, "garment_code", "C1717") or "C1717"
    job = db.scalar(select(Job).where(
        Job.tenant_id == tenant, Job.listing_key == a.listing, Job.artwork_sha256 == a.artwork
    ).with_for_update().execution_options(populate_existing=True))
    _check(job)
    item = ((job.output_receipts or {}).get(v.JOURNAL) or {}).get(RATIO) or {}
    _check(item.get("campaign") == a.campaign and item.get("hero") == a.hero
           and item.get("source") == a.source and item.get("model") == a.model
           and item.get("artwork") == a.artwork and item.get("listing") == a.listing
           and (item.get("garmentCode") or "C1717") == sku)
    return job, item


def _locked_listing(db, tenant, listing, a):
    sku = getattr(a, "garment_code", "C1717") or "C1717"
    job = db.scalar(select(Job).where(
        Job.tenant_id == tenant, Job.listing_key == listing
    ).with_for_update().execution_options(populate_existing=True))
    _check(job)
    item = ((job.output_receipts or {}).get(v.JOURNAL) or {}).get(RATIO) or {}
    _check(item.get("campaign") == a.campaign and item.get("hero") == a.hero
           and item.get("source") == a.source and item.get("model") == a.model
           and item.get("artwork") == a.artwork and item.get("listing") == a.listing
           and (item.get("garmentCode") or "C1717") == sku)
    return job, item


def _attach(db, tenant, a, expected, **changes):
    job, item = _locked(db, tenant, a)
    _check(item == expected)
    v._save(db, job, RATIO, {**item, **changes})


def _attach_listing(db, tenant, listing, a, expected, **changes):
    job, item = _locked_listing(db, tenant, listing, a)
    _check(item == expected)
    v._save(db, job, RATIO, {**item, **changes})


def collect(db, authorization, approval):
    """Poll only the saved task. No create path, even after an unknown error."""
    a = approval
    tenant = _authorize(authorization, a)
    _, item = _locked(db, tenant, a)
    _check(item["state"] in ("operator_accepted", "operator_review") and item.get("id"))
    db.rollback()
    data = v.mcp.Jenca(v.render_key()).poll(item["id"], a.model)
    if data is None:
        return None
    metadata = v.validate_mp4(data, "vertical")
    from . import jenca_auto as auto, jenca_inspection as vision
    music_extra = {}
    if a.campaign == auto.CAMPAIGN:
        pinned = (
            item["music"]
            if isinstance(item.get("music"), dict)
            else ({"mode": "silent_aac"} if item.get("sha256") else None)
        )
        story_mood = str((item.get("direction") or {}).get("storyMood") or "warm")
        sku = getattr(a, "garment_code", "C1717") or "C1717"
        data, music_meta = vision.prepare_auto_mp4_audio(
            data,
            tenant=tenant,
            listing=a.listing,
            artwork=a.artwork,
            garment_code=sku,
            story_mood=story_mood,
            pinned_music=pinned,
        )
        metadata = v.validate_mp4(data, "vertical")
        if music_meta.get("mode") == "tiktok_commercial_pool" or "music" in item:
            music_extra = {"music": music_meta}
    digest = hashlib.sha256(data).hexdigest()
    _check(item.get("sha256", digest) == digest)
    _attach(db, tenant, a, item, state="operator_review", sha256=digest,
            width=metadata.get("width"), height=metadata.get("height"),
            durationSeconds=metadata.get("durationSeconds"), **music_extra)
    return data
