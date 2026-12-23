"""Portable runner hook. Call inside the current authenticated single-run lock.
The caller owns durable outbox, real source QA, heartbeats, upload and completion.
No Jenca secret goes to the worker.
"""
from dataclasses import dataclass, field
from hashlib import sha256
import re
import json


VERSION = "CAM_JENCA_VERTICAL_15_V2"


class Reconcile(RuntimeError):
    pass


@dataclass(frozen=True)
class Step:
    state: str
    mp4: bytes | None = field(default=None, repr=False)
    poll_after: int | None = None


def parse_shot_qa(value, digest):
    """Validate worker evidence, never certify the actual pixels here."""
    match = re.fullmatch(r"([0-9a-f]{64}):([0-9]{1,5}):([0-9]{1,5}):([0-9]{1,5})", value)
    if not match or match[1] != digest:
        return None
    full, cut, close = map(int, match.groups()[1:])
    if not 0 <= full < cut < close < 15000:
        return None
    return {"fullShirtMs": full, "hardCutMs": cut, "closeUpMs": close,
            "source": "worker_visual_review", "sha256": digest}


def shot_qa_headers(mp4, *, full_shirt_ms, hard_cut_ms, close_up_ms, print_matches, continuity):
    """Call only with observed frames and cut time from a real visual review."""
    if print_matches is not True or continuity is not True or not mp4:
        raise Reconcile("jenca_shot_review_failed")
    digest = sha256(mp4).hexdigest()
    value = f"{digest}:{full_shirt_ms}:{hard_cut_ms}:{close_up_ms}"
    if not parse_shot_qa(value, digest):
        raise Reconcile("jenca_shot_review_failed")
    return {"X-CAM-Jenca-Shot-QA": value}


def story_qa_headers(mp4, *, action, handheld, audio, payoff, clear_collar=False, natural_limbs=False, **shot):
    """Only observed action, camera work, audio and a resolution can release a new clip."""
    if any(flag is not True for flag in (action, handheld, audio, payoff, clear_collar, natural_limbs)):
        raise Reconcile("jenca_story_review_failed")
    return {**shot_qa_headers(mp4, **shot),
            "X-CAM-Jenca-Body-QA": sha256(mp4).hexdigest() + ":collar:limbs",
            "X-CAM-Jenca-Story-QA": sha256(mp4).hexdigest() + ":action:camera:audio:payoff"}


def opening_request(config):
    """Return a video-only edit request for the verified on-body image from CAM."""
    plan = (config.get("videoProvider") or {}).get("jencaOpening") or {}
    instruction = plan.get("referenceImagePrompt")
    if (not isinstance(instruction, str) or not instruction or plan.get("listingSlot") is not None
            or plan.get("source") != "approved_cam_on_body_only"
            or sha256(instruction.encode()).hexdigest() != plan.get("openingSha")):
        raise Reconcile("missing_jenca_opening_plan")
    return instruction, plan["openingSha"]


def claim_headers(config):
    """Merge into discovery and BOTH claims. Never override Muse readiness."""
    policy = config.get("videoProvider") or {}
    if (policy.get("version") == VERSION
            and policy.get("order") in (["muse", "jenca"], ["jenca", "muse"])
            and policy.get("fallbackClaimAllowed") is True
            and config.get("videoClaimAllowed") is False
            and (config.get("cooldown") or {}).get("cooldownActive") is True):
        return {"X-CAM-Video-Provider": "jenca_on_cooldown"}
    return {}


