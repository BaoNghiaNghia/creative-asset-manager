"""One Jenca attempt per claimed CAM Story Lite aspect. Default: not admitted."""
from __future__ import annotations

import hashlib
import hmac
import os

from fastapi import HTTPException, Response
from sqlalchemy import select

from app.modules.etsy_spy.sms_listing_idea_lifecycle import render_blocked
from . import jenca_mcp as mcp, jenca_story as story
from .jenca_runner import parse_shot_qa
from .jenca_control import MODEL, render_key
from .hero_storage import HERO_RATIOS, validate_hero_image
from .model import CamMuseCommand, CamMuseJob
from .story_lite import LITE_DURATION_BOUNDS
from .video_storage import validate_mp4

JOURNAL = "jencaVideoV1"
NO_STORE = {"Cache-Control": "private, no-store"}


FALLBACK_HEADER = "X-CAM-Video-Provider"
FALLBACK = "jenca_on_cooldown"
FIRST = "jenca_first"
MODES = {"muse_first", FIRST}


def mode():
    # Ordering is independent from payment permission. An explicit blank or
    # unrecognized mode remains invalid and cannot authorize live rendering.
    return os.getenv("CAM_JENCA_MODE", FIRST)


def configured():
    # A credential or a price limit alone is never spending authorization.
    cap = os.getenv("CAM_JENCA_MAX_CREDITS", "")
    return (os.getenv("CAM_JENCA_PAID_ENABLED") == "true"
            and mode() in MODES
            and os.getenv("CAM_JENCA_MODEL") == MODEL
            and bool(render_key())
            and cap.isascii() and cap.isdigit() and 0 < len(cap) <= 7 and int(cap) > 0)


def contract():
    first = mode() == FIRST
    return {"order": ["jenca", "muse"] if first else ["muse", "jenca"],
            **story.policy(), "model": MODEL,
            "path": "/api/v1/muse-bridge/jobs/{listing_id}/jenca/{aspect}",
            "mode": "i2v",
            "requiresOwnedStoryLiteClaim": True,
            "fallbackOnlyOn": "use_muse_once" if first else "confirmed_muse_cooldown"}


def requested(request):
    return getattr(request, "headers", {}).get(FALLBACK_HEADER) == FALLBACK


def available(worker, own, route):
    # Route through a ready worker when possible. Never infer a
    # cooldown from timeouts, a provider refusal, a pause or an empty queue.
    return (configured()
            and worker in ("muse-01", "muse-02")
            and route.get("dispatchMode") == "worker_driven"
            and route.get("eligibleWorkers") == []
            and worker in route.get("registeredWorkers", ())
            and own.get("cooldownActive") is True and own.get("secondsRemaining", 0) > 0
            and own.get("reason") in ("video_daily_budget_exhausted", "provider_rate_limit"))


def pending(receipts):
    uploads = receipts.get("drive_uploads") or {}
    for ratio, entry in (receipts.get(JOURNAL) or {}).items():
        if entry.get("state") == "muse_reserved":
            continue
        saved = uploads.get(ratio) or {}
        if (entry.get("state") not in ("downloaded", "operator_review") or not entry.get("sha256")
                or saved.get("storageVerified") is not True
                or saved.get("sha256") != entry["sha256"]):
            return True
    return False


def require(ok, code="jenca_scope_changed"):
    if not ok:
        raise HTTPException(409, code)


def _lease(row, value, bridge):
    return (row is not None and row.status == "claimed" and row.lease_hash
            and row.lease_expires_at and bridge._aware(row.lease_expires_at) > bridge._utc()
            and 32 <= len(value) <= 120 and value.isascii()
            and hmac.compare_digest(row.lease_hash, hashlib.sha256(value.encode()).hexdigest()))


def _save(db, job, ratio, entry):
    receipts = job.output_receipts
    job.output_receipts = {**receipts, JOURNAL: {**receipts.get(JOURNAL, {}), ratio: entry}}
    db.commit()


