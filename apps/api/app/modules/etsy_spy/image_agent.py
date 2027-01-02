"""Disabled-by-default Windows Image Agent transport for CAM Etsy Picked jobs.

Uses a dedicated credential role inside existing Etsy Spy agent storage; the
ordinary Scout credential cannot claim image jobs, and this role cannot sync
Scout data. Jobs are external-only: Codex CLI processors never claim them.
"""
from __future__ import annotations

import asyncio
import base64
import binascii
import hashlib
import hmac
import json
import math
import os
import re
import shutil
import tempfile
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import UUID
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from fastapi.responses import FileResponse, Response
from starlette.requests import ClientDisconnect
from fastapi.concurrency import run_in_threadpool
from sqlalchemy import and_, desc, func, or_, select
from sqlalchemy.orm import Session

from app.core.database import get_db
from app.core.config import get_settings
from app.modules.agent_harness.executor_session_fence import (
    SESSION_FENCE_FIELD, bind_session_fence, executor_session_fence_enabled,
    normalized_executor_session, session_fence_matches,
)
from app.modules.agent_harness.external_heartbeat import (
    EVIDENCE_FIELD, ExternalHeartbeatRejected, external_heartbeat_enabled,
    external_heartbeat_signing_key, issue_external_heartbeat,
)
from app.modules.agent_harness.idle_attestation import (
    IDLE_REPORT_PROTOCOL, idle_attestation_enabled, issue_idle_attestation,
    verify_idle_attestation,
)
from app.modules.authorization.principal import CurrentPrincipal, require_permission
from app.modules.processing.model import ProcessingJobModel
from .extraction import (
    EXTRACTION_JOB_TYPE, EXTRACTION_ENGINE, extraction_enabled,
    extraction_access_condition, extraction_job_allowed, enqueue_next_eligible,
    eligible_available_count, eligible_extraction_enabled,
)
from .extension_observations import device_view
from .model import EtsySpyAgent, EtsySpyPicked, utcnow
from .service import (
    IMAGE_AGENT_NAME_PREFIX, authenticate_agent, create_agent, text,
)

image_router = APIRouter(prefix="/image-agents", tags=["etsy-image-agent"])
_LOCAL_THUMB_RENDER_SLOTS = threading.BoundedSemaphore(2)
READ = require_permission("etsy_spy.read")
MANAGE = require_permission("etsy_spy.manage")
MAX_RECEIPT_BYTES = 31_000_000
MAX_PNG_BYTES = 22_000_000
# ImageGen 4500x5400 RGBA8 output often exceeds 22 MB while retaining
# authentic print texture. Extend limits ONLY for immutable design mappings.
MAX_DESIGN_PNG_BYTES = 80 * 1024 * 1024
MAX_DESIGN_RECEIPT_BYTES = 112 * 1024 * 1024
# Default storage policy holds a small local review buffer, not 200/day forever.
DEFAULT_STORAGE_QUOTA_BYTES = 2 * (1024 ** 3)
DEFAULT_STORAGE_FREE_FLOOR_BYTES = 3 * (1024 ** 3)
VN_TIMEZONE = timezone(timedelta(hours=7))


def _storage_limit(env_name: str, default: int) -> int:
    """Bound admin-provided capacity settings; never allow zero/unlimited."""
    try:
        value = int(os.getenv(env_name, str(default)))
    except ValueError:
        return default
    return max(MAX_PNG_BYTES, min(value, 500 * 1024 ** 3))


def storage_capacity(incoming_bytes: int = 0) -> dict:
    """Fail closed if persistent storage is missing, full or past its quota.

    No automatic deletion of selected designs: operators must explicitly archive
    or add capacity. The API user needs read/write permission on the root.
    """
    root_text = os.getenv("CAM_ETSY_EXTRACTION_STORAGE_ROOT", "").strip()
    quota = _storage_limit(
        "CAM_ETSY_EXTRACTION_STORAGE_QUOTA_BYTES", DEFAULT_STORAGE_QUOTA_BYTES)
    floor = _storage_limit(
        "CAM_ETSY_EXTRACTION_MIN_FREE_BYTES", DEFAULT_STORAGE_FREE_FLOOR_BYTES)
    status = {"ready": False, "reason": "storage_not_provisioned",
              "used_bytes": 0, "quota_bytes": quota, "free_bytes": None}
    if not root_text or not Path(root_text).is_absolute():
        return status
    root = Path(root_text)
    if not root.is_dir() or not os.access(root, os.R_OK | os.W_OK | os.X_OK):
        return status
    try:
        free = shutil.disk_usage(root).free
        # Count only extraction PNGs and interrupted atomic uploads, not
        # unrelated tenant files or data outside the dedicated storage root.
        used = sum(file.stat().st_size for file in root.glob("*/*")
                   if file.is_file() and file.suffix in {".png", ".pending"})
    except OSError:
        return {**status, "reason": "storage_unavailable"}
    over_quota = (used >= quota if incoming_bytes == 0
                  else used + incoming_bytes > quota)
    reason = ("storage_quota_reached" if over_quota else
              "disk_headroom_low" if free - incoming_bytes < floor else "ready")
    return {"ready": reason == "ready", "reason": reason,
            "used_bytes": used, "quota_bytes": quota, "free_bytes": free}


def storage_error(reason="storage_unavailable"):
    return HTTPException(507, reason, headers={"Retry-After": "300", "Cache-Control": "no-store"})


def reserve_review(db, size):
    # One short transaction lock for ALL writes to this shared quota.
    if db.get_bind().dialect.name == "postgresql":
        db.scalar(select(func.pg_advisory_xact_lock(78090124471192)))
    capacity = storage_capacity(size)
    if not capacity["ready"]:
        raise storage_error(capacity.get("reason", "storage_unavailable"))


def persist_pending(db, target, pending, raw):
    reserve_review(db, len(raw))
    try:
        target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=target.parent, suffix=".pending", delete=False) as file:
            temp = Path(file.name)
            try:
                file.write(raw)
                file.flush()
                os.fsync(file.fileno())
            except OSError:
                file.close()
                temp.unlink(missing_ok=True)
                raise
        # An interrupted write cannot poison the well-known retry path.
        try:
            os.link(temp, pending)
        finally:
            temp.unlink(missing_ok=True)
        pending.replace(target)
    except FileExistsError:
        raise HTTPException(409, "Concurrent review write") from None
    except OSError:
        raise storage_error() from None


def design_storage_capacity() -> dict:
    """Orchestrator capacity is Google Drive, not the VPS PNG cache."""
    from .imagegen_drive import provider_and_folder
    try:
        provider_and_folder()
    except (HTTPException, ValueError):
        return {"ready": False, "reason": "google_drive_not_connected",
                "storage_backend": "google_drive_managed"}
    return {"ready": True, "reason": "google_drive_configured",
            "storage_backend": "google_drive_managed"}


def daily_cap() -> int:
    """Bound daily outbound claims to the configured daily capacity (up to 5000/day)."""
    raw = os.getenv("CAM_ETSY_EXTRACTION_DAILY_CAP", "200")
    try:
        value = int(raw)
    except ValueError:
        return 200
    return max(1, min(5000, value))


def daily_start_utc() -> datetime:
    local = datetime.now(VN_TIMEZONE)
    return local.replace(hour=0, minute=0, second=0, microsecond=0).astimezone(timezone.utc)


def claimed_today(db: Session, tenant: str) -> int:
    from .picked_fleet import SEND, rows
    sends = rows(tenant,SEND).with_only_columns(ProcessingJobModel.id).where(
        ProcessingJobModel.claimed_at >= daily_start_utc()).subquery()
    return int(db.scalar(select(func.count()).select_from(sends)) or 0) + int(db.scalar(select(func.count()).select_from(ProcessingJobModel).where(
        ProcessingJobModel.tenant_id == tenant,
        ProcessingJobModel.job_type == EXTRACTION_JOB_TYPE,
        ProcessingJobModel.claimed_at >= daily_start_utc(),
    )) or 0)


def extraction_overview(db: Session, tenant: str) -> dict:
    from .simple_v3 import delivery
    counts = dict(db.execute(select(ProcessingJobModel.status, func.count()).where(
        ProcessingJobModel.tenant_id == tenant,
        ProcessingJobModel.job_type == EXTRACTION_JOB_TYPE,
        ProcessingJobModel.cancellation_requested.is_(False),
    ).group_by(ProcessingJobModel.status)).all())
    completed_today = db.scalars(select(ProcessingJobModel).where(
        ProcessingJobModel.tenant_id == tenant,
        ProcessingJobModel.job_type == EXTRACTION_JOB_TYPE,
        ProcessingJobModel.status == "completed",
        ProcessingJobModel.cancellation_requested.is_(False),
        ProcessingJobModel.completed_at >= daily_start_utc(),
    ).order_by(desc(ProcessingJobModel.completed_at)).limit(1000)).all()
    result_counts = {"needs_review": 0, "needs_ai": 0, "failed": 0}
    for job in completed_today:
        payload = job.payload_json if isinstance(job.payload_json, dict) else {}
        result = payload.get("result") if isinstance(payload.get("result"), dict) else {}
        status = result.get("status")
        if status in result_counts:
            result_counts[status] += 1
    today = claimed_today(db, tenant)
    limit = daily_cap()
    delivered = delivery(completed_today)
    return {
        "enabled": transport_enabled(),
        "daily_cap": limit,
        "claimed_today": today,
        "remaining_today": max(0, limit - today),
        "queued": int(counts.get("pending", 0) + counts.get("retry", 0)),
        "processing": int(counts.get("processing", 0)),
        "completed_today": delivered["complete"],
        "closed_today": len(completed_today),
        "delivery_today": delivered,
        "needs_review_today": result_counts["needs_review"],
        "needs_ai_today": result_counts["needs_ai"],
        "failed_today": result_counts["failed"],
        "cancellation_excluded": True,
        "timezone": "Asia/Ho_Chi_Minh",
        "storage": design_storage_capacity() if orchestrator_enabled()
                   else storage_capacity(),
    }


def transport_enabled() -> bool:
    return extraction_enabled()


def orchestrator_enabled() -> bool:
    # Only newly leased jobs may opt into v1. Legacy leases stay unchanged.
    return os.getenv("CAM_ETSY_IMAGE_ORCHESTRATOR_ENABLED", "0") == "1"


GEMINI_WEB_PROVIDER = "gemini_web"
GEMINI_WEB_WORKER_HEADER = "gemini-web-v1"


def _gemini_web_agent(agent: EtsySpyAgent) -> bool:
    # Dedicated, authenticated pairing role. A client header alone is not authorization.
    return bool(re.fullmatch(
        re.escape(IMAGE_AGENT_NAME_PREFIX) + r"[A-Za-z0-9_-]{3,48}-Gemini-Web",
        agent.name or "",
    ))


def gemini_web_enabled() -> bool:
    # Dedicated paired Gemini workers opt in locally. Keep an explicit server
    # kill switch, but do not require a second production configuration change.
    return os.getenv("CAM_ETSY_GEMINI_WEB_ENABLED", "1") == "1"


def _gemini_web_job(payload: Any) -> bool:
    return isinstance(payload, dict) and payload.get("execution_provider") == GEMINI_WEB_PROVIDER


def _enabled() -> None:
    if not transport_enabled():
        raise HTTPException(503, "Etsy extraction worker transport is disabled")
    location = os.getenv("CAM_ETSY_EXTRACTION_STORAGE_ROOT", "")
    if not location or not Path(location).is_absolute():
        raise HTTPException(503, "Persistent extraction asset storage is not configured")


def _authenticate(db: Session, agent_id: str, authorization: str | None):
    return authenticate_agent(db, agent_id, authorization, image_only=True)


def _lease_token(agent: EtsySpyAgent, job: ProcessingJobModel) -> str:
    message = f"{agent.id}:{job.id}:{job.attempt_count}".encode("ascii")
    return hmac.new(bytes.fromhex(agent.token_hash), message, "sha256").hexdigest()


def _serialize_image_claim(db: Session, tenant_id: str) -> None:
    """Serialize *all* Image Agent claims for a tenant in existing PostgreSQL.

    PostgreSQL's transaction advisory lock closes the gap between checking an
    agent's unresolved lease, the shared 200/day cap and claiming a new row.
    Locking an EtsySpyAgent *row* here would deadlock with /check-job and
    /result, which lock the job first and then update the agent last_seen_at.
    No schema change, auxiliary queue, table, or persistent reservation.
    """
    dialect = db.get_bind().dialect.name
    if dialect == "sqlite":
        # In-memory unit tests only. SQLite is not a production claim backend.
        return
    if dialect != "postgresql":
        raise HTTPException(503, "Image Agent claim requires PostgreSQL")
    digest = hashlib.sha256(
        ("cam:image-claim:v1:" + tenant_id).encode("utf-8")
    ).digest()
    lock_key = int.from_bytes(digest[:8], byteorder="big", signed=True)
    db.scalar(select(func.pg_advisory_xact_lock(lock_key)))


