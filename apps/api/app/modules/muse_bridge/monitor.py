"""Read-only operator view. No job writes, credential exposure, or alert delivery."""
from datetime import datetime, timezone

def derive_alerts(report, now=None):
    """Return stable active incident IDs; historical errors remain in the timeline."""
    now = now or datetime.now(timezone.utc)
    alerts = []
    def add(key, severity, message):
        alerts.append({"id": key, "severity": severity, "message": message})
    recovery = report.get("queueRecovery", {})
    if recovery.get("enabled") and recovery.get("status") in ("STALE", "LAST_SWEEP_FAILED", "NOT_OBSERVED"):
        add("queue-recovery", "error", "Queue recovery is not confirmed: " + recovery["status"])
    if not recovery.get("enabled"):
        add("queue-recovery-disabled", "warning", "Automatic queue recovery is disabled.")
    for worker in report.get("workers", []):
        wid = worker["workerId"]
        ready = worker.get("executionReadiness", {}).get("ready")
        status = worker.get("status")
        cool = worker.get("cooldown", {})
        if ready is not False and status in ("NO_RECENT_SIGNAL", "NOT_OBSERVED"):
            add(wid+":signal", "error" if status=="NO_RECENT_SIGNAL" else "warning", wid+" has no recent runner signal.")
        elif ready is not False and status == "API_ACTIVE_HEARTBEAT_UNCONFIRMED":
            if worker.get("apiSignalKind") == "config_only":
                add(wid+":heartbeat", "warning", wid+" only reads configuration; no recent operational API signal or V2 heartbeat.")
            else:
                add(wid+":heartbeat", "warning", wid+" calls CAM but independent V2 heartbeat is unconfirmed.")
        if ready is False:
            add(wid+":standby", "info", wid+" is not cleared for production rendering.")
        if cool.get("cooldownActive"):
            add(wid+":cooldown", "info", wid+" is in provider cooldown; honor the existing retry schedule.")
        last = worker.get("lastError")
        if isinstance(last, dict):
            try:
                stamp = datetime.fromisoformat(last["occurredAtUtc"].replace("Z","+00:00"))
                if stamp.tzinfo is None: stamp = stamp.replace(tzinfo=timezone.utc)
                age = (now-stamp).total_seconds()
            except (TypeError,ValueError,AttributeError,KeyError):
                age = None
            if age is not None and 0 <= age <= 900:
                code = (last.get("payload") or {}).get("errorCode") or last.get("eventType")
                add(wid+":recent-error", "warning", wid+" reported a recent error: "+str(code))
    progress = report.get("videoProgress") or {}
    messages = {
        "READY_QUEUE_POLLING_WITHOUT_VIDEO_PROGRESS": "Muse receives eligible video work but no new video claim or storage is observed.",
        "READY_QUEUE_CLAIM_REJECTIONS": "Repeated command/job claim rejections are observed while video work has not progressed.",
        "READY_QUEUE_DISCOVERY_MISMATCH": "CAM recovery reports eligible video work but repeated discovery responses offer no videos.",
        "READY_QUEUE_NO_OBSERVED_DISCOVERY": "Ready video work exists, but no recent video discovery is observed from the available runner.",
    }
    if progress.get("state") in messages:
        add("video-progress:" + progress["state"].lower().replace("_", "-"),
            "warning", messages[progress["state"]])
    if progress.get("state")=="ALL_VIDEO_WORK_BLOCKED":
        total=progress.get("incompleteVideoListings")
        missing=progress.get("missingVideoSourceListings")
        if type(total) is int and total>0 and type(missing) is int and 0<=missing<=total:
            alerts.append({"id":"video-progress:blocked-backlog","severity":"warning",
                "message":f"{total} incomplete video listings; all work blocked for 30 min ({missing} missing or stale sources).",
                "telegram":f"Còn {total} SP thiếu video; {missing} chờ nguồn, {total-missing} HOLD/QA. Kiểm tra CAM."})
    held = report.get("skipReconciliation", {}).get("activeListings", 0)
    if held:
        add("skip-reconciliation", "info", str(held)+" listings held by reconciled Muse skip reports; excluded from eligible video capacity.")
    circuit = report.get("rendererCircuit", {})
    if circuit.get("state") == "open":
        add("renderer-circuit", "warning", "Video claims paused by the renderer circuit; existing leases may finish.")
    if circuit.get("state") == "half_open":
        add("renderer-probe", "info", "Renderer circuit is waiting for a real recovery probe.")
    for family in ("commands", "jobs"):
        counts = report.get(family, {})
        expired=counts.get("garmentExpiredClaims",counts.get("expiredClaims",0))
        if expired:
            add(family+":expired", "warning", str(expired)+" expired garment "+family+" claim(s); no manual lease release.")
        if family=="commands" and counts.get("genericExpiredClaims"):
            add("generic:expired", "info", str(counts["genericExpiredClaims"])+" expired non-video task claim(s); separate from garment video recovery.")
        if counts.get("missingLeaseExpiry"):
            add(family+":missing-expiry", "error", str(counts["missingLeaseExpiry"])+" "+family+" claim(s) without an expiry; operator review required.")
    alerts.extend((report.get("imageProgress") or {}).get("alerts",[]))
    return alerts


