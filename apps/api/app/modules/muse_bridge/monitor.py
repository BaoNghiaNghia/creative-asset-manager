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


def gateway_accounts(db, tenant, now=None):
    """Four compact gateway slots, without inferring provider connectivity.

    Existing CAM worker diagnostics remain authoritative for legacy activity.
    Only explicit protected bindings are associated with a physical account.
    """
    import os
    from sqlalchemy import select
    from sqlalchemy.exc import SQLAlchemyError
    from app.modules.render_resources.model import RenderResource
    from .worker_accounts import (gateway_account_bindings, gateway_claim_binding,
                                  WorkerAccountConfigError)
    now = int(datetime.now(timezone.utc).timestamp()) if now is None else now
    def slots(status):
        return [{"accountId": f"muse-{n:02}", "image": status, "video": status}
                for n in range(1, 5)]
    result = slots("NOT_LINKED")
    try:
        bindings = gateway_account_bindings(os.environ, tenant)
        if not bindings:
            return result
        # A missing migration or unavailable diagnostics must not abort the
        # existing read-only monitor transaction.
        with db.begin_nested():
            resources = {r.resource_id: r for r in db.scalars(
                select(RenderResource).where(RenderResource.tenant_id == tenant,
                    RenderResource.resource_id.in_([b.resource_id for b in bindings])))}
            for binding in bindings:
                row = next(r for r in result if r["accountId"] == binding.account_id)
                resource = resources.get(binding.resource_id)
                active = gateway_claim_binding(os.environ, tenant, binding.video_worker_id, "video")
                state = "PENDING"
                if active and resource and resource.integration_verified and resource.shared_with_video:
                    state = "FENCED"
                row["image"] = row["video"] = state
                if resource and resource.owner_flow:
                    expected = {"image": binding.image_worker_id,
                                "video": binding.video_worker_id}.get(resource.owner_flow)
                    if expected is None or resource.owner_worker != expected:
                        row["image"] = row["video"] = "RECONCILE"
                    else:
                        row["image"] = row["video"] = "WAITING"
                        row[resource.owner_flow] = ("BUSY" if resource.expires_at is not None
                            and resource.expires_at > now else "RECONCILE")
                elif resource and any(v is not None for v in
                        (resource.owner_worker, resource.owner_operation, resource.expires_at)):
                    row["image"] = row["video"] = "RECONCILE"
        return result
    except (WorkerAccountConfigError, SQLAlchemyError, OSError):
        return slots("UNKNOWN")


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
    result["gatewayAccounts"] = gateway_accounts(db, tenant)
    result["alerts"] = derive_alerts(result)
    result["videoAspectPhase"] = muse._video_aspect_phase()
    result["readOnly"] = True
    from .alerting import summary
    result["watchdog"] = summary(db, tenant)
    result["externalAlertDelivery"] = result["watchdog"]["telegram"]["status"]
    return result