def _orchestrator_scope_order(db: Session, tenant_id: str) -> tuple[str, str]:
    """Alternate actual handoffs under the shared tenant claim lock."""
    # Find the ID first so PostgreSQL reads only one JSON payload. Completed
    # jobs still count, and source_scope can predate a change in Picked state.
    job = ProcessingJobModel
    last_id = (
        select(job.id)
        .where(
            job.tenant_id == tenant_id,
            job.job_type == EXTRACTION_JOB_TYPE,
            job.provider_key == EXTRACTION_ENGINE,
            job.claimed_at.is_not(None),
        )
        .order_by(job.claimed_at.desc(), job.id.desc())
        .limit(1)
        .scalar_subquery()
    )
    from .picked_fleet import last_scope as latest_scope
    latest = db.scalar(select(job).where(job.tenant_id == tenant_id, job.id == last_id))
    last_scope = latest_scope(db, tenant_id, latest)
    return ("eligible", "picked") if last_scope == "picked" else ("picked", "eligible")


class IdleImageAgentReportRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    protocol: Literal["cam-image-idle-report-v1"]
    session_id: UUID
    sequence: int = Field(strict=True, ge=1, le=2147483647)
    journal_empty: Literal[True]
    device_mode: Literal["orchestrator_v1"]


class IdleAttestationReplayRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    receipt: dict[str, Any] = Field(min_length=11, max_length=11)


class ExternalJobHeartbeatRequest(BaseModel):
    """Exact, no extra fields, no client-side trust of timestamps or slot counts."""
    model_config = ConfigDict(extra="forbid")
    protocol: str = Field(pattern=r"^cam-agent-external-hb-v1$")
    job_id: UUID
    lease_token: str = Field(pattern=r"^[0-9a-f]{64}$")
    attempt_count: int = Field(strict=True, ge=1, le=1000)


def _task(job: ProcessingJobModel, agent: EtsySpyAgent) -> dict:
    payload = job.payload_json if isinstance(job.payload_json, dict) else {}
    return {
        "task": {
            "id": job.id, "listing_key": job.entity_id, "tenant_id": agent.tenant_id,
            "attempt_count": job.attempt_count,
            "engine": "auto", "source": payload.get("source"),
            "source_scope": payload.get("source_scope", "picked"),
            "rights_status": "unverified",
            "manual_qa_required": True,
            **({"execution_provider": GEMINI_WEB_PROVIDER}
               if _gemini_web_job(payload) else {}),
            **({"execution_mode": "orchestrator_v1"}
               if payload.get("execution_mode") == "orchestrator_v1" else {}),
        },
        "lease_token": _lease_token(agent, job),
        "lease_expires_at": job.lease_expires_at.isoformat() if job.lease_expires_at else None,
    }


async def _bounded_json(request: Request, limit: int) -> dict:
    if int(request.headers.get("content-length", "0") or "0") > limit:
        raise HTTPException(413, "Receipt payload too large")
    size = 0
    data = bytearray()
    async for piece in request.stream():
        size += len(piece)
        if size > limit:
            raise HTTPException(413, "Receipt payload too large")
        data.extend(piece)
    try:
        parsed = json.loads(data)
    except (ValueError, UnicodeDecodeError):
        raise HTTPException(422, "Invalid JSON") from None
    if not isinstance(parsed, dict):
        raise HTTPException(422, "JSON object required")
    return parsed


def _storage_path(tenant: str, job_id: str) -> Path:
    configured = os.getenv("CAM_ETSY_EXTRACTION_STORAGE_ROOT", "")
    root = Path(configured)
    if not configured or not root.is_absolute():
        raise HTTPException(503, "Persistent Etsy extraction storage is not configured")
    tenant_safe = hashlib.sha256(tenant.encode()).hexdigest()[:24]
    # Job IDs are generated server-side UUIDs, never user-provided paths.
    try:
        UUID(job_id)
    except ValueError:
        raise HTTPException(422, "Invalid job ID") from None
    return root / tenant_safe / (job_id + ".png")


def _verify_png(raw: bytes, *, max_bytes: int = MAX_PNG_BYTES) -> None:
    """Validate bounded RGBA PNG chunk structure and CRC before storing.

    Full pixel decoding and visual fidelity remain a separate manual QA gate.
    """
    if len(raw) < 57 or len(raw) > max_bytes:
        raise HTTPException(422, "Invalid PNG size")
    if raw[:8] != bytes([137, 80, 78, 71, 13, 10, 26, 10]):
        raise HTTPException(422, "PNG signature invalid")
    position, found_image, found_end = 8, False, False
    first = True
    while position + 12 <= len(raw):
        length = int.from_bytes(raw[position:position + 4], "big")
        end = position + 12 + length
        if length > max_bytes or end > len(raw):
            raise HTTPException(422, "Malformed PNG chunk size")
        kind = raw[position + 4:position + 8]
        data = raw[position + 8:position + 8 + length]
        observed = int.from_bytes(raw[position + 8 + length:end], "big")
        expected = binascii.crc32(kind + data) & 0xFFFFFFFF
        if observed != expected:
            raise HTTPException(422, "PNG chunk CRC invalid")
        if first:
            if kind != b"IHDR" or length != 13:
                raise HTTPException(422, "PNG IHDR missing")
            width = int.from_bytes(data[0:4], "big")
            height = int.from_bytes(data[4:8], "big")
            if (width, height) != (4500, 5400) or data[8:13] != bytes([8, 6, 0, 0, 0]):
                raise HTTPException(422, "Output must be RGBA 4500x5400 8-bit")
        if kind == b"IDAT":
            found_image = True
        if kind == b"IEND":
            if length != 0 or end != len(raw):
                raise HTTPException(422, "PNG IEND invalid")
            found_end = True
            break
        first = False
        position = end
    if not (found_image and found_end):
        raise HTTPException(422, "PNG image chunks incomplete")


REVIEW_FLAGS = {"low_native_resolution", "upscaled_preview", "edge_noise"}


def _validated_review_evidence(payload: dict, status: str) -> tuple[str | None, dict | None]:
    """Bound optional worker QA metadata. Never infer print or IP clearance."""
    reason = payload.get("reason")
    if reason is not None and (
        not isinstance(reason, str) or not re.fullmatch(r"[a-z0-9_]{2,72}", reason)
    ):
        raise HTTPException(422, "Invalid extraction reason")
    raw = payload.get("qa")
    if raw is None:
        return reason, None  # Older journal receipts remain replayable.
    required = {"source_resolution", "cropped_artwork", "foreground_coverage",
                "border_noise", "upscale_factor", "review_flags",
                "print_ready", "ocr_verified", "rights_verified"}
    if status != "needs_review" or not isinstance(raw, dict) or set(raw) != required:
        raise HTTPException(422, "Unexpected extraction QA fields")
    for field in ("print_ready", "ocr_verified", "rights_verified"):
        if raw[field] is not False:
            raise HTTPException(422, "Unverified source cannot be print or rights cleared")
    dimensions = {}
    for field in ("source_resolution", "cropped_artwork"):
        value = raw[field]
        if (not isinstance(value, list) or len(value) != 2 or
            any(type(item) is not int or item < 1 or item > 32000 for item in value)):
            raise HTTPException(422, "Invalid original extraction dimensions")
        dimensions[field] = value
    if any(dimensions["cropped_artwork"][i] > dimensions["source_resolution"][i]
           for i in range(2)):
        raise HTTPException(422, "Original artwork exceeds source dimensions")
    coverage, upscale = raw["foreground_coverage"], raw["upscale_factor"]
    if (type(coverage) not in (int, float) or not math.isfinite(coverage) or
        not 0 <= coverage <= 1 or type(upscale) not in (int, float) or
        not math.isfinite(upscale) or not 0 < upscale <= 1000):
        raise HTTPException(422, "Invalid extraction confidence metrics")
    noise, flags = raw["border_noise"], raw["review_flags"]
    if type(noise) is not int or not 0 <= noise <= 255:
        raise HTTPException(422, "Invalid image border noise")
    if (not isinstance(flags, list) or len(flags) > len(REVIEW_FLAGS) or
        any(flag not in REVIEW_FLAGS for flag in flags) or len(set(flags)) != len(flags)):
        raise HTTPException(422, "Untrusted review flag")
    return reason, {
        **dimensions, "foreground_coverage": float(coverage),
        "border_noise": noise, "upscale_factor": float(upscale),
        "review_flags": sorted(flags), "print_ready": False,
        "ocr_verified": False, "rights_verified": False,
    }


ORCHESTRATOR_QA_FIELDS = {
    "schema", "method", "width", "height", "dpi",
    "alpha_pixel_verified", "transparent_fraction",
    "border_transparent_fraction", "qa_status", "review_flags",
    "manual_text_review_required", "manual_artwork_review_required",
    "print_ready", "ocr_verified", "rights_verified",
}


def _validated_orchestrator_evidence(
    payload: dict, status: str, engine: str
) -> tuple[str | None, dict]:
    """Authenticated, pinned-v1 PNG provenance. This is *not* commercial approval."""
    reason = payload.get("reason")
    if reason is not None and (not isinstance(reason, str) or
                               not re.fullmatch(r"[a-z0-9_]{2,72}", reason)):
        raise HTTPException(422, "Invalid orchestrator reason")
    qa = payload.get("qa")
    if (status != "needs_review" or not isinstance(qa, dict) or
        set(qa) != ORCHESTRATOR_QA_FIELDS or
        qa.get("schema") != "cam-image-orchestrator-qa-v1" or
        qa.get("method") != engine):
        raise HTTPException(422, "Orchestrator review evidence required")
    if (any(qa.get(name) is not False for name in
            ("print_ready", "ocr_verified", "rights_verified")) or
        qa.get("alpha_pixel_verified") is not True or
        qa.get("manual_artwork_review_required") is not True or
        type(qa.get("manual_text_review_required")) is not bool or
        (engine == "chatgpt_assisted" and
         qa.get("manual_text_review_required") is not True)):
        raise HTTPException(422, "Orchestrator cannot approve artwork or rights")
    if (type(qa.get("width")) is not int or qa["width"] != 4500 or
        type(qa.get("height")) is not int or qa["height"] != 5400 or
        type(qa.get("dpi")) is not int or qa["dpi"] != 300 or
        qa.get("qa_status") != "needs_review"):
        raise HTTPException(422, "Orchestrator output must be review-only print-size PNG")
    fractions = {}
    for key, minimum in (("transparent_fraction", 0.02),
                         ("border_transparent_fraction", 0.55)):
        value = qa[key]
        if (type(value) not in (float, int) or not math.isfinite(value) or
            not minimum <= value <= 1):
            raise HTTPException(422, "Unverified transparent background")
        fractions[key] = float(value)
    flags = qa["review_flags"]
    if (not isinstance(flags, list) or len(flags) > 8 or
        any(not isinstance(x, str) or
            not re.fullmatch(r"[a-z_]{2,40}", x) for x in flags) or
        len(set(flags)) != len(flags)):
        raise HTTPException(422, "Invalid orchestrator review flags")
    return reason, {**qa, **fractions, "review_flags": sorted(flags)}


@image_router.post("", status_code=201)
async def pair_image_agent(
    request: Request, principal: CurrentPrincipal = Depends(MANAGE),
    db: Session = Depends(get_db),
):
    data = await _bounded_json(request, 4096)
    label = text(data.get("name"), 64, required=True)
    agent, token = create_agent(db, principal.active_tenant_id,
                                IMAGE_AGENT_NAME_PREFIX + label)
    return {"agent_id": agent.id, "token": token,
            "tenant_id": principal.active_tenant_id,
            "notice": "Dedicated Image Agent secret. Save on the Windows D: drive only."}


@image_router.get("")
def list_image_agents(principal: CurrentPrincipal = Depends(READ),
                      db: Session = Depends(get_db)):
    agents = db.scalars(select(EtsySpyAgent).where(
        EtsySpyAgent.tenant_id == principal.active_tenant_id,
        EtsySpyAgent.name.startswith(IMAGE_AGENT_NAME_PREFIX),
    ).order_by(desc(EtsySpyAgent.created_at))).all()
    return {"items": [
        {"id": a.id, "name": a.name, "active": a.active,
         "last_seen_at": a.last_seen_at, "extension_monitor": device_view(a, utcnow())} for a in agents
    ]}


@image_router.get("/overview")
def read_image_agent_overview(principal: CurrentPrincipal = Depends(READ),
                              db: Session = Depends(get_db)):
    """Tenant-scoped 200/day extraction pilot metrics; safe when worker is off."""
    return {**extraction_overview(db, principal.active_tenant_id),
            "orchestrator_enabled": orchestrator_enabled(),
            "orchestrator_contract": "v1"}


@image_router.get("/simple-v3")
def simple_v3_view(principal: CurrentPrincipal = Depends(READ), db: Session = Depends(get_db)):
    from .simple_v3 import dashboard, html
    return Response(html(dashboard(db, principal.active_tenant_id)), media_type="text/html", headers={
        "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff",
        "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; frame-ancestors 'none'; base-uri 'none'"
    })