def gateway_accounts(db, tenant, now=None, *, workers=()):
    """Tenant-scoped lease and receipt evidence, never provider login proof.

    Account bindings come only from the protected registry. Read-only
    diagnostics do not renew, allocate or release an account.
    """
    import os
    import re
    from datetime import timedelta
    from sqlalchemy import func, select
    from sqlalchemy.exc import SQLAlchemyError
    from app.modules.render_resources.model import RenderResource
    from app.modules.render_resources import service as res
    from app.modules.processing.model import ProcessingJobModel as Image
    from app.modules.image_orchestrator import worker_driven as wd, slot_rerun as sr
    from app.modules.image_orchestrator.identity import ImageIdentity
    from .model import CamMuseCommand as Command, CamMuseJob as Video
    from .worker_accounts import (gateway_account_bindings, gateway_claim_binding,
                                  WorkerAccountConfigError)
    from .worker_failover import cooldown_status
    from .image_watch import stamp
    from .gateway_submission import RELEASE_RECEIPT
    now = int(datetime.now(timezone.utc).timestamp()) if now is None else now
    instant = datetime.fromtimestamp(now, timezone.utc)
    since = instant - timedelta(hours=24)

    def slots(status):
        return [{"accountId": f"muse-{n:02}", "image": status, "video": status,
                 "providerConnection": "UNVERIFIED", "current": None,
                 "completedImageJobs24h": None, "completedVideoJobs24h": None,
                 "runnerHeartbeatAgeSeconds": None}
                for n in range(1, 5)]

    def safe_job_id(value):
        return value if isinstance(value, str) and re.fullmatch(r"[a-f0-9-]{36}", value) else None

    def heartbeat(value):
        observed = stamp(value)
        return observed.isoformat() if observed is not None and observed <= instant else None

    def lease_expired(*values):
        return any((d := stamp(value)) is None or d <= instant for value in values)

    def current_work(binding, resource):
        """Only a matching persisted business pin may identify the job."""
        pin = res.BoundAccountLease(binding.account_id, binding.resource_id,
                                   resource.epoch, binding.binding_sha256).to_record()
        if resource.owner_flow == "image":
            job = db.scalar(select(Image).where(Image.tenant_id == tenant,
                Image.id == resource.owner_operation,
                Image.job_type.in_((wd.TYPE, sr.TYPE))))
            if (job is None or job.claimed_by != binding.image_worker_id
                    or not isinstance(job.payload_json, dict)
                    or job.payload_json.get(res.ACCOUNT_LEASE_KEY) != pin):
                return None
            data = job.payload_json
            required = 1 if job.job_type == sr.TYPE else 13
            if job.job_type == sr.TYPE:
                receipt = data.get("stagedReceipt")
                saved = int(isinstance(receipt, dict) and receipt.get("storageVerified") is True
                            and receipt.get("published") is True)
            else:
                receipts = data.get("receipts", {})
                saved = sum(isinstance(r, dict) and r.get("storageVerified") is True
                            for key, r in receipts.items()
                            if key in {str(n) for n in range(1,14)}) if isinstance(receipts, dict) else 0
            return {"flow": "image", "jobId": safe_job_id(job.id),
                    "heartbeatAtUtc": heartbeat(data.get("lastHeartbeatAt")),
                    "saved": min(required, saved), "required": required,
                    "errorObserved": bool(job.last_error_code),
                    "leaseExpired": lease_expired(job.lease_expires_at),
                    "businessClosed": job.status != "processing"}
        command = db.get(Command, (tenant, resource.owner_operation))
        if (command is None or command.phase != "create_video"
                or not isinstance(command.details, dict)
                or command.details.get("museWorkerOwner") != binding.video_worker_id
                or command.details.get(res.ACCOUNT_LEASE_KEY) != pin):
            return None
        video = db.get(Video, (tenant, command.listing_key))
        if (video is None or not isinstance(video.output_receipts, dict)
                or video.output_receipts.get(res.ACCOUNT_LEASE_KEY) != pin
                or video.output_receipts.get("museWorkerOwner") != binding.video_worker_id):
            return None
        from .router import _verified_video_ratios
        scope = video.output_receipts.get("videoWorkScope")
        if (not isinstance(scope, dict) or scope.get("commandId") != command.command_id
                or scope.get("commandClaimAttempt") != command.attempts):
            return None
        ratios = scope.get("requiredVideoAspectRatios")
        required = set(ratios) if isinstance(ratios, list) and all(
            isinstance(r, str) and r in ("9:16", "16:9") for r in ratios) else set()
        return {"flow": "video", "jobId": safe_job_id(command.command_id),
                "heartbeatAtUtc": heartbeat(command.details.get("lastHeartbeatAt")),
                "saved": len(_verified_video_ratios(video) & required) if required else None,
                "required": len(required) if required else None,
                "errorObserved": command.status == "failed",
                "leaseExpired": lease_expired(command.lease_expires_at, video.lease_expires_at),
                "businessClosed": command.status != "claimed" or video.status != "claimed"}

    def count_releases(binding, model, payload, worker, *criteria):
        # Counts are operations with exact account release receipts, not
        # historical worker-name matches or fabricated media totals.
        release = payload[RELEASE_RECEIPT]
        return int(db.scalar(select(func.count()).select_from(model).where(
            model.tenant_id == tenant, *criteria,
            release["worker"].as_string() == worker,
            release["lease"]["accountId"].as_string() == binding.account_id,
            release["lease"]["resourceId"].as_string() == binding.resource_id,
            release["lease"]["bindingSha256"].as_string() == binding.binding_sha256,
            release["releasedAt"].as_integer() >= now-86400,
            release["releasedAt"].as_integer() <= now)) or 0)

    result = slots("NOT_LINKED")
    try:
        bindings = gateway_account_bindings(os.environ, tenant)
        if not bindings:
            return result
        worker_view = {w.get("workerId"): w for w in workers if isinstance(w, dict)}
        with db.begin_nested():
            resources = {r.resource_id: r for r in db.scalars(
                select(RenderResource).where(RenderResource.tenant_id == tenant,
                    RenderResource.resource_id.in_([b.resource_id for b in bindings])))}
            for binding in bindings:
                row = next(r for r in result if r["accountId"] == binding.account_id)
                resource = resources.get(binding.resource_id)
                active = gateway_claim_binding(os.environ, tenant, binding.video_worker_id, "video")
                state = "PENDING"
                signal = worker_view.get(binding.video_worker_id, {}).get("heartbeatAgeSeconds")
                row["runnerHeartbeatAgeSeconds"] = signal if type(signal) is int and signal >= 0 else None
                row["imageWorkerId"] = binding.image_worker_id
                row["videoWorkerId"] = binding.video_worker_id
                if active and resource and resource.integration_verified and resource.shared_with_video:
                    state = "FENCED"
                row["image"] = row["video"] = state
                if resource and resource.owner_flow:
                    expected = {"image": binding.image_worker_id,
                                "video": binding.video_worker_id}.get(resource.owner_flow)
                    if expected is None or resource.owner_worker != expected or state != "FENCED":
                        row["image"] = row["video"] = "RECONCILE"
                    else:
                        work = current_work(binding, resource)
                        row["current"] = work
                        row["image"] = row["video"] = "WAITING"
                        row[resource.owner_flow] = ("BUSY" if work is not None
                            and not work["businessClosed"] and not work["errorObserved"]
                            and not work["leaseExpired"]
                            and resource.expires_at is not None and resource.expires_at > now
                            else "RECONCILE")
                elif resource and any(v is not None for v in
                        (resource.owner_worker, resource.owner_operation, resource.expires_at)):
                    row["image"] = row["video"] = "RECONCILE"
                elif state == "FENCED":
                    # Do not overwrite an active reservation with cooldown.
                    # Independent file state is read-only; missing state is HOLD.
                    try:
                        video_cool = cooldown_status(os.environ, binding.video_worker_id,
                                                     now=instant, read_only=True)
                        video_block = res.claim_block_reason(db,tenant,binding.video_worker_id,
                                                             "video",now,environ=os.environ)
                        checks = [("video", video_block, video_cool["cooldownActive"], True)]
                        if binding.image_worker_id is not None:
                            image_health = wd.worker_health(db,
                                ImageIdentity(tenant,binding.image_worker_id,"muse"),instant)
                            image_block = res.claim_block_reason(db,tenant,binding.image_worker_id,
                                                                 "image",now,environ=os.environ)
                            checks.append(("image", image_block, image_health["state"]=="cooldown",
                                           image_health["claimAllowed"]))
                        for flow, block, cooling, healthy in checks:
                            if cooling or block=="gateway_account_cooldown":
                                row[flow]="COOLDOWN"
                            elif block or not healthy:
                                row[flow]="HOLD"
                    except (WorkerAccountConfigError, res.ResourceConflict):
                        row["image"] = row["video"] = "HOLD"
                if binding.image_worker_id is None:
                    row["image"] = "DISABLED"
                elif active:
                    row["completedImageJobs24h"] = count_releases(binding, Image,
                        Image.payload_json,binding.image_worker_id,Image.status=="completed",
                        Image.job_type.in_((wd.TYPE,sr.TYPE)),Image.completed_at>=since)
                if active:
                    row["completedVideoJobs24h"] = count_releases(binding, Command,
                        Command.details,binding.video_worker_id,Command.phase=="create_video",
                        Command.status.in_(("receipt_submitted","completed")),Command.finished_at>=since)
        return result
    except (WorkerAccountConfigError, SQLAlchemyError, OSError):
        return slots("UNKNOWN")