def render_step(post, muse_once, *, config, listing_id, aspect, command_id,
                command_lease, job_lease, artwork_sha, hero_id, reference, mime,
                source_qa, age_qa, phase, backup_claim=False, reviewed_opening_sha=None,
                opening_collar_clear=False, opening_limbs_natural=False):
    """post must use CAM-only auth, no redirects/retries and a 40 MiB response cap.
    muse_once must use the existing durable Muse submission journal.
    """
    if (not re.fullmatch(r"[0-9]{5,20}", listing_id)
            or aspect != "vertical" or config.get("videoProvider", {}).get("aspectRatio") != "9:16"
            or config.get("videoProvider", {}).get("duration") != "15s"
            or phase not in ("new", "poll", "rejected_before_render")
            or config.get("videoProvider", {}).get("version") != VERSION
            or source_qa != "approved" or age_qa != "adult_confirmed"):
        raise Reconcile("check_claim_and_source")
    order = config["videoProvider"].get("order")
    if order not in (["muse", "jenca"], ["jenca", "muse"]):
        raise Reconcile("check_provider_order")
    muse_first = order[0] == "muse"
    cooling = bool(claim_headers(config))
    jenca_only = backup_claim or cooling
    if phase != "poll":
        if not reference:
            raise Reconcile("missing_reference")
        if muse_first and config.get("videoClaimAllowed") is True:
            if backup_claim or phase != "new":
                raise Reconcile("revalidate_claim_before_muse")
            return muse_once()
        if (muse_first or backup_claim) and not cooling:
            raise Reconcile("no_confirmed_cooldown")
        if not muse_first and (phase != "new" or
                               (not cooling and config.get("videoClaimAllowed") is not True)):
            raise Reconcile("check_runner_admission")
    headers = {"X-CAM-Jenca-Contract": VERSION, "X-CAM-Command-Id": command_id, "X-CAM-Command-Lease": command_lease,
               "X-Muse-Lease": job_lease, "X-CAM-Artwork-Sha256": artwork_sha,
               "X-CAM-Hero-Request-Id": hero_id, "X-CAM-Reference-QA": source_qa,
               "X-CAM-Subject-Age-QA": age_qa}
    if jenca_only or muse_first:
        headers["X-CAM-Video-Provider"] = "jenca_on_cooldown"
    if phase != "poll":
        _, required_sha = opening_request(config)
        if (reviewed_opening_sha != required_sha or opening_collar_clear is not True
                or opening_limbs_natural is not True):
            raise Reconcile("jenca_opening_review_required")
        headers["X-CAM-Jenca-Opening"] = required_sha
        headers["X-CAM-Jenca-Body-QA"] = sha256(reference).hexdigest() + ":collar:limbs"
        state = "not_started" if phase == "new" else phase
        headers.update({"Content-Type": mime, "X-CAM-Render-State": state,
                        "X-CAM-Hero-Sha256": sha256(reference).hexdigest()})
    path = f"/api/v1/muse-bridge/jobs/{listing_id}/jenca/{aspect}"
    try:
        reply = post(path, headers, reference if phase != "poll" else b"")
    except Exception:
        raise Reconcile("check_cam_before_retry") from None
    if reply.status_code == 202:
        delay = reply.headers.get("retry-after", "15")
        return Step("poll", poll_after=max(15, int(delay)) if re.fullmatch("[0-9]{1,8}", delay) else 30)
    if (reply.status_code == 200 and reply.headers.get("content-type") == "video/mp4"
            and 2048 <= len(reply.content) <= 40 * 1024 * 1024):
        return Step("native_qa", mp4=reply.content)
    if (reply.status_code == 204 and not muse_first and not jenca_only and phase == "new"
            and reply.headers.get("x-cam-action") == "use_muse_once"
            and config.get("videoClaimAllowed") is True):
        return muse_once()
    raise Reconcile("no_render_authorization")


@dataclass(frozen=True)
class MuseRejectedBeforeRender:
    """Return ONLY after Muse explicitly denied submission with a real 429."""
    retry_after_seconds: int
    reason: str
    cooldown_until_utc: str | None = None


def dispatch(post, muse_once, refresh_config, **work):
    """One step under the existing runner lock. Resume known tasks with phase=poll.

    muse_once is the journaled Muse renderer. It must never translate an
    uncertain submission, ordinary failure or refusal to a quota rejection.
    """
    config = work["config"]
    if not config.get("videoProvider"):
        if (work["phase"] == "new" and not work.get("backup_claim")
                and config.get("videoClaimAllowed") is True):
            return muse_once()
        raise Reconcile("provider_disabled_or_cooling")
    result = render_step(post, muse_once, **work)
    if not isinstance(result, MuseRejectedBeforeRender):
        return result
    if (config["videoProvider"]["order"] != ["muse", "jenca"]
            or result.reason not in ("provider_rate_limit", "video_daily_budget_exhausted")
            or type(result.retry_after_seconds) is not int
            or not 60 <= result.retry_after_seconds <= 86400):
        return result
    report = {"providerStatus": 429, "retryAfterSeconds": result.retry_after_seconds,
              "reason": result.reason}
    if result.cooldown_until_utc:
        report["cooldownUntilUtc"] = result.cooldown_until_utc
    try:
        ack = post("/api/v1/muse-bridge/workers/cooldown",
                   {"Content-Type": "application/json"}, json.dumps(report).encode())
        if ack.status_code != 200 or ack.json().get("ok") is not True:
            raise Reconcile("cooldown_not_recorded")
        current = refresh_config()
    except Exception:
        raise Reconcile("cooldown_not_confirmed") from None
    if not claim_headers(current):
        # The existing runner can now use the normal CAM yield path.
        return result
    current = {**current, "videoProvider": {**current["videoProvider"],
               "jencaOpening": config["videoProvider"].get("jencaOpening")}}
    return render_step(post, muse_once, **{**work, "config": current,
                                           "phase": "rejected_before_render"})