@image_router.get("/simple-v3/status")
def simple_v3_status(response: Response, principal: CurrentPrincipal = Depends(READ), db: Session = Depends(get_db)):
    from .simple_v3 import dashboard
    response.headers["Cache-Control"] = "no-store"
    return dashboard(db, principal.active_tenant_id)


@image_router.get("/{agent_id}/probe")
def probe_image_agent(
    agent_id: str, authorization: str | None = Header(None),
    db: Session = Depends(get_db),
):
    """Read-only transport handshake; valid even when extraction is disabled.

    No claims, listing reads, PNG transfers, or backfill are triggered. Dedicated
    device credentials cannot access Scout APIs with this role.
    """
    agent = _authenticate(db, agent_id, authorization)
    agent.last_seen_at = utcnow()
    db.commit()
    return {
        "paired": True,
        "agent_id": agent.id,
        "tenant_id": agent.tenant_id,
        "transport_enabled": transport_enabled(),
        "storage_ready": (design_storage_capacity() if orchestrator_enabled()
                          else storage_capacity())["ready"],
        "daily_cap": daily_cap(),
        "claimed_today": claimed_today(db, agent.tenant_id),
        "lease_protocol": "v1",
        "orchestrator_enabled": orchestrator_enabled(),
        "orchestrator_contract": "v1",
        "native_master_supported": True,
        "local_upscale_v1": True,
        "native_master_contract": "native_master_v2",
        "gemini_web_supported": _gemini_web_agent(agent),
        "gemini_web_contract": "v1" if _gemini_web_agent(agent) else None,
        "gemini_web_claim_ready": bool(_gemini_web_agent(agent) and gemini_web_enabled()
                                       and transport_enabled() and orchestrator_enabled()),
        "harness_heartbeat_supported": True,
        "harness_heartbeat_ready": bool(
            external_heartbeat_enabled() and external_heartbeat_signing_key()
        ),
        "harness_executor_session_fence_supported": True,
        "harness_executor_session_fence_ready": bool(
            executor_session_fence_enabled() and transport_enabled()
            and orchestrator_enabled()
        ),
        "harness_idle_attestation_supported": True,
        "harness_idle_attestation_ready": bool(
            idle_attestation_enabled() and external_heartbeat_signing_key()
            and transport_enabled() and orchestrator_enabled()
        ),
    }


@image_router.get("/{agent_id}/extraction-queue")
def read_agent_extraction_queue(
    agent_id: str, authorization: str | None = Header(None),
    db: Session = Depends(get_db),
):
    """Read-only, tenant-scoped queue counts for the paired Image Agent.

    The browser's local children are counted separately. This endpoint
    never claims, retries or exposes listing IDs, source URLs or artwork.
    """
    agent = _authenticate(db, agent_id, authorization)
    now = utcnow()
    job = ProcessingJobModel
    waiting = job.status.in_(("pending", "retry"))
    eligible = job.attempt_count < job.max_attempts
    manual = or_(
        job.payload_json["retry"]["source_job_id"].as_string().is_not(None),
        job.payload_json["thumbnail_override_url"].as_string().is_not(None),
    )
    active_statuses = ("pending", "retry", "processing")
    active_ids = list(
        db.scalars(
            select(job.entity_id)
            .where(
                job.tenant_id == agent.tenant_id,
                job.job_type == EXTRACTION_JOB_TYPE,
                job.provider_key == EXTRACTION_ENGINE,
                job.entity_type == "etsy_listing",
                job.cancellation_requested.is_(False),
                job.status.in_(active_statuses),
            )
            .distinct()
            .limit(1000)
        )
    )
    if not active_ids:
        ready = delayed = retries = exhausted = processing = processing_retry = expired = eligible_waiting = 0
    else:
        scoped_keys = active_ids if len(active_ids) < 1000 else None
        rows = db.execute(select(
            func.count().filter(waiting & eligible & (job.next_attempt_at <= now)),
            func.count().filter(waiting & eligible & (job.next_attempt_at > now)),
            func.count().filter(waiting & eligible & manual),
            func.count().filter(waiting & ~eligible),
            func.count().filter(job.status == "processing"),
            func.count().filter((job.status == "processing") & manual),
            func.count().filter((job.status == "processing") & (job.lease_expires_at <= now)),
            func.count().filter(waiting & eligible & (job.payload_json["source_scope"].as_string() == "eligible")),
        ).where(
            job.tenant_id == agent.tenant_id,
            job.job_type == EXTRACTION_JOB_TYPE,
            job.provider_key == EXTRACTION_ENGINE,
            job.entity_type == "etsy_listing",
            job.cancellation_requested.is_(False),
            job.status.in_(active_statuses),
            extraction_access_condition(agent.tenant_id, db=db, listing_keys=scoped_keys),
        )).one()
        ready, delayed, retries, exhausted, processing, processing_retry, expired, eligible_waiting = map(int, rows)
    return {"protocol": "cam-extraction-queue-v1", "complete": True,
            "ready": ready, "delayed": delayed, "waiting": ready + delayed,
            "manual_retry": retries, "exhausted": exhausted,
            "processing": processing, "manual_retry_processing": processing_retry,
            "expired_processing": expired,
            "eligible_waiting": eligible_waiting,
            "eligible_available": eligible_available_count(db, agent.tenant_id),
            "eligible_enabled": eligible_extraction_enabled(),
            "observed_at": now.isoformat()}