def worker_registration_summary(tenant):
    """Report registration, not runtime readiness or physical account binding."""
    import os
    from fastapi import HTTPException
    from . import worker_accounts as wa
    from app.modules.image_orchestrator import worker_driven as wd

    video_ids = tuple(f"muse-{n:02}" for n in range(1, 5))
    image_ids = tuple(f"muse-image-{n:02}" for n in range(1, 5))
    video = dict.fromkeys(video_ids, "UNKNOWN")
    image = dict.fromkeys(image_ids, "UNKNOWN")
    if not tenant or tenant != os.environ.get("CAM_MUSE_TENANT_ID"):
        return {"video": video, "image": image}
    try:
        roster = wa.load_roster(os.environ)
        if roster is not None:
            pending = {}
            if os.environ.get("CAM_MUSE_DUAL_WORKERS_ENABLED", "false").lower() != "true":
                record = wa.read_registration(os.environ)
                state = record.get("activation") if record else None
                if (not isinstance(state, dict) or state.get("enabled") is not True
                        or state.get("protocol") != wa.PROTOCOL
                        or state.get("policyVersion") != wa.POLICY_VERSION):
                    raise wa.WorkerAccountConfigError("Registry changed during observation")
                base = {wid: roster[wid] for wid in wa.WORKER_IDS}
                if any(record["workers"].get(wid, {}).get("status") != "active"
                       or record["workers"].get(wid, {}).get("token_sha256") != base[wid]
                       for wid in wa.WORKER_IDS):
                    raise wa.WorkerAccountConfigError("Registry changed during observation")
                additional, pending = wa._extra_gateway_fingerprints(
                    record, os.environ, base, allow_active=True)
                if {**base, **additional} != roster:
                    raise wa.WorkerAccountConfigError("Registry changed during observation")
            video = {wid: ("REGISTERED" if wid in roster else
                           "CONFIG_ONLY" if wid in pending else "NOT_REGISTERED")
                     for wid in video_ids}
    except (wa.WorkerAccountConfigError, OSError, TypeError, KeyError, AttributeError):
        pass
    try:
        configured = wd.read_roster(include_pending=True)
        active = wd.read_roster()
        if configured and active and configured["tenantId"] == active["tenantId"] == tenant:
            all_workers, admitted = configured["workers"], active["workers"]
            if (configured["enabled"] != active["enabled"] or
                    any(all_workers.get(wid) != fp for wid, fp in admitted.items())):
                raise ValueError("Registry changed during observation")
            image = {wid: ("NOT_REGISTERED" if wid not in all_workers else
                           "DISABLED" if wid == wa.DISABLED_IMAGE_WORKER else
                           "CONFIG_ONLY" if wid not in admitted else
                           "REGISTERED" if configured["enabled"] else "DISABLED")
                     for wid in image_ids}
    except (HTTPException, wa.WorkerAccountConfigError, OSError, ValueError, TypeError, KeyError):
        pass
    return {"video": video, "image": image}