def guard_upload(receipts, ratio, digest, headers):
    item = (receipts.get(JOURNAL) or {}).get(ratio)
    if (receipts.get("videoWorkScope") or {}).get("jencaOnly"):
        require(item is not None, "jenca_result_required")
    if item is not None:
        require(item.get("state") == "muse_reserved" or (
            item.get("state") == "downloaded" and item.get("sha256") == digest),
            "render_reconciliation_required")
        if item.get("profile") == story.VERSION and item["state"] == "downloaded":
            report = parse_shot_qa(headers.get(story.QA_HEADER, ""), digest)
            require(ratio == story.ASPECT and report, "jenca_shot_qa_required")
            require(report["closeUpMs"] < item.get("durationSeconds", 0) * 1000, "jenca_shot_qa_required")
            motion = (item.get("direction") or {}).get("motion")
            if motion == story.MOTION:
                require(headers.get(story.BODY_HEADER) == digest + ":collar:limbs",
                        "jenca_body_qa_required")
                report["collarAndLimbs"] = "worker_reviewed"
            if motion in (story.MOTION, story.LEGACY_MOTION):
                require(headers.get(story.REVIEW_HEADER) == digest + ":action:camera:audio:payoff",
                        "jenca_story_qa_required")
                report["storytelling"] = "worker_reviewed"
            return report
    return None