@image_router.post("/{agent_id}/claim")
def claim_image_job(
    agent_id: str, authorization: str | None = Header(None),
    x_cam_image_worker: str | None = Header(None),
    x_cam_executor_session: str | None = Header(None),
    db: Session = Depends(get_db),
):
    agent = _authenticate(db, agent_id, authorization)
    _enabled()
    requested_gemini = x_cam_image_worker == GEMINI_WEB_WORKER_HEADER
    if requested_gemini != _gemini_web_agent(agent):
        raise HTTPException(403, "Gemini Web requires its dedicated paired worker and header")
    requested_orchestrator = requested_gemini or x_cam_image_worker == "orchestrator-v1"
    require_session = requested_gemini or (requested_orchestrator and executor_session_fence_enabled())
    session_id = (
        normalized_executor_session(x_cam_executor_session)
        if require_session else None
    )
    if require_session and session_id is None:
        raise HTTPException(422, "Canonical executor session UUIDv4 required")
    # Disk walks and provider readiness must not occupy the tenant claim lock.
    # Existing lease recovery below never depends on new-work capacity.
    capacity = design_storage_capacity() if requested_orchestrator else storage_capacity()
    # Advisory transaction lock, NOT the agent row: /result and /check-job
    # update that row after locking a job, so reversing row-lock order could
    # otherwise deadlock active workers. No new DB table or instance.
    _serialize_image_claim(db, agent.tenant_id)
    # Re-check an already authenticated credential after a concurrent
    # revocation/rotation committed while this claim waited for the lock.
    authorized = db.scalar(select(EtsySpyAgent.id).where(
        EtsySpyAgent.id == agent.id,
        EtsySpyAgent.tenant_id == agent.tenant_id,
        EtsySpyAgent.active.is_(True),
        EtsySpyAgent.token_hash == agent.token_hash,
        EtsySpyAgent.name.startswith(IMAGE_AGENT_NAME_PREFIX),
    ).limit(1))
    if authorized is None:
        raise HTTPException(401, "Image Agent credential was revoked")
    worker = "etsy-image:" + agent.id
    now = utcnow()
    from .picked_fleet import preparing
    if requested_orchestrator and preparing(db,agent.tenant_id,agent.id,now):
        return {"task":None,"pause_reason":"preparing_role"}
    # Even an expired processing lease is unresolved until /check-job or a
    # fenced reclaim. Returning another task here strands the first one.
    raw_owned = list(db.scalars(select(ProcessingJobModel).where(
        ProcessingJobModel.tenant_id == agent.tenant_id,
        ProcessingJobModel.job_type == EXTRACTION_JOB_TYPE,
        ProcessingJobModel.claimed_by == worker,
        ProcessingJobModel.status == "processing",
        ProcessingJobModel.cancellation_requested.is_(False),
    ).order_by(ProcessingJobModel.claimed_at.desc(),
               ProcessingJobModel.id.desc()).limit(8)))
    owned = [j for j in raw_owned if extraction_job_allowed(db, agent.tenant_id, j)][:2]
    if len(owned) > 1:
        return {"task": None, "pause_reason": "conflicting_processing_claims"}
    previous = owned[0] if owned else None
    if previous is not None:
        payload = previous.payload_json if isinstance(previous.payload_json, dict) else {}
        if _gemini_web_job(payload) != requested_gemini:
            return {"task": None, "pause_reason": "existing_provider_task_requires_completion"}
        if (payload.get("execution_mode") == "orchestrator_v1") != requested_orchestrator:
            return {"task": None, "pause_reason": "existing_mode_task_requires_completion"}
        expires = previous.lease_expires_at
        if expires is None:
            return {"task": None, "pause_reason": "existing_lease_missing"}
        expires = expires.replace(tzinfo=timezone.utc) if expires.tzinfo is None else expires.astimezone(timezone.utc)
        # Gemini never creates a new browser attempt after lease expiry.
        # The exact owner/session can recover the SAME lease via /check-job.
        if expires > now or requested_gemini:
            if not session_fence_matches(
                previous.payload_json, tenant_id=agent.tenant_id,
                agent_id=agent.id, job_id=previous.id,
                attempt_count=previous.attempt_count,
                presented_session=x_cam_executor_session,
            ):
                return {"task": None, "pause_reason": "executor_session_conflict"}
            return _task(previous, agent)
    if previous is None and requested_orchestrator and not requested_gemini:
        from .simple_v3 import unavailable
        from .picked_fleet import rows, ROSTER
        roster = db.scalar(rows(agent.tenant_id, ROSTER).where(ProcessingJobModel.entity_id == agent.id))
        pause = unavailable(roster, now)
        if pause:
            return {"task": None, "pause_reason": pause}
    if requested_gemini and not gemini_web_enabled():
        return {"task": None, "pause_reason": "gemini_web_not_enabled"}
    if requested_orchestrator and not orchestrator_enabled():
        return {"task": None, "pause_reason": "orchestrator_not_enabled"}
    if orchestrator_enabled() and not requested_orchestrator:
        return {"task": None, "pause_reason": "orchestrator_device_upgrade_required"}
    # Conservative per-tenant cap for the requested ~200/day workload.
    # Existing leased work can still renew through /check-job.
    if claimed_today(db, agent.tenant_id) >= daily_cap():
        agent.last_seen_at = now
        db.commit()
        return {"task": None, "pause_reason": "daily_cap_reached"}
    if not capacity["ready"]:
        agent.last_seen_at = now
        db.commit()
        return {"task": None, "pause_reason": capacity["reason"]}
    from .sms_listing_idea_lifecycle import render_allowed, render_blocked, RENDER_HOLD_REASON
    from . import design_retry
    if previous is not None:
        # Prioritize the device's expired job before any new queue work.
        if render_blocked(db, agent.tenant_id, previous.entity_id):
            return {"task": None, "pause_reason": RENDER_HOLD_REASON}
        # FOR UPDATE SKIP LOCKED fences cross-device recovery; if another
        # worker is reclaiming the row, retry rather than claim two jobs.
        job = db.scalar(select(ProcessingJobModel).where(
            ProcessingJobModel.id == previous.id,
            ProcessingJobModel.tenant_id == agent.tenant_id,
            ProcessingJobModel.job_type == EXTRACTION_JOB_TYPE,
            ProcessingJobModel.claimed_by == worker,
            ProcessingJobModel.status == "processing",
            ProcessingJobModel.lease_expires_at <= now,
            ProcessingJobModel.cancellation_requested.is_(False),
            ProcessingJobModel.attempt_count < ProcessingJobModel.max_attempts,
            extraction_access_condition(
                agent.tenant_id, db=db, listing_keys=[previous.entity_id]
            ),
        ).with_for_update(skip_locked=True).limit(1))
        if job is None:
            return {"task": None, "pause_reason": "existing_lease_not_reclaimable"}
        if (requested_orchestrator and (job.payload_json.get("retry") or {}).get("kind") == design_retry.KIND
                and (design_retry.busy(db, agent.tenant_id, now) or eligible_available_count(db, agent.tenant_id))):
            return {"task": None, "pause_reason": "design_retry_waiting_for_new_work"}
    else:
        # Current Picked membership, not historical source_scope or numeric
        # retry priority, is the authority for extraction scheduling.
        picked = ProcessingJobModel.entity_id.in_(
            select(EtsySpyPicked.listing_key).where(
                EtsySpyPicked.tenant_id == agent.tenant_id,
            )
        )
        if requested_orchestrator:
            scopes = _orchestrator_scope_order(db, agent.tenant_id)
        else:
            # Legacy devices still require the entire Picked queue to drain.
            picked_backlog = db.scalar(select(ProcessingJobModel.id).where(
                ProcessingJobModel.tenant_id == agent.tenant_id,
                ProcessingJobModel.job_type == EXTRACTION_JOB_TYPE,
                ProcessingJobModel.provider_key == EXTRACTION_ENGINE,
                ProcessingJobModel.status.in_(("pending", "retry", "processing")),
                ProcessingJobModel.cancellation_requested.is_(False),
                or_(ProcessingJobModel.status == "processing",
                    ProcessingJobModel.attempt_count < ProcessingJobModel.max_attempts),
                picked,
                render_allowed(agent.tenant_id, ProcessingJobModel.entity_id),
            ).limit(1)) is not None
            scopes = ("picked",) if picked_backlog else ("picked", "eligible")

        candidate_filters = (
            render_allowed(agent.tenant_id, ProcessingJobModel.entity_id),
            ProcessingJobModel.tenant_id == agent.tenant_id,
            ProcessingJobModel.job_type == EXTRACTION_JOB_TYPE,
            ProcessingJobModel.provider_key == EXTRACTION_ENGINE,
            or_(
                and_(
                    ProcessingJobModel.status.in_(("pending", "retry")),
                    ProcessingJobModel.next_attempt_at <= now,
                ),
                and_(
                    ProcessingJobModel.status == "processing",
                    ProcessingJobModel.lease_expires_at <= now,
                    not requested_gemini,
                    # A sent Gemini attempt must not be stolen on timeout.
                    ProcessingJobModel.payload_json["execution_provider"].as_string()
                    .is_distinct_from(GEMINI_WEB_PROVIDER),
                ),
            ),
            ProcessingJobModel.cancellation_requested.is_(False),
            ProcessingJobModel.attempt_count < ProcessingJobModel.max_attempts,
            # Reviewed retries never bypass a refusal by switching providers.
            or_(ProcessingJobModel.payload_json["retry"]["provider"].as_string().is_(None),
                ProcessingJobModel.payload_json["retry"]["provider"].as_string()
                == ("gemini_web" if requested_gemini else "chatgpt")),
            # Retrying a Gemini row also requires explicit reconciliation;
            # never silently reroute an ambiguous provider result.
            ProcessingJobModel.payload_json["execution_provider"].as_string()
            .is_distinct_from(GEMINI_WEB_PROVIDER),
        )
        base_candidates = (
            select(ProcessingJobModel)
            .where(*candidate_filters)
            .order_by(desc(ProcessingJobModel.priority), ProcessingJobModel.created_at,
                      ProcessingJobModel.id)
            .with_for_update(skip_locked=True).limit(1)
        )
        # New design work wins across BOTH queues. Eligible may have listings
        # without any job row yet. Existing queued recoveries must yield too.
        kind = ProcessingJobModel.payload_json["retry"]["kind"].as_string()
        primary_base = base_candidates.where(kind.is_distinct_from(design_retry.KIND))
        job = None
        for dispatch_scope in scopes:
            if dispatch_scope == "eligible":
                from .extraction import newest_eligible_job
                unpicked_ids = list(
                    db.scalars(
                        select(ProcessingJobModel.entity_id)
                        .where(*candidate_filters, kind.is_distinct_from(design_retry.KIND), ~picked)
                        .distinct()
                        .limit(500)
                    )
                )
                if not unpicked_ids:
                    job = enqueue_next_eligible(db, agent.tenant_id)
                else:
                    scoped_keys = unpicked_ids if len(unpicked_ids) < 500 else None
                    job = newest_eligible_job(
                        db,
                        agent.tenant_id,
                        primary_base.where(
                            ~picked,
                            extraction_access_condition(
                                agent.tenant_id, db=db, listing_keys=scoped_keys
                            ),
                        ),
                        listing_keys=scoped_keys,
                    )
            else:
                job = db.scalar(primary_base.where(picked))
                if job is None and requested_orchestrator:
                    from .picked_fleet import maybe_yield
                    if maybe_yield(db, agent.tenant_id, agent.id, now):
                        agent.last_seen_at = now
                        db.commit()
                        return {"task":None}
            if job is not None:
                break
        if job is None and requested_orchestrator and not design_retry.busy(db, agent.tenant_id, now):
            # Do not discover more Eligible listings in this pass. Drain queued
            # recoveries before creating another one, under the same tenant lock.
            rec_filters = (
                *candidate_filters,
                kind == design_retry.KIND,
                design_retry.other_account(agent),
                *([ProcessingJobModel.attempt_count == 0] if requested_gemini else []),
            )
            for refill in (False, True):
                if refill and not design_retry.replenish(db, agent.tenant_id, now):
                    break
                rec_ids = list(
                    db.scalars(
                        select(ProcessingJobModel.entity_id)
                        .where(*rec_filters)
                        .distinct()
                        .limit(500)
                    )
                )
                if not rec_ids:
                    continue
                rec_scoped = rec_ids if len(rec_ids) < 500 else None
                recoveries = base_candidates.where(
                    kind == design_retry.KIND,
                    design_retry.other_account(agent),
                    extraction_access_condition(
                        agent.tenant_id, db=db, listing_keys=rec_scoped
                    ),
                )
                if requested_gemini:
                    # An expired ChatGPT lease remains in its original provider lane.
                    recoveries = recoveries.where(ProcessingJobModel.attempt_count == 0)
                for dispatch_scope in scopes:
                    job = db.scalar(recoveries.where(picked if dispatch_scope == "picked" else ~picked))
                    if job is not None:
                        break
                if job is not None:
                    break
    if job is None:
        agent.last_seen_at = utcnow()
        db.commit()
        return {"task": None}
    if render_blocked(db, agent.tenant_id, job.entity_id):
        db.rollback()
        return {"task": None, "pause_reason": RENDER_HOLD_REASON}
    if requested_orchestrator:
        # Live lease replays returned above. Reclaiming an expired lease is
        # a new dispatch and must recheck signals received since the last one.
        if design_retry.reclaim_exhausted(db, agent.tenant_id, job):
            # Retire the expired lease so it cannot starve the rest of the
            # queue. Preserve history and expose the failure for manual review.
            job.status = "failed"
            job.last_error_code = "design_retry_exhausted"
            job.completed_at, job.lease_expires_at = now, None
            db.commit()
            return {"task": None, "pause_reason": "design_retry_exhausted"}
        if not design_retry.dispatchable(db, agent.tenant_id, job):
            job.cancellation_requested = True
            job.status = "failed"
            job.last_error_code = "design_retry_superseded"
            job.completed_at = now
            db.commit()
            return {"task": None, "pause_reason": "design_retry_superseded"}
        if previous is not None and (job.payload_json.get("retry") or {}).get("kind") == design_retry.KIND:
            # A fresh /claim for an expired non-Gemini retry would spend
            # another turn on the same account. Release it without charging
            # a turn and retain claimed_by for the next candidate check.
            # Live replays and same-lease /check-job renewals stay unchanged.
            job.status, job.lease_expires_at, job.next_attempt_at = "retry", None, now
            agent.last_seen_at = now
            db.commit()
            return {"task": None, "pause_reason": "design_retry_waiting_for_other_account"}
        if (previous is None and not job.attempt_count and design_retry.enabled(agent.tenant_id)
                and not (job.payload_json.get("retry") or {}).get("provider")):
            job.payload_json = {**job.payload_json, design_retry.TRACK: True}
    job.status = "processing"
    job.claimed_by = worker
    job.claimed_at = now
    job.lease_expires_at = now + timedelta(minutes=30)
    job.attempt_count += 1
    payload = job.payload_json if isinstance(job.payload_json, dict) else {}
    if requested_orchestrator or SESSION_FENCE_FIELD in payload:
        updated_payload = dict(payload)
        if requested_orchestrator:
            updated_payload["execution_mode"] = "orchestrator_v1"
            if previous is None:
                updated_payload["dispatch_scope"] = dispatch_scope
        if requested_gemini:
            updated_payload["execution_provider"] = GEMINI_WEB_PROVIDER
        job.payload_json = bind_session_fence(
            updated_payload, tenant_id=agent.tenant_id, agent_id=agent.id,
            job_id=job.id, attempt_count=job.attempt_count,
            session_id=session_id,
        )
    agent.last_seen_at = job.claimed_at
    db.commit()
    return _task(job, agent)


@image_router.post("/{agent_id}/harness-idle-attestation")
async def report_image_agent_idle(
    agent_id: str, request: Request,
    authorization: str | None = Header(None),
    db: Session = Depends(get_db),
):
    """Short-lived signed self-report. Never a browser readiness or slot lease."""
    if not idle_attestation_enabled():
        raise HTTPException(404, "Not found")
    agent = await run_in_threadpool(_authenticate, db, agent_id, authorization)
    if get_settings().AI_EMERGENCY_STOP_ENABLED:
        raise HTTPException(503, "Emergency stop enabled")
    if not transport_enabled() or not orchestrator_enabled():
        raise HTTPException(503, "Image Agent orchestration not ready")
    key = external_heartbeat_signing_key()
    if key is None:
        raise HTTPException(503, "Idle attestation signing key unavailable")
    try:
        data = await _bounded_json(request, 4096)
    except ClientDisconnect:
        return Response(status_code=499, headers={"Cache-Control": "no-store"})
    return await run_in_threadpool(_finish_report_image_agent_idle, db, agent, data, key)


def _finish_report_image_agent_idle(db, agent, data, key):
    try:
        payload = IdleImageAgentReportRequest.model_validate(data)
    except ValidationError as exc:
        raise HTTPException(422, "Invalid idle attestation report") from exc
    unresolved = db.scalar(select(ProcessingJobModel.id).where(
        ProcessingJobModel.tenant_id == agent.tenant_id,
        ProcessingJobModel.job_type == EXTRACTION_JOB_TYPE,
        ProcessingJobModel.claimed_by == "etsy-image:" + agent.id,
        ProcessingJobModel.status == "processing",
    ).limit(1))
    if unresolved is not None:
        raise HTTPException(409, "Device has unresolved processing claim")
    receipt = issue_idle_attestation(
        tenant_id=agent.tenant_id, agent_id=agent.id,
        session_id=str(payload.session_id), sequence=payload.sequence,
        signing_key=key,
    )
    return {
        "status": "server_attested_device_idle_report",
        "protocol": IDLE_REPORT_PROTOCOL,
        "receipt": receipt,
        "report_source": "paired_device_self_report",
        "independent_browser_idle_verified": False,
        "verified_free_slots": 0,
        "reservation_created": False,
        "dispatch_allowed": False,
        "execution_enabled": False,
    }


@image_router.post("/{agent_id}/harness-idle-verify")
async def verify_paired_image_idle_report(
    agent_id: str, request: Request,
    authorization: str | None = Header(None),
    db: Session = Depends(get_db),
):
    """A paired device may verify its own short-lived receipt, not claim a slot."""
    if not idle_attestation_enabled():
        raise HTTPException(404, "Not found")
    agent = _authenticate(db, agent_id, authorization)
    key = external_heartbeat_signing_key()
    if key is None:
        raise HTTPException(503, "Idle attestation signing key unavailable")
    data = await _bounded_json(request, 4096)
    try:
        payload = IdleAttestationReplayRequest.model_validate(data)
    except ValidationError as exc:
        raise HTTPException(422, "Invalid idle attestation receipt") from exc
    unresolved = db.scalar(select(ProcessingJobModel.id).where(
        ProcessingJobModel.tenant_id == agent.tenant_id,
        ProcessingJobModel.job_type == EXTRACTION_JOB_TYPE,
        ProcessingJobModel.claimed_by == "etsy-image:" + agent.id,
        ProcessingJobModel.status == "processing",
    ).limit(1)) is not None
    observed = verify_idle_attestation(
        payload.receipt, signing_key=key,
        tenant_id=agent.tenant_id, agent_id=agent.id,
        agent_active=bool(agent.active), unresolved_claims=unresolved,
    )
    return observed


@image_router.post("/{agent_id}/harness-heartbeat")
async def attest_image_job_heartbeat(
    agent_id: str, request: Request,
    authorization: str | None = Header(None),
    x_cam_executor_session: str | None = Header(None),
    db: Session = Depends(get_db),
):
    """Opt-in, short-lived authenticated heartbeat; never renews a lease.

    Kept separate from the historical check-job recovery contract. A device
    must still use check-job/result under their existing lease fences.
    """
    if not external_heartbeat_enabled():
        raise HTTPException(404, "Not found")
    agent = await run_in_threadpool(_authenticate, db, agent_id, authorization)
    if get_settings().AI_EMERGENCY_STOP_ENABLED:
        raise HTTPException(503, "Emergency stop enabled")
    key = external_heartbeat_signing_key()
    if key is None:
        raise HTTPException(503, "Heartbeat signing key unavailable")
    payload = await _bounded_json(request, 4096)
    return await run_in_threadpool(_finish_attest_image_job_heartbeat, db, agent, payload, key, x_cam_executor_session)