def monitor_report(response, principal, db):
    """Require the CAM permission dependency in the public route, and scope to the configured tenant."""
    from fastapi import HTTPException
    from app.modules.muse_bridge import router as muse
    _, configured_tenant = muse._configured()
    tenant = principal.active_tenant_id
    if tenant != configured_tenant:
        raise HTTPException(404, "Muse monitor is not configured for this tenant")
    result = muse.muse_automation_diagnostics(response, tenant=tenant, db=db)
    from .image_watch import safe_collect
    result["imageProgress"] = safe_collect(db,tenant)
    result["gatewayAccounts"] = gateway_accounts(db, tenant, workers=result.get("workers", ()))
    result["workerRegistrations"] = worker_registration_summary(tenant)
    from app.providers.google import drive_io
    try:
        result["storageHealth"] = drive_io.health()
    except Exception:
        result["storageHealth"] = {"enabled": False, "unavailable": True}
    from .worker_failover import manual_worker_state, manual_worker_public
    try:
        result["manualControl"] = {**manual_worker_public(manual_worker_state(tenant)),
            "canManage": bool(getattr(principal, "platform_admin", False)
                or "etsy_spy.manage" in getattr(principal, "effective_permissions", ()))}
    except HTTPException:
        result["manualControl"] = None
    result["alerts"] = derive_alerts(result)
    result["videoAspectPhase"] = muse._video_aspect_phase()
    result["readOnly"] = True
    from .alerting import summary
    result["watchdog"] = summary(db, tenant)
    result["externalAlertDelivery"] = result["watchdog"]["telegram"]["status"]
    return result