def advance(db, request, tenant, listing, aspect, image):
    from . import router as bridge
    if not configured():
        raise HTTPException(404, "jenca_disabled")
    who = bridge._muse_identity(request)
    require(who in ("muse-01", "muse-02") and bridge._muse_dual_enabled())
    ratio = HERO_RATIOS[aspect]
    # Cooldown-only claims can use Jenca in either order. Such claims
    # must never return a Muse permit, including after the timer expires.
    muse_first = mode() == "muse_first"
    jenca_only = requested(request)
    headers = request.headers
    command_id = headers.get("x-cam-command-id", "")
    mime = headers.get("content-type", "").split(";")[0].lower()

    def load():
        # Same locking order as claim/heartbeat. Revalidate after every remote call.
        cmd = db.scalar(select(CamMuseCommand).where(
            CamMuseCommand.tenant_id == tenant, CamMuseCommand.command_id == command_id,
            CamMuseCommand.listing_key == listing, CamMuseCommand.phase == "create_video"
        ).with_for_update().execution_options(populate_existing=True))
        require(_lease(cmd, headers.get("x-cam-command-lease", ""), bridge))
        bridge._assert_muse_owner(request, cmd.details)
        job = db.scalar(select(CamMuseJob).where(
            CamMuseJob.tenant_id == tenant, CamMuseJob.listing_key == listing
        ).with_for_update().execution_options(populate_existing=True))
        require(_lease(job, headers.get("x-muse-lease", ""), bridge))
        bridge._assert_muse_video_owner(request, job)
        r = job.output_receipts or {}
        scope = r.get("videoWorkScope") or {}
        require(job.source_state == "ready_for_muse" and job.artwork_sha256
                and job.artwork_sha256 == cmd.artwork_sha256 == headers.get("x-cam-artwork-sha256")
                and scope.get("commandId") == command_id
                and scope.get("commandClaimAttempt") == cmd.attempts
                and scope.get("referenceFirst") is True
                and ratio in scope.get("requiredVideoAspectRatios", ())
                and ratio not in (r.get("drive_uploads") or {}) and not r.get("videos")
                and not r.get("story_action_v1") and not r.get("videoCapabilityHold")
                and not bridge._gateway_record(r) and not bridge._gateway_record(cmd.details)
                and not (cmd.details or {}).get("gatewayProviderSubmissions")
                and not bridge.skips.active(job) and not bridge.skips.park_active(job)
                and not bridge._automation_soft_hold_active(r)
                and not bridge._render_retry_wait_seconds(r)
                and bridge.manual_worker_allowed(tenant, who)
                and not render_blocked(db, tenant, listing))
        bridge.latest_artwork.require_current(db, tenant, job)
        pin = bridge._pinned_story_v33(job)
        require(bridge._story_lite_pin(pin))
        plan = (pin.get("heroGenerationPlans") or {}).get(ratio) or {}
        require(plan.get("heroRequestId") and plan["heroRequestId"] == headers.get("x-cam-hero-request-id"))
        if scope.get("jencaOnly"):
            require(jenca_only, "jenca_claim_required")
        item = (r.get(JOURNAL) or {}).get(ratio)
        return job, item

    job, item = load()
    key = render_key()
    require(key, "jenca_unavailable")
    api = mcp.Jenca(key)

    def check_route():
        require(not muse_first or jenca_only, "jenca_routing_changed")
        bridge._assert_muse_executor_ready(request, existing_command_job=True,
                                           jenca_only=jenca_only)

    if item is None:
        from . import jenca_pack
        require(jenca_pack.complete(db, tenant, listing, job.artwork_sha256), "jenca_ten_images_required")
        # Only a runner that understands the shot review may initiate a paid task.
        require(ratio == story.ASPECT and headers.get("x-cam-jenca-contract") == story.VERSION,
                "jenca_vertical_story_required")
        # Poll requests can never create a job, even if the initial POST was lost.
        require(image and headers.get("x-cam-render-state") in (
            ("not_started", "rejected_before_render") if muse_first else ("not_started",)
        ), "render_reconciliation_required")
        require(not pending(job.output_receipts), "render_reconciliation_required")
        check_route()
        require(headers.get("x-cam-reference-qa") == "approved"
                and headers.get("x-cam-subject-age-qa") == "adult_confirmed",
                "reference_qa_required")
        candidate = bridge._story_candidate_v33(job)
        require(candidate and candidate["aspectPlans"][ratio]["heroRequestId"] ==
                headers["x-cam-hero-request-id"] and len(image) <= mcp.MAX_REFERENCE)
        prompt, direction = story.brief(
            candidate["storyTheme"], title=job.title, keyword=job.keyword,
            identity=f"{listing}:{job.artwork_sha256}",
        )
        planned = (job.output_receipts.get("videoWorkScope") or {}).get("jencaOpening")
        require(planned and planned.get("promptSha") == direction["promptSha"]
                and planned.get("openingSha") == direction["openingSha"]
                and headers.get("x-cam-jenca-opening") == direction["openingSha"],
                "jenca_opening_review_required")
        reference = validate_hero_image(image, aspect, mime)
        require(headers.get(story.BODY_HEADER) == reference["sha256"] + ":collar:limbs",
                "jenca_opening_body_qa_required")
        hero = (job.output_receipts.get("hero_sources") or {}).get(ratio)
        require(not hero or (hero.get("storageVerified") is True
                             and hero.get("sha256") == reference["sha256"]
                             and hero.get("heroRequestId") == headers["x-cam-hero-request-id"]))
        require(reference["sha256"] == headers.get("x-cam-hero-sha256")
                and reference["sha256"] != job.artwork_sha256)
        base = {"command": command_id, "worker": who, "model": MODEL,
                "hero": reference["sha256"], "artwork": job.artwork_sha256,
                "plan": headers["x-cam-hero-request-id"], "at": bridge._utc().isoformat()}
        db.rollback()
        delay = 60
        try:
            args, cost = api.prepare(MODEL, ratio, int(os.environ["CAM_JENCA_MAX_CREDITS"]),
                                     image, mime, prompt)
        except mcp.ContentRejected:
            raise HTTPException(409, "jenca_content_policy_rejected") from None
        except (mcp.Rejected, mcp.Unavailable) as exc:
            args = None
            delay = max(delay, getattr(exc, "delay", 60))
        except Exception:
            raise HTTPException(409, "jenca_preflight_review") from None
        job, existing = load()
        require(existing is None and not pending(job.output_receipts), "render_already_reserved")
        check_route()
        if args is not None:
            require(jenca_pack.complete(db, tenant, listing, job.artwork_sha256, lock=True),
                    "jenca_ten_images_required")
            item = {**base, "state": "submitting", "quotedCredits": cost,
                    "profile": story.VERSION, "targetDurationSeconds": story.SECONDS,
                    "direction": direction}
            _save(db, job, ratio, item)  # Commit fence BEFORE the only billable POST.
            try:
                job_id = api.create(args)
            except mcp.Rejected as exc:
                delay = max(delay, exc.delay)
                job, existing = load()
                require(existing == item)
                if jenca_only:
                    # Definitive rejection, no accepted task. Keep the cooling
                    # Muse provider blocked. A later ordinary claim can recover.
                    journal = dict(job.output_receipts[JOURNAL])
                    del journal[ratio]
                    job.output_receipts = {**job.output_receipts, JOURNAL: journal}
                    db.commit()
            except Exception:
                raise HTTPException(409, "render_reconciliation_required") from None
            else:
                # The lease may have expired during the POST. Attach the ID
                # to this exact intent even then. No renewed lease, no result
                # delivery and no further provider action without ownership.
                job = db.scalar(select(CamMuseJob).where(
                    CamMuseJob.tenant_id == tenant, CamMuseJob.listing_key == listing,
                    CamMuseJob.artwork_sha256 == item["artwork"]
                ).with_for_update().execution_options(populate_existing=True))
                require(job and ((job.output_receipts or {}).get(JOURNAL) or {}).get(ratio) == item,
                        "render_reconciliation_required")
                _save(db, job, ratio, {**item, "state": "accepted", "id": job_id})
                return Response(status_code=202, headers={**NO_STORE, "Retry-After": "15"})
        if jenca_only:
            raise HTTPException(503, "jenca_unavailable_wait_for_muse",
                                headers={**NO_STORE, "Retry-After": str(delay)})
        # The single-use fallback is issued only after an unambiguous non-acceptance.
        check_route()
        _save(db, job, ratio, {**base, "state": "muse_reserved"})
        return Response(status_code=204, headers={**NO_STORE, "X-CAM-Action": "use_muse_once"})

    require(item.get("state") in ("accepted", "downloaded")
            and item.get("command") == command_id and item.get("worker") == who
            and item.get("artwork") == job.artwork_sha256 and item.get("model") == MODEL
            and item.get("plan") == headers.get("x-cam-hero-request-id"),
            "render_reconciliation_required")
    db.rollback()
    try:
        result = api.poll(item["id"], item["model"])
    except (mcp.Unavailable, mcp.Rejected) as exc:
        return Response(status_code=202, headers={**NO_STORE, "Retry-After":
                        str(max(15, getattr(exc, "delay", 30)))})
    except Exception:
        raise HTTPException(409, "jenca_poll_reconcile_same_id") from None
    if result is None:
        return Response(status_code=202, headers={**NO_STORE, "Retry-After": "15"})
    metadata = validate_mp4(result, aspect)
    if item.get("profile") == story.VERSION:
        low, high = story.BOUNDS
        require(ratio == story.ASPECT and (metadata.get("width"), metadata.get("height"))
                == (720, 1280), "jenca_mp4_metadata")
    else:
        # Preserve reconciliation for accepted pre-upgrade renders only.
        require("profile" not in item and metadata.get("width") and metadata.get("height"),
                "jenca_mp4_metadata")
        low, high = LITE_DURATION_BOUNDS
    require(low <= metadata.get("durationSeconds", 0) <= high, "jenca_mp4_metadata")
    digest = hashlib.sha256(result).hexdigest()
    job, existing = load()
    require(existing == item and item.get("sha256", digest) == digest)
    _save(db, job, ratio, {**item, "state": "downloaded", "sha256": digest,
                          "durationSeconds": metadata["durationSeconds"]})
    return Response(content=result, media_type="video/mp4", headers=NO_STORE)