def _finish_attest_image_job_heartbeat(db, agent, payload, key, x_cam_executor_session):
    try:
        body = ExternalJobHeartbeatRequest.model_validate(payload)
    except ValidationError as exc:
        raise HTTPException(422, "Invalid external heartbeat payload") from exc

    job = db.scalar(select(ProcessingJobModel).where(
        ProcessingJobModel.id == str(body.job_id),
        ProcessingJobModel.tenant_id == agent.tenant_id,
        ProcessingJobModel.job_type == EXTRACTION_JOB_TYPE,
    ).with_for_update())
    if job is None:
        raise HTTPException(404, "Image job not found")
    if not hmac.compare_digest(body.lease_token, _lease_token(agent, job)):
        raise HTTPException(409, "Stale image job lease")
    if not session_fence_matches(
        job.payload_json, tenant_id=agent.tenant_id, agent_id=agent.id,
        job_id=job.id, attempt_count=job.attempt_count,
        presented_session=x_cam_executor_session,
    ):
        raise HTTPException(409, "Executor session does not own this lease")
    if not extraction_job_allowed(db, agent.tenant_id, job):
        raise HTTPException(409, "Image job is no longer Picked or Eligible")

    clock = utcnow()
    try:
        record = issue_external_heartbeat(
            job, agent_id=agent.id, expected_attempt=body.attempt_count,
            signing_key=key, now=clock,
        )
    except ExternalHeartbeatRejected as exc:
        raise HTTPException(409, str(exc)) from None

    # The DB row is locked so a concurrent claim, cancellation or final result
    # cannot invalidate the attempt between validation and attestation.
    # Single bounded evidence replaces itself; no unbounded heartbeat log.
    job.payload_json = {
        **(job.payload_json if isinstance(job.payload_json, dict) else {}),
        EVIDENCE_FIELD: record,
    }
    job.updated_at = clock
    agent.last_seen_at = clock
    db.commit()
    return {
        "status": "authenticated_heartbeat_observed",
        "job_id": job.id,
        "attempt_count": record["attempt_count"],
        "heartbeat_id": record["signature"][:32],
        "issued_at": datetime.fromtimestamp(
            record["issued_epoch"], timezone.utc,
        ).isoformat(),
        "expires_at": datetime.fromtimestamp(
            record["expires_epoch"], timezone.utc,
        ).isoformat(),
        "lease_renewed": False,
        "executor_slot_reserved": False,
        "dispatch_allowed": False,
        "execution_enabled": False,
    }


@image_router.post("/{agent_id}/check-job")
async def check_and_renew_image_job(
    agent_id: str, request: Request, authorization: str | None = Header(None),
    x_cam_executor_session: str | None = Header(None),
    db: Session = Depends(get_db),
):
    """Bounded, replay-safe lease check before extraction/upload.

    The same authorized device may renew its old active lease after an outage;
    another agent cannot steal the task or replace a completed receipt.
    """
    agent = await run_in_threadpool(_authenticate, db, agent_id, authorization)
    _enabled()
    body = await _bounded_json(request, 4096)
    return await run_in_threadpool(_finish_check_and_renew_image_job, db, agent, body, x_cam_executor_session)


def _finish_check_and_renew_image_job(db, agent, body, x_cam_executor_session):
    job_id = str(body.get("job_id") or "")
    job = db.scalar(select(ProcessingJobModel).where(
        ProcessingJobModel.id == job_id,
        ProcessingJobModel.tenant_id == agent.tenant_id,
    ).with_for_update())
    if (job is None or job.tenant_id != agent.tenant_id or
        job.job_type != EXTRACTION_JOB_TYPE):
        raise HTTPException(404, "Image job not found")
    gemini_job = _gemini_web_job(job.payload_json)
    if gemini_job != _gemini_web_agent(agent):
        raise HTTPException(403, "Extraction provider identity mismatch")
    if gemini_job and job.claimed_by != "etsy-image:" + agent.id:
        raise HTTPException(409, "Gemini job is no longer owned by this device")
    lease = str(body.get("lease_token") or "")
    if not hmac.compare_digest(lease, _lease_token(agent, job)):
        raise HTTPException(409, "Stale image job lease")
    if not session_fence_matches(
        job.payload_json, tenant_id=agent.tenant_id, agent_id=agent.id,
        job_id=job.id, attempt_count=job.attempt_count,
        presented_session=x_cam_executor_session,
    ):
        raise HTTPException(409, "Executor session does not own this lease")
    if job.cancellation_requested or not extraction_job_allowed(db, agent.tenant_id, job):
        return {"status": "cancelled", "job_id": job.id}
    if job.status == "completed":
        result = (job.payload_json or {}).get("result") or {}
        return {
            "status": "completed", "job_id": job.id,
            "receipt_id": result.get("receipt_id"),
            "result_status": result.get("status"),
            **({"execution_provider": result.get("execution_provider"),
                "source_sha256": result.get("source_sha256"),
                "reason": result.get("reason")} if gemini_job else {}),
            "output_sha256": result.get("output_sha256"),
        }
    if job.status == "failed":
        return {"status": "failed", "job_id": job.id}
    if job.status != "processing" or job.claimed_by != "etsy-image:" + agent.id:
        raise HTTPException(409, "Image job is no longer owned by this device")
    job.lease_expires_at = utcnow() + timedelta(minutes=30)
    agent.last_seen_at = utcnow()
    db.commit()
    return {"status": "processing", "job_id": job.id,
            "attempt_count": job.attempt_count,
            "lease_expires_at": job.lease_expires_at.isoformat()}


@image_router.post("/{agent_id}/result")
async def submit_image_result(
    agent_id: str, request: Request, authorization: str | None = Header(None),
    x_cam_executor_session: str | None = Header(None),
    db: Session = Depends(get_db),
):
    agent = _authenticate(db, agent_id, authorization)
    _enabled()
    data = await _bounded_json(request, MAX_RECEIPT_BYTES)
    job_id = str(data.get("job_id") or "")
    job = db.scalar(select(ProcessingJobModel).where(
        ProcessingJobModel.id == job_id,
    ).with_for_update())
    if (job is None or job.tenant_id != agent.tenant_id or
        job.job_type != EXTRACTION_JOB_TYPE):
        raise HTTPException(404, "Image extraction job not found")
    status = data.get("status")
    if status not in {"needs_review", "needs_ai", "failed"}:
        raise HTTPException(422, "Invalid extraction status")
    engine = data.get("engine")
    orchestrated = (isinstance(job.payload_json, dict) and
                    job.payload_json.get("execution_mode") == "orchestrator_v1")
    gemini_job = _gemini_web_job(job.payload_json)
    if gemini_job != _gemini_web_agent(agent):
        raise HTTPException(403, "Extraction provider identity mismatch")
    if gemini_job and (engine != "ai_review" or status not in {"needs_ai", "failed"}):
        raise HTTPException(422, "Gemini uses the review-only native master mapping contract")
    allowed_engines = ({"fast_cpu", "ai_review", "chatgpt_assisted"}
                       if orchestrated else {"fast_cpu", "ai_review"})
    if engine not in allowed_engines:
        raise HTTPException(422, "Invalid extraction engine")
    if status == "needs_review" and engine not in (
        {"fast_cpu", "chatgpt_assisted"} if orchestrated else {"fast_cpu"}
    ):
        raise HTTPException(422, "Review PNG engine not authorized for this lease")
    if status == "needs_ai" and engine != "ai_review":
        raise HTTPException(422, "AI fallback must be routed to manual review")
    lease = str(data.get("lease_token") or "")
    if not hmac.compare_digest(lease, _lease_token(agent, job)):
        raise HTTPException(403, "Stale or invalid agent lease")
    if not session_fence_matches(
        job.payload_json, tenant_id=agent.tenant_id, agent_id=agent.id,
        job_id=job.id, attempt_count=job.attempt_count,
        presented_session=x_cam_executor_session,
    ):
        raise HTTPException(409, "Executor session does not own this lease")
    source_sha256 = str(data.get("source_sha256") or "")
    if gemini_job and not re.fullmatch(r"[0-9a-f]{64}", source_sha256):
        raise HTTPException(422, "Gemini source SHA256 required")
    if source_sha256 and not re.fullmatch(r"[0-9a-f]{64}", source_sha256):
        raise HTTPException(422, "Invalid source hash")
    reason, qa = (_validated_orchestrator_evidence(data, status, engine)
                  if orchestrated and status == "needs_review"
                  else _validated_review_evidence(data, status))
    if orchestrated and status == "needs_review" and not re.fullmatch(
        r"[0-9a-f]{64}", source_sha256
    ):
        raise HTTPException(422, "Orchestrated source SHA256 required")
    previous = (job.payload_json or {}).get("result")
    if gemini_job and job.claimed_by != "etsy-image:" + agent.id:
        raise HTTPException(409, "Gemini job is no longer owned by this device")
    if job.status == "completed" and isinstance(previous, dict):
        if (previous.get("status") == status and
            previous.get("output_sha256") == data.get("output_sha256") and
            (not gemini_job or (
                previous.get("source_sha256") == source_sha256 and
                previous.get("execution_provider") == GEMINI_WEB_PROVIDER and
                previous.get("reason") == reason))):
            return {"ok": True, "receipt_id": previous["receipt_id"],
                    "output_sha256": previous.get("output_sha256")}
        raise HTTPException(409, "A different result was already accepted")
    if (job.claimed_by != "etsy-image:" + agent.id or
        job.status != "processing" or job.cancellation_requested or
        not extraction_job_allowed(db, agent.tenant_id, job)):
        raise HTTPException(409, "Job is not owned or has been cancelled")
    lease_deadline = job.lease_expires_at
    if lease_deadline is not None and lease_deadline.tzinfo is None:
        lease_deadline = lease_deadline.replace(tzinfo=timezone.utc)
    if lease_deadline is None or lease_deadline < utcnow():
        raise HTTPException(409, "Job lease expired; contact operator")
    output_hash = None
    if status == "needs_review":
        raw_b64 = data.get("png_base64")
        if not isinstance(raw_b64, str) or len(raw_b64) > MAX_RECEIPT_BYTES:
            raise HTTPException(422, "PNG bytes required for review")
        try:
            raw = base64.b64decode(raw_b64, validate=True)
        except (binascii.Error, ValueError):
            raise HTTPException(422, "PNG base64 invalid") from None
        _verify_png(raw)
        output_hash = hashlib.sha256(raw).hexdigest()
        if output_hash != data.get("output_sha256"):
            raise HTTPException(422, "PNG SHA256 mismatch")
        from .private_review_drive import TENANT as drive_tenant
        if agent.tenant_id == drive_tenant:
            from .private_png_locations import save_single
            await save_single(db, agent.tenant_id, job.id, "fast", output_hash, raw)
        else:
            target = _storage_path(agent.tenant_id, job.id)
            # Result endpoint holds the ProcessingJob row lock (PostgreSQL), so
            # retries do not delete an upload currently owned by another request.
            if target.is_file():
                if hashlib.sha256(target.read_bytes()).hexdigest() != output_hash:
                    raise HTTPException(409, "Immutable PNG revision mismatch")
            else:
                pending = target.with_suffix(".pending")
                if pending.is_file():
                    # Recover a crash after fsync but before atomic rename. A
                    # truncated temporary file can be replaced by the exact same
                    # authenticated result; no different PNG is accepted.
                    if hashlib.sha256(pending.read_bytes()).hexdigest() == output_hash:
                        pending.replace(target)
                    else:
                        pending.unlink()
                if not target.is_file():
                    persist_pending(db, target, pending, raw)
    elif data.get("png_base64") or data.get("output_sha256"):
        raise HTTPException(422, "Non-PNG status must not include an output")
    receipt_id = hashlib.sha256(
        f"{agent.tenant_id}:{job.id}:{status}:{output_hash or ''}".encode()
    ).hexdigest()[:40]
    result = {
        "status": status, "engine": engine, "source_sha256": source_sha256,
        **({"execution_provider": GEMINI_WEB_PROVIDER} if gemini_job else {}),
        "output_sha256": output_hash, "receipt_id": receipt_id,
        "print_ready": False, "manual_qa_required": True,
        "rights_status": "unverified", "finished_at": utcnow().isoformat(),
    }
    if reason is not None:
        result["reason"] = reason
    if qa is not None:
        result["qa"] = qa
    job.payload_json = {**(job.payload_json or {}), "result": result}
    job.status = "completed"
    job.completed_at = utcnow()
    job.lease_expires_at = None
    agent.last_seen_at = utcnow()
    db.commit()
    return {"ok": True, "receipt_id": receipt_id, "output_sha256": output_hash}



CANDIDATE_METHOD = "colour_layer_preview_not_ai"


def _validated_candidate_metrics(payload: dict) -> dict:
    """Validate review-only provenance, never AI/print/right clearance."""
    qa = payload.get("qa")
    if not isinstance(qa, dict):
        raise HTTPException(422, "Candidate QA metadata required")
    for key in ("manual_visual_review_required", "not_an_ai_model"):
        if qa.get(key) is not True:
            raise HTTPException(422, "Candidate must require manual review")
    for key in ("print_ready", "rights_verified", "ocr_verified"):
        if qa.get(key) is not False:
            raise HTTPException(422, "Candidate cannot claim print or rights approval")
    metrics = {}
    for key in ("source_width", "source_height",
                "native_artwork_width", "native_artwork_height"):
        value = qa.get(key)
        if type(value) is not int or not 1 <= value <= 32000:
            raise HTTPException(422, "Invalid candidate dimensions")
        metrics[key] = value
    if (metrics["native_artwork_width"] > metrics["source_width"] or
        metrics["native_artwork_height"] > metrics["source_height"]):
        raise HTTPException(422, "Recovered artwork exceeds original source")
    factor = qa.get("upscale_factor")
    if (type(factor) not in (float, int) or not math.isfinite(factor)
        or not 0.1 <= factor <= 100):
        raise HTTPException(422, "Invalid candidate upscaling metric")
    foreground = qa.get("foreground_pixels")
    if type(foreground) is not int or not 1 <= foreground <= 32000 * 32000:
        raise HTTPException(422, "Invalid candidate alpha mask")
    return {**metrics, "upscale_factor": round(float(factor), 2),
            "foreground_pixels": foreground,
            "print_ready": False, "rights_verified": False,
            "ocr_verified": False, "manual_visual_review_required": True,
            "not_an_ai_model": True}


@image_router.post("/{agent_id}/review-candidate")
async def submit_review_candidate(
    agent_id: str, request: Request, authorization: str | None = Header(None),
    db: Session = Depends(get_db),
):
    """Store an isolated, unapproved PNG candidate for a previously completed needs_ai job.

    Never replaces the original immutable Fast Extraction receipt; does not
    claim another job or increment the daily quota. The exact original paired
    device and SHA-256 source are required.
    """
    agent = _authenticate(db, agent_id, authorization)
    data = await _bounded_json(request, MAX_RECEIPT_BYTES)
    job_id = str(data.get("job_id") or "")
    job = db.scalar(select(ProcessingJobModel).where(
        ProcessingJobModel.id == job_id,
    ).with_for_update())
    if (job is None or job.tenant_id != agent.tenant_id or
        job.job_type != EXTRACTION_JOB_TYPE):
        raise HTTPException(404, "Extraction job not found")
    payload = job.payload_json if isinstance(job.payload_json, dict) else {}
    original = payload.get("result") if isinstance(payload.get("result"), dict) else {}
    if _gemini_web_job(payload) or _gemini_web_agent(agent):
        raise HTTPException(422, "Gemini uses only the native master mapping contract")
    if (job.status != "completed" or original.get("status") != "needs_ai" or
        job.claimed_by != "etsy-image:" + agent.id or
        job.cancellation_requested or
        not extraction_job_allowed(db, agent.tenant_id, job)):
        raise HTTPException(409, "Original needs_ai job is not available for review")
    if data.get("method") != CANDIDATE_METHOD:
        raise HTTPException(422, "Unsupported local review candidate method")
    source_sha = str(data.get("source_sha256") or "")
    if (not re.fullmatch(r"[0-9a-f]{64}", source_sha) or
        source_sha != original.get("source_sha256")):
        raise HTTPException(422, "Candidate source SHA256 does not match original")
    qa = _validated_candidate_metrics(data)
    output_sha = str(data.get("output_sha256") or "")
    if not re.fullmatch(r"[0-9a-f]{64}", output_sha):
        raise HTTPException(422, "Invalid candidate SHA256")
    old = payload.get("review_candidate")
    if isinstance(old, dict) and old.get("output_sha256") != output_sha:
        raise HTTPException(409, "Candidate revision is immutable")
    raw_b64 = data.get("png_base64")
    if not isinstance(raw_b64, str) or len(raw_b64) > MAX_RECEIPT_BYTES:
        raise HTTPException(422, "Candidate PNG required")
    try:
        raw = base64.b64decode(raw_b64, validate=True)
    except (binascii.Error, ValueError):
        raise HTTPException(422, "Candidate base64 malformed") from None
    _verify_png(raw)
    if hashlib.sha256(raw).hexdigest() != output_sha:
        raise HTTPException(422, "Candidate PNG SHA256 mismatch")
    from .private_review_drive import TENANT as drive_tenant
    if agent.tenant_id == drive_tenant:
        from .private_png_locations import save_single
        await save_single(db, agent.tenant_id, job.id, "candidate", output_sha, raw)
    else:
        target = _storage_path(agent.tenant_id, job.id).with_suffix(".candidate.png")
        if target.is_file():
            if hashlib.sha256(target.read_bytes()).hexdigest() != output_sha:
                raise HTTPException(409, "Candidate storage revision mismatch")
        else:
            pending = target.with_suffix(".pending")
            if pending.is_file():
                if hashlib.sha256(pending.read_bytes()).hexdigest() != output_sha:
                    raise HTTPException(409, "Candidate staging revision mismatch")
                pending.replace(target)
            else:
                persist_pending(db, target, pending, raw)
    if not isinstance(old, dict):
        job.payload_json = {**payload, "review_candidate": {
            "status": "review_candidate",
            "method": CANDIDATE_METHOD,
            "source_sha256": source_sha,
            "output_sha256": output_sha,
            "bytes": len(raw),
            "qa": qa,
            "manual_qa_required": True,
            "rights_status": "unverified",
            "print_ready": False,
            "created_at": utcnow().isoformat(),
        }}
        agent.last_seen_at = utcnow()
        db.commit()
    return {"ok": True, "job_id": job.id, "candidate_ready": True,
            "output_sha256": output_sha, "status": "review_candidate",
            "original_result_status": "needs_ai",
            "print_ready": False, "rights_status": "unverified"}


@image_router.get("/candidates/{job_id}")
async def read_review_candidate(
    job_id: str, principal: CurrentPrincipal = Depends(READ),
    db: Session = Depends(get_db),
):
    tenant = principal.active_tenant_id
    job = db.get(ProcessingJobModel, job_id)
    if (job is None or job.tenant_id != tenant or
        job.job_type != EXTRACTION_JOB_TYPE or job.cancellation_requested or
        not extraction_job_allowed(db, tenant, job)):
        raise HTTPException(404, "Review candidate not found")
    payload = job.payload_json if isinstance(job.payload_json, dict) else {}
    original = payload.get("result") if isinstance(payload.get("result"), dict) else {}
    review = payload.get("review_candidate")
    if (original.get("status") != "needs_ai" or
        not isinstance(review, dict) or
        review.get("status") != "review_candidate"):
        raise HTTPException(404, "Review candidate not available")
    from .private_png_locations import design
    from .imagegen_drive import read_design_from_drive
    remote = design(db, tenant, job_id, "candidate", review.get("output_sha256"))
    if remote:
        db.rollback()
        raw = await read_design_from_drive(tenant_id=tenant, asset_id=job_id+":candidate:original",
            remote_id=remote["drive_file_id"], sha256=remote["output_sha256"], max_bytes=20*1024*1024)
        return Response(raw, media_type="image/png", headers={"Cache-Control":"private, no-store",
                         "X-Content-Type-Options":"nosniff"})
    file = _storage_path(tenant, job.id).with_suffix(".candidate.png")
    if not file.is_file() or hashlib.sha256(file.read_bytes()).hexdigest() != review.get("output_sha256"):
        raise HTTPException(404, "Review candidate asset missing or changed")
    return FileResponse(str(file), media_type="image/png",
        headers={"Cache-Control": "private, no-store",
                 "X-Content-Type-Options": "nosniff",
                 "Content-Disposition": 'inline; filename="cam-design-candidate-review.png"'})



def _design_media(job: ProcessingJobModel, asset_id: str) -> tuple[Path, str]:
    """Resolve a mapped or historical image only from authenticated job data."""
    from .design_artifacts import project_design_assets
    if asset_id not in {"fast", "candidate"} and not re.fullmatch(r"[0-9a-f]{24}", asset_id):
        raise HTTPException(404, "Design not found")
    match = next((item for item in project_design_assets(job) if item["id"] == asset_id), None)
    if match is None:
        raise HTTPException(404, "Design not found")
    original = _storage_path(job.tenant_id, job.id)
    if asset_id == "fast":
        return original, match["output_sha256"]
    if asset_id == "candidate":
        return original.with_suffix(".candidate.png"), match["output_sha256"]
    return original.with_name(f"{job.id}.design.{asset_id}.png"), match["output_sha256"]


def _checked_design_media(
    job_id: str, asset_id: str, db: Session, tenant: str,
) -> tuple[Path, str]:
    job = db.get(ProcessingJobModel, job_id)
    if (job is None or job.tenant_id != tenant or job.job_type != EXTRACTION_JOB_TYPE
        or job.cancellation_requested or
        not extraction_job_allowed(db, tenant, job)):
        raise HTTPException(404, "Design not found")
    source, digest = _design_media(job, asset_id)
    if not source.is_file() or hashlib.sha256(source.read_bytes()).hexdigest() != digest:
        raise HTTPException(404, "Design asset missing or changed")
    return source, digest



@image_router.post("/{agent_id}/listing-observations")
async def report_listing_observations(
    agent_id: str, request: Request, authorization: str | None = Header(None),
    db: Session = Depends(get_db),
):
    """A paired worker can only annotate its own completed handoffs."""
    agent = await run_in_threadpool(_authenticate, db, agent_id, authorization)
    data = await _bounded_json(request, 32768)
    return await run_in_threadpool(_finish_report_listing_observations, db, agent, data)


def _finish_report_listing_observations(db, agent, data):
    from . import extension_observations as obs
    now = utcnow()
    try:
        report = obs.decode(data, now)
        if report.rows and _gemini_web_agent(agent):
            raise ValueError("Gemini lease state is server-managed")
        receipt = obs.sync(db, agent, report, now)
    except ValueError as exc:
        db.rollback()
        raise HTTPException(422, "Invalid extension inventory") from exc
    db.commit()
    return receipt


@image_router.post("/{agent_id}/source-review")
async def report_extraction_source_review(
    agent_id: str, request: Request, authorization: str | None = Header(None),
    x_cam_executor_session: str | None = Header(None),
    db: Session = Depends(get_db),
):
    """Record a source-bound provider HOLD without replacing the original receipt."""
    agent = _authenticate(db, agent_id, authorization)
    data = await _bounded_json(request, 8192)
    job_id = str(data.get("job_id") or "")
    listing_key = str(data.get("listing_key") or "")
    source_sha = str(data.get("source_sha256") or "")
    browser_job = str(data.get("browser_job_id") or "")
    target_sha = str(data.get("target_source_sha256") or "")
    prompt_sha = str(data.get("prompt_sha256") or "")
    if (not re.fullmatch(r"[0-9a-f-]{36}", job_id, re.I)
        or not re.fullmatch(r"[0-9]{5,20}", listing_key)
        or not (re.fullmatch(r"or-[0-9a-f]{40}", browser_job) or
                (_gemini_web_agent(agent) and re.fullmatch(
                    r"gemini-pilot-[0-9a-f-]{36}(?:-target-[1-6])?", browser_job)))
        or any(not re.fullmatch(r"[0-9a-f]{64}", value)
               for value in (source_sha, target_sha, prompt_sha))
        or data.get("reason") != "watermark_protected_source"
        or any(data.get(key) is not True for key in
               ("original_send_preserved", "no_retry", "requires_authorized_source"))):
        raise HTTPException(422, "Invalid source review receipt")
    job = db.scalar(select(ProcessingJobModel).where(
        ProcessingJobModel.id == job_id,
        ProcessingJobModel.tenant_id == agent.tenant_id,
        ProcessingJobModel.job_type == EXTRACTION_JOB_TYPE,
        ProcessingJobModel.entity_type == "etsy_listing",
        ProcessingJobModel.entity_id == listing_key,
    ).with_for_update())
    if job is None:
        raise HTTPException(404, "Extraction job not found")
    payload = job.payload_json if isinstance(job.payload_json, dict) else {}
    original = payload.get("result") if isinstance(payload.get("result"), dict) else {}
    if (job.status != "completed" or job.cancellation_requested
        or job.claimed_by != "etsy-image:" + agent.id
        or original.get("status") != "needs_ai"
        or original.get("engine") != "ai_review"
        or original.get("source_sha256") != source_sha):
        raise HTTPException(409, "Source review does not match original extraction")
    gemini_job = _gemini_web_job(payload)
    if gemini_job != _gemini_web_agent(agent):
        raise HTTPException(403, "Source review provider identity mismatch")
    if gemini_job and (original.get("execution_provider") != GEMINI_WEB_PROVIDER or
        not session_fence_matches(payload, tenant_id=agent.tenant_id, agent_id=agent.id,
            job_id=job.id, attempt_count=job.attempt_count, presented_session=x_cam_executor_session)):
        raise HTTPException(409, "Gemini source review session mismatch")
    evidence = {
        "schema": "cam-source-review-v1", "status": "hold",
        "reason": "watermark_protected_source",
        "source_sha256": source_sha, "target_source_sha256": target_sha,
        "browser_job_id": browser_job, "prompt_sha256": prompt_sha,
        "original_send_preserved": True, "no_retry": True,
        "requires_authorized_source": True,
        "reported_by": GEMINI_WEB_PROVIDER if gemini_job else "chatgpt_assisted",
    }
    previous = payload.get("source_review")
    if previous is not None:
        if not isinstance(previous, dict) or any(previous.get(k) != v for k, v in evidence.items()):
            raise HTTPException(409, "Source review receipt is immutable")
    else:
        job.payload_json = {**payload, "source_review": {
            **evidence, "reported_at": utcnow().isoformat(),
        }}
        agent.last_seen_at = utcnow()
        db.commit()
    return {"ok": True, "job_id": job.id, "listing_key": listing_key,
            "source_sha256": source_sha, "reason": "watermark_protected_source"}



@image_router.post("/{agent_id}/picked-fleet")
async def picked_fleet_command(agent_id: str, request: Request,
        authorization: str | None = Header(None), db: Session = Depends(get_db)):
    from . import picked_fleet as fleet
    from starlette.concurrency import run_in_threadpool
    device = await run_in_threadpool(_authenticate, db, agent_id, authorization)
    _enabled()
    if not orchestrator_enabled() or _gemini_web_agent(device):
        raise HTTPException(403, "Picked roles require an enabled ChatGPT Image Agent")
    try:
        body = fleet.Command.model_validate(await _bounded_json(request, 250000))
    except ClientDisconnect:
        # The peer left during admission/body read. Nothing was dispatched.
        # Never translate a failure after command execution into a safe retry.
        return Response(status_code=499, headers={"Cache-Control": "no-store"})
    except ValidationError:
        raise HTTPException(422, "Invalid Picked command") from None
    # A concurrent image upload can own the tenant lock across async I/O.
    # Waiting for it on the event loop would also stop that owner from returning.
    # Commit and release locks in the same worker, including on failed grants.
    # Encode large scan results on the worker thread, after commit.
    return await run_in_threadpool(_picked_response, db, device, body)


def _picked_response(db, device, body):
    from fastapi.encoders import jsonable_encoder
    from fastapi.responses import JSONResponse
    result = _picked_transaction(db, device, body)
    return JSONResponse(jsonable_encoder(result), headers={"Cache-Control": "private, no-store"})


def _picked_transaction(db, device, body):
    import logging
    from sqlalchemy import text
    from sqlalchemy.exc import DBAPIError
    from . import picked_fleet as fleet
    try:
        if db.get_bind().dialect.name == "postgresql":
            db.execute(text("SET LOCAL lock_timeout = '3s'"))
        reply = fleet.command(db, device, body)
        db.commit()
        return {"protocol":fleet.PROTOCOL, **reply}
    except Exception as exc:
        db.rollback()
        if isinstance(exc, HTTPException) and exc.status_code == 409:
            # Fixed operation names and machine reason codes only. No payload,
            # listing, device, token or provider error text in the journal.
            code = exc.detail if isinstance(exc.detail, str) and re.fullmatch(
                "[a-z_]{2,48}", exc.detail
            ) else "conflict"
            logging.getLogger("uvicorn.error").info(
                "picked_fleet conflict op=%s reason=%s", body.op, code,
            )
        if isinstance(exc, DBAPIError) and getattr(exc.orig, "sqlstate", None) == "55P03":
            logging.getLogger("uvicorn.error").warning("picked_fleet lock_timeout op=%s", body.op)
            raise HTTPException(503, "picked_fleet_busy", headers={"Retry-After":"3"}) from None
        raise


@image_router.post("/{agent_id}/picked-reference/{number}")
async def picked_fleet_reference(agent_id: str, number: int, request: Request,
        authorization: str | None = Header(None), db: Session = Depends(get_db)):
    from . import picked_fleet as fleet
    device = _authenticate(db, agent_id, authorization)
    _enabled()
    if not orchestrator_enabled() or _gemini_web_agent(device):
        raise HTTPException(403, "Picked reference not available")
    try:
        body = fleet.Command.model_validate(await _bounded_json(request, 1024))
    except ValidationError:
        raise HTTPException(422, "Invalid reference") from None
    return await fleet.binary(db, device, body, number)

@image_router.get("/{agent_id}/recovery")
def recoverable_image_jobs(agent_id: str, after: str = "", authorization: str | None = Header(None),
                           db: Session = Depends(get_db)):
    from .image_recovery import recovery_page
    device = _authenticate(db, agent_id, authorization)
    _enabled()
    return recovery_page(db, device, after, _gemini_web_agent(device))


@image_router.post("/{agent_id}/internal-review")
async def receive_internal_review(agent_id: str, request: Request,
                                  authorization: str | None = Header(None), db: Session = Depends(get_db)):
    from .internal_review import receive_managed
    device = await run_in_threadpool(_authenticate, db, agent_id, authorization)
    _enabled()
    if _gemini_web_agent(device):
        raise HTTPException(403, "Unsupported review device")
    try:
        data = await _bounded_json(request, 29_000_000)
        return await receive_managed(db, device, data)
    except HTTPException as exc:
        if exc.status_code == 422 and exc.detail != "Invalid internal review PNG or SHA":
            import logging
            reasons = {
                "Invalid review identity": "identity",
                "Invalid preview evidence": "preview",
                "Invalid Picked review evidence": "picked_identity",
                "Invalid Picked set identity": "set_identity",
                "Invalid benefit references": "references",
                "Invalid collar review": "collar",
                "Invalid stock role": "stock_role",
                "Invalid JSON": "json",
                "JSON object required": "object",
            }
            reason = reasons.get(exc.detail, "validation") if isinstance(exc.detail, str) else "validation"
            logging.getLogger("uvicorn.error").info("internal_review rejected evidence=%s", reason)
        raise


@image_router.get("/internal-review/{review_id}/thumbnail")
async def internal_review_thumbnail(review_id: UUID, principal: CurrentPrincipal = Depends(READ),
                              db: Session = Depends(get_db)):
    from .internal_review import original
    return await original(db, principal.active_tenant_id, str(review_id), thumbnail=True)


@image_router.get("/internal-review/{review_id}/original")
async def internal_review_original(review_id: UUID, principal: CurrentPrincipal = Depends(READ),
                             db: Session = Depends(get_db)):
    from .internal_review import original
    return await original(db, principal.active_tenant_id, str(review_id))


@image_router.post("/{agent_id}/designs")
async def upload_design_mapping(
    agent_id: str, request: Request, authorization: str | None = Header(None),
    x_cam_executor_session: str | None = Header(None),
    db: Session = Depends(get_db),
):
    """Map up to 12 immutable, position-specific PNGs to one completed Picked job.

    A thumbnail is generated on demand; positions may only be set from genuine
    source evidence, not guessed from the garment's visible front mockup.
    """
    from .design_artifacts import (
        DESIGN_POSITIONS, DESIGN_METHODS, MAX_DESIGNS_PER_JOB, design_asset_id,
    )
    agent = _authenticate(db, agent_id, authorization)
    _enabled()
    data = await _bounded_json(request, MAX_DESIGN_RECEIPT_BYTES)
    job_id = str(data.get("job_id") or "")
    job = db.scalar(select(ProcessingJobModel).where(
        ProcessingJobModel.id == job_id,
    ).with_for_update())
    if job is None or job.tenant_id != agent.tenant_id or job.job_type != EXTRACTION_JOB_TYPE:
        raise HTTPException(404, "Extraction job not found")
    if (job.status != "completed" or job.cancellation_requested or
        job.claimed_by != "etsy-image:" + agent.id or
        not extraction_job_allowed(db, agent.tenant_id, job)):
        raise HTTPException(409, "Job is not available for position mapping")
    payload = job.payload_json if isinstance(job.payload_json, dict) else {}
    result = payload.get("result") if isinstance(payload.get("result"), dict) else {}
    if result.get("status") not in {"needs_review", "needs_ai"}:
        raise HTTPException(409, "Only completed extraction jobs accept design mappings")
    gemini_job = _gemini_web_job(payload)
    if gemini_job != _gemini_web_agent(agent):
        raise HTTPException(403, "Design provider identity mismatch")
    if gemini_job and (result.get("execution_provider") != GEMINI_WEB_PROVIDER or
        not session_fence_matches(payload, tenant_id=agent.tenant_id, agent_id=agent.id,
            job_id=job.id, attempt_count=job.attempt_count, presented_session=x_cam_executor_session)):
        raise HTTPException(409, "Gemini design session mismatch")
    source_review = payload.get("source_review")
    if (isinstance(source_review, dict)
        and source_review.get("reason") == "watermark_protected_source"
        and source_review.get("source_sha256") == result.get("source_sha256")):
        raise HTTPException(409, "Source review hold: an authorized replacement source is required")
    source_sha = str(data.get("source_sha256") or "")
    if not re.fullmatch(r"[0-9a-f]{64}", source_sha) or source_sha != result.get("source_sha256"):
        raise HTTPException(422, "Design source hash mismatch")
    position, method, variant = data.get("position"), data.get("method"), data.get("variant")
    if position not in DESIGN_POSITIONS or method not in DESIGN_METHODS:
        raise HTTPException(422, "Unsupported position or extraction method")
    if type(variant) is not int or not 1 <= variant <= 12:
        raise HTTPException(422, "Variant must be 1..12")
    if (position != "unknown" and data.get("position_verified") is not True):
        raise HTTPException(422, "Design position must be verified against source evidence")
    if any(data.get(key) is not False for key in ("print_ready", "rights_verified", "ocr_verified")):
        raise HTTPException(422, "Design requires print, OCR and rights review")
    from .design_inventory_v3 import validate_design_inventory_v3
    try:
        inventory_v3 = validate_design_inventory_v3(data.get("inventory_v3"), source_sha, position)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from None
    digest = str(data.get("output_sha256") or "")
    if not re.fullmatch(r"[0-9a-f]{64}", digest):
        raise HTTPException(422, "Invalid design SHA256")
    raw_b64 = data.get("png_base64")
    if not isinstance(raw_b64, str) or len(raw_b64) > 4 * ((MAX_DESIGN_PNG_BYTES + 2) // 3):
        raise HTTPException(422, "Design PNG required")
    try:
        raw = base64.b64decode(raw_b64, validate=True)
    except (binascii.Error, ValueError):
        raise HTTPException(422, "Invalid design base64") from None
    artwork_kind = data.get("artwork_kind", "print_png_v1")
    from . import local_upscale
    derivative = None
    if artwork_kind == local_upscale.KIND:
        if method != "imagegen" or position == "unknown":
            raise HTTPException(422, "Verified derivative slot required")
        try:
            derivative = local_upscale.validate(data.get(local_upscale.KIND), digest, raw)
        except ValueError as exc:
            raise HTTPException(422, "Invalid local upscale evidence") from exc
    elif local_upscale.KIND in data:
        raise HTTPException(422, "Derivative metadata requires a derivative")
    if gemini_job and (method != "imagegen" or artwork_kind not in ("native_master_v2", local_upscale.KIND)
                       or inventory_v3 is None or position == "unknown"):
        raise HTTPException(422, "Gemini requires verified source placement")
    if gemini_job and data.get("execution_provider") != GEMINI_WEB_PROVIDER:
        raise HTTPException(422, "Gemini design provider evidence required")
    if not gemini_job and data.get("execution_provider") == GEMINI_WEB_PROVIDER:
        raise HTTPException(422, "Gemini requires native master with source inventory evidence")
    if artwork_kind not in ("print_png_v1", "native_master_v2", local_upscale.KIND):
        raise HTTPException(422, "Unsupported design artwork kind")
    if artwork_kind == "print_png_v1":
        _verify_png(raw, max_bytes=MAX_DESIGN_PNG_BYTES)
    elif (len(raw) > 20 * 1024 * 1024 or len(raw) < 57 or
          raw[:8] != b"\x89PNG\r\n\x1a\n"):
        raise HTTPException(422, "Invalid native master PNG")
    if hashlib.sha256(raw).hexdigest() != digest:
        raise HTTPException(422, "Design PNG hash mismatch")
    assets = payload.get("design_assets") if isinstance(payload.get("design_assets"), list) else []
    for current in assets:
        if current.get("position") == position and current.get("variant") == variant:
            if (not local_upscale.same_evidence(current, derivative)
                    or current.get("output_sha256") != digest or current.get("method") != method or
                    (inventory_v3 is not None and current.get("inventory_v3") != inventory_v3)):
                raise HTTPException(409, "Position/variant already has another immutable PNG or inventory")
            return {"ok": True, "job_id": job.id, "design_id": current["id"],
                    **({"execution_provider": GEMINI_WEB_PROVIDER, "output_sha256": digest}
                       if gemini_job else {}),
                    "status": "needs_review", "already_mapped": True}
    if len(assets) >= MAX_DESIGNS_PER_JOB:
        raise HTTPException(409, "Maximum design versions reached")
    asset_id = design_asset_id(job.id, position, variant, digest)
    # Release the database row lock before external Drive I/O. Then lock
    # again and revalidate Picked status and immutable mapping identity.
    tenant_id, task_id = agent.tenant_id, job.id
    db.commit()
    from .imagegen_drive import store_design_to_drive
    storage = await store_design_to_drive(
        tenant_id=tenant_id, job_id=task_id,
        asset_id=asset_id, digest=digest, png=raw,
        native_master=(artwork_kind in ("native_master_v2", local_upscale.KIND)),
    )
    job = db.scalar(select(ProcessingJobModel).where(
        ProcessingJobModel.id == task_id,
    ).with_for_update())
    if (job is None or job.tenant_id != tenant_id or
        job.status != "completed" or job.cancellation_requested or
        job.claimed_by != "etsy-image:" + agent.id or
        not extraction_job_allowed(db, tenant_id, job)):
        raise HTTPException(409, "Picked job changed during Drive upload")
    payload = job.payload_json if isinstance(job.payload_json, dict) else {}
    result = payload.get("result") if isinstance(payload.get("result"), dict) else {}
    if (result.get("status") not in {"needs_ai", "needs_review"} or
        result.get("source_sha256") != source_sha or
        _gemini_web_job(payload) != gemini_job or
        (gemini_job and (result.get("execution_provider") != GEMINI_WEB_PROVIDER or
            not session_fence_matches(payload, tenant_id=agent.tenant_id, agent_id=agent.id,
                job_id=job.id, attempt_count=job.attempt_count, presented_session=x_cam_executor_session)))):
        raise HTTPException(409, "Original extraction changed during Drive upload")
    assets = payload.get("design_assets") if isinstance(payload.get("design_assets"), list) else []
    for current in assets:
        if current.get("position") == position and current.get("variant") == variant:
            if (not local_upscale.same_evidence(current, derivative)
                    or current.get("output_sha256") != digest or current.get("method") != method or
                    (inventory_v3 is not None and current.get("inventory_v3") != inventory_v3)):
                raise HTTPException(409, "Drive mapping identity changed")
            db.commit()
            return {"ok": True, "job_id": task_id, "design_id": current["id"],
                    **({"execution_provider": GEMINI_WEB_PROVIDER, "output_sha256": digest}
                       if gemini_job else {}),
                    "status": "needs_review", "already_mapped": True}
    if len(assets) >= MAX_DESIGNS_PER_JOB:
        raise HTTPException(409, "Drive mapping limit reached")
    if derivative is not None:
        # The shared transparent PNG transport preserves bytes. The artifact
        # itself must stay a review derivative in every projection.
        storage = {k: v for k, v in storage.items() if k not in ("native_width", "native_height")}
        storage.update({"artwork_kind": local_upscale.KIND, local_upscale.KIND: derivative})
    entry = {**storage,
        "id": asset_id, "position": position, "variant": variant,
        "method": method, "output_sha256": digest,
        **({"execution_provider": GEMINI_WEB_PROVIDER} if gemini_job else {}),
        "source_sha256": source_sha, "position_verified": position != "unknown",
        **({"inventory_v3": inventory_v3} if inventory_v3 is not None else {}),
        "status": "needs_review", "created_at": utcnow().isoformat(),
        "print_ready": False, "rights_status": "unverified",
    }
    job.payload_json = {**payload, "design_assets": [*assets, entry]}
    agent.last_seen_at = utcnow()
    db.commit()
    return {"ok": True, "job_id": job.id, "design_id": asset_id,
            **({"execution_provider": GEMINI_WEB_PROVIDER, "output_sha256": digest}
               if gemini_job else {}),
            "status": "needs_review", "already_mapped": False,
            "print_ready": False, "rights_status": "unverified"}


def _private_drive_design(job_id: str, asset_id: str, tenant: str, db: Session):
    """Require the same Picked job/tenant ACL as legacy local thumbnails."""
    job = db.get(ProcessingJobModel, job_id)
    if (job is None or job.tenant_id != tenant or
        job.job_type != EXTRACTION_JOB_TYPE or job.cancellation_requested or
        not extraction_job_allowed(db, tenant, job)):
        raise HTTPException(404, "Design not found")
    payload = job.payload_json if isinstance(job.payload_json, dict) else {}
    rows = payload.get("design_assets") if isinstance(payload.get("design_assets"), list) else []
    match = next((item for item in rows if isinstance(item, dict)
                  and item.get("id") == asset_id and
                  item.get("storage_provider") == "google_drive_managed"), None)
    if match:
        return match
    from .private_png_locations import design
    from .design_artifacts import project_design_assets
    row = next((a for a in project_design_assets(job) if a["id"] == asset_id), None)
    return design(db,tenant,job_id,asset_id,row["output_sha256"]) if row else None


@image_router.get("/designs/{job_id}/{asset_id}/original")
async def view_design_original(
    job_id: str, asset_id: str, principal: CurrentPrincipal = Depends(READ),
    db: Session = Depends(get_db),
    fit: Literal["ink"] | None = None,
):
    remote = _private_drive_design(job_id, asset_id, principal.active_tenant_id, db)
    if remote:
        from .imagegen_drive import read_design_from_drive
        # ACL is verified above. Do not hold a database connection while
        # Google Drive I/O is pending (up to 80 MiB for a Native Master).
        db.rollback()
        png = await read_design_from_drive(
            tenant_id=principal.active_tenant_id, asset_id=job_id+":"+asset_id+":original",
            remote_id=str(remote.get("drive_file_id") or ""),
            sha256=str(remote.get("output_sha256") or ""), max_bytes=80*1024*1024,
        )
        if fit == "ink" and remote.get("artwork_kind") == "native_master_v2":
            from app.common.utils.ink_bounds import native_fit
            _, png = await asyncio.to_thread(native_fit, png, preview=True)
        return Response(png, media_type="image/png",
            headers={"Cache-Control":"private, no-store",
                     "X-Content-Type-Options":"nosniff",
                     "Content-Disposition": 'inline; filename="design-review.png"'})
    source, _ = _checked_design_media(job_id, asset_id, db, principal.active_tenant_id)
    return FileResponse(str(source), media_type="image/png",
        headers={"Cache-Control": "private, no-store",
                 "X-Content-Type-Options": "nosniff",
                 "Content-Disposition": 'inline; filename="design-review.png"'})


def _render_local_design_thumbnail(source: Path, thumb: Path) -> None:
    """Bound legacy thumbnail decoding off the API event loop.

    Atomic per-request tempfiles prevent concurrent readers from sharing the
    same .pending file. Local PNGs are historical files, never Drive masters.
    """
    from PIL import Image
    with _LOCAL_THUMB_RENDER_SLOTS:
        if thumb.is_file():
            return
        pending: Path | None = None
        try:
            with Image.open(source) as img:
                img.load()
                img = img.convert("RGBA")
                img.thumbnail((192, 192), Image.Resampling.LANCZOS)
                with tempfile.NamedTemporaryFile(
                    mode="wb", prefix=".cam-thumb-", suffix=".pending",
                    dir=thumb.parent, delete=False,
                ) as output:
                    pending = Path(output.name)
                    img.save(output, "PNG", optimize=True)
                    output.flush()
                    os.fsync(output.fileno())
            os.replace(pending, thumb)
        finally:
            if pending is not None:
                pending.unlink(missing_ok=True)


@image_router.get("/designs/{job_id}/{asset_id}/thumbnail")
async def view_design_thumbnail(
    job_id: str, asset_id: str, principal: CurrentPrincipal = Depends(READ),
    db: Session = Depends(get_db), if_none_match: str | None = Header(default=None),
):
    remote = _private_drive_design(job_id, asset_id, principal.active_tenant_id, db)
    if remote:
        from .imagegen_drive import read_design_from_drive
        if "drive_thumbnail_id" not in remote:
            # Legacy Fast/Candidate may have no precomputed thumbnail.
            db.rollback()
            png = await read_design_from_drive(tenant_id=principal.active_tenant_id,
                asset_id=job_id+":"+asset_id+":original",remote_id=remote["drive_file_id"],
                sha256=remote["output_sha256"],max_bytes=20*1024*1024)
            return Response(png, media_type="image/png", headers={"Cache-Control":"private, no-store",
                            "X-Content-Type-Options":"nosniff"})
        digest = str(remote.get("thumbnail_sha256") or "")
        etag = '"' + digest + '"' if re.fullmatch(r"[0-9a-f]{64}", digest) else None
        headers = {
            "Cache-Control": "private, max-age=300, must-revalidate",
            "X-Content-Type-Options": "nosniff",
            "Vary": "Cookie",
        }
        if etag is not None:
            headers["ETag"] = etag
        # Authorization always runs first, even on a conditional 304.
        if etag is not None and isinstance(if_none_match, str) and etag in [
            tag.strip() for tag in if_none_match.split(",")
        ]:
            return Response(status_code=304, headers=headers)
        # Release the SELECT transaction before a potentially slow Drive call.
        db.rollback()
        png = await read_design_from_drive(
            tenant_id=principal.active_tenant_id, asset_id=job_id+":"+asset_id+":thumbnail",
            remote_id=str(remote.get("drive_thumbnail_id") or ""),
            sha256=digest, max_bytes=2*1024*1024,
        )
        return Response(png, media_type="image/png", headers=headers)
    from PIL import UnidentifiedImageError
    source, _ = _checked_design_media(job_id, asset_id, db, principal.active_tenant_id)
    thumb = source.with_name(source.name[:-4] + ".thumb.png")
    if not thumb.is_file():
        try:
            await asyncio.to_thread(_render_local_design_thumbnail, source, thumb)
        except (OSError, ValueError, UnidentifiedImageError):
            raise HTTPException(404, "Design preview unavailable") from None
    return FileResponse(str(thumb), media_type="image/png",
        headers={"Cache-Control": "private, max-age=300, must-revalidate",
                 "Vary": "Cookie",
                 "X-Content-Type-Options": "nosniff"})


@image_router.get("/assets/{job_id}")
async def review_image_asset(
    job_id: str, principal: CurrentPrincipal = Depends(READ),
    db: Session = Depends(get_db),
):
    job = db.get(ProcessingJobModel, job_id)
    if (job is None or job.tenant_id != principal.active_tenant_id or
        job.job_type != EXTRACTION_JOB_TYPE):
        raise HTTPException(404, "Image not found")
    if ((job.payload_json or {}).get("source_scope") == "eligible" and
        (job.cancellation_requested or not extraction_job_allowed(db, principal.active_tenant_id, job))):
        raise HTTPException(404, "Image not found")
    result = (job.payload_json or {}).get("result") or {}
    if not isinstance(result, dict) or result.get("status") != "needs_review":
        raise HTTPException(404, "Review image not available")
    from .private_png_locations import design
    from .imagegen_drive import read_design_from_drive
    remote = design(db, principal.active_tenant_id, job_id, "fast", result.get("output_sha256"))
    if remote:
        db.rollback()
        raw = await read_design_from_drive(tenant_id=principal.active_tenant_id, asset_id=job_id+":fast:original",
            remote_id=remote["drive_file_id"], sha256=remote["output_sha256"], max_bytes=20*1024*1024)
        return Response(raw, media_type="image/png", headers={"Cache-Control":"private, no-store",
                         "X-Content-Type-Options":"nosniff"})
    file = _storage_path(principal.active_tenant_id, job_id)
    if not file.is_file():
        raise HTTPException(404, "Review image missing from storage")
    return FileResponse(str(file), media_type="image/png",
        headers={"Cache-Control": "private, no-store",
                 "X-Content-Type-Options": "nosniff",
                 "Content-Disposition": 'inline; filename="cam-design-review.png"'})

@image_router.post("/{agent_id}/multi-print/{action}")
async def multi_print_worker(agent_id: str, action: Literal["claim","source","start","heartbeat","stage","finish","fail"],
                             request: Request, authorization: str | None = Header(None),
                             db: Session = Depends(get_db)):
    from . import multi_print as mp
    device = _authenticate(db, agent_id, authorization)
    _enabled()
    if not orchestrator_enabled() or _gemini_web_agent(device) or not mp.pf.codex_slot(device):
        raise HTTPException(403, "not_listing_worker")
    if request.headers.get("x-cam-draft-protocol") != mp.PROTOCOL:
        raise HTTPException(409, "draft_worker_update_required")
    if action == "claim":
        return {"task": mp.claim(db, device)}
    key = request.headers.get("x-cam-plan","")
    ticket = request.headers.get("x-cam-ticket","")
    if action in ("start", "heartbeat", "stage"):
        return mp.progress(db, device, key, ticket, action, request.headers.get("x-cam-draft-qa", ""),
                           request.headers.get("x-cam-draft-sha", ""))
    if action == "source":
        index = request.query_params.get("index", "")
        if index not in {"0", "1", "2", "3", "4", "5", "6"}:
            raise HTTPException(422, "invalid_index")
        return await mp.source(db,device,key,ticket,int(index))
    data = bytearray()
    if action == "finish":
        async for chunk in request.stream():
            if len(data)+len(chunk)>20*1024*1024:
                raise HTTPException(413,"oversize")
            data.extend(chunk)
        if not data:
            raise HTTPException(422,"empty")
    return mp.finish(db,device,key,ticket,bytes(data), reason=request.headers.get("x-cam-failure"))
