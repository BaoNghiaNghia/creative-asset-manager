from contextlib import asynccontextmanager
import asyncio
import logging
import os
from uuid import uuid4
from pathlib import Path
import re
from time import perf_counter

from app.core.environment import load_development_environment

load_development_environment()

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.middleware.cors import CORSMiddleware
from starlette.middleware.trustedhost import TrustedHostMiddleware
from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware

from app.core.config import Settings, get_settings
from app.core.scout_log_ingress import ScoutTelemetryLimiter, scout_log_agent_from_path
from app.core.database import SessionLocal, dispose_database, init_database
from app.core.health import readiness_report
from app.modules.ai_governance.router import router as ai_governance_router
from app.modules.agent_harness.router import router as agent_harness_router
from app.modules.branding_dna.router import router as branding_dna_router
from app.modules.branding_dna.access_declaration_router import router as branding_dna_access_declaration_router
from app.modules.branding_dna.worker_router import router as branding_dna_worker_router
from app.modules.branding_dna.scout_session_router import router as branding_dna_scout_session_router
from app.modules.branding_dna.knowledge_router import router as branding_dna_knowledge_router
from app.modules.branding_dna.dna_readiness_router import router as branding_dna_readiness_router
from app.modules.branding_dna.dna_draft_router import router as branding_dna_draft_router
from app.modules.branding_dna.dna_version_router import router as branding_dna_version_router
from app.modules.branding_dna.evidence_router import router as branding_dna_evidence_router
from app.modules.branding_dna.evidence_assessment_router import router as branding_dna_evidence_assessment_router
from app.modules.branding_dna.task_router import router as branding_dna_task_router
from app.modules.branding_dna.worker_event_router import router as branding_dna_worker_event_router
from app.modules.branding_dna.source_preview_router import router as branding_dna_source_preview_router
from app.modules.branding_dna.browser_plan_router import router as branding_dna_browser_plan_router
from app.modules.branding_dna.browser_observation_router import router as branding_dna_browser_observation_router
from app.modules.branding_dna.browser_observation_review_router import router as branding_dna_browser_observation_review_router
from app.modules.branding_dna.handoff_router import router as branding_dna_handoff_router
from app.modules.ai_operations.router import router as ai_operations_router
from app.modules.ai_operations.control_router import router as ai_operations_control_router
from app.modules.ai_metadata.router import capabilities_router, router as ai_metadata_router
from app.modules.ai_metadata.bulk_router import router as ai_metadata_bulk_router
from app.modules.application_logs.admin_router import router as application_log_admin_router
from app.modules.application_logs.router import router as application_log_router
from app.modules.asset_details.router import router as asset_details_router
from app.modules.assets.source_router import router as source_router
from app.modules.auth.microsoft_router import router as microsoft_auth_router
from app.modules.auth.desktop_router import router as desktop_oauth_router
from app.modules.auth.router import router as auth_router
from app.modules.authorization.admin_router import router as access_management_router
from app.modules.authorization.router import router as authorization_router
from app.modules.public_review.router import router as public_review_router
from app.modules.realistic_review_ugc.router import router as realistic_review_ugc_router
from app.modules.realistic_review_ugc.research_router import router as research_intelligence_router
from app.modules.public_review.board_router import router as public_review_board_router
from app.modules.public_review.public_router import router as public_review_public_router
from app.modules.explorer.router import router as explorer_router
from app.modules.external_ingestion.router import router as external_ingestion_router
from app.modules.mcp.router import router as mcp_router
from app.modules.etsy_spy.router import router as etsy_spy_router
from app.modules.amazon_spy.router import router as amazon_spy_router
from app.modules.muse_bridge.router import router as muse_bridge_router
from app.modules.muse_bridge import model as muse_bridge_model
from app.modules.image_orchestrator.central_read_api import router as image_orchestrator_read_router
from app.modules.image_orchestrator.adaptive_v61 import router as image_orchestrator_batch_router
from app.modules.image_orchestrator.write_api import router as image_orchestrator_write_router
from app.modules.image_orchestrator.v7_stage_api import router as image_orchestrator_v7_stage_router
from app.modules.image_orchestrator.lite_api import router as muse_image_lite_router
from app.modules.image_orchestrator.worker_driven import router as muse_image_worker_driven_router
from app.modules.image_orchestrator.worker_driven import policy_router as muse_image_shared_policy_router
from app.modules.image_orchestrator.operator_admission import router as image_operator_router
from app.modules.muse_bridge import observability as muse_observability
from app.modules.etsy_spy.service import prune_system_logs
from app.modules.etsy_spy.request_metrics import ETSY_PERFORMANCE, route_label
from app.modules.metadata.router import router as metadata_router
from app.modules.inventory.router import router as inventory_router
from app.modules.image_generation.router import router as image_generation_router
from app.modules.video_generation.router import router as video_generation_router
from app.modules.processing_policy.router import router as processing_policy_router
from app.modules.search.governance_router import router as search_governance_router
from app.modules.search.router import router as search_router
from app.modules.visual_search.router import router as visual_search_router
from app.modules.visual_search.admin_router import router as visual_search_admin_router
from app.modules.creative_pipeline.router import router as creative_pipeline_router
from app.modules.visual_search.encoder_client import HttpVisualEncoderClient
from app.modules.video_search.router import router as video_search_router
from app.modules.video_cache.admin_router import router as video_delivery_admin_router
from app.modules.search.shadow_runtime import SHADOW_SEARCH
from app.modules.search.runtime import API_SEARCH_INDEX_POOL, SEARCH_SUGGESTION_CACHE
from app.modules.tag.router import router as tag_router
from app.providers.decision.jev import build_jev_client
from app.providers.google.drive import create_stream_client
from app.providers.microsoft.onedrive import create_stream_client as create_onedrive_stream_client


_operations_logger = logging.getLogger("app.operations_timing")
_backend_release_marker = Path(__file__).resolve().parents[3] / ".cam-release"
_release_commit_pattern = re.compile(r"[0-9a-f]{7,64}")


def _runtime_build_commit(configured_commit: str) -> str:
    """Resolve the immutable deployed release without exposing marker contents."""
    try:
        release_commit = _backend_release_marker.read_text(encoding="utf-8").strip()
    except OSError:
        return configured_commit

    if _release_commit_pattern.fullmatch(release_commit):
        return release_commit

    # Older releases and local checkouts may not have a valid marker. Fail
    # closed to the validated configured value instead of returning arbitrary
    # filesystem content from a public endpoint.
    return configured_commit

_timed_operations_paths = frozenset({
    "/api/v1/admin/ai-operations/summary",
    "/api/v1/admin/ai-operations/daily",
    "/api/v1/admin/ai-operations/providers",
    "/api/v1/admin/ai-operations/failures",
    "/api/v1/admin/ai-operations/jobs",
    "/api/v1/admin/ai-operations/usage",
    "/api/v1/admin/ai-operations/pipeline",
    "/api/v1/admin/ai-operations/media-dashboard",
    "/api/v1/admin/visual-search/coverage/dashboard",
    "/api/v1/creative-pipeline/groups",
    "/api/v1/creative-pipeline/listings",
})


def _prune_etsy_system_logs_once():
    with SessionLocal() as session:
        return prune_system_logs(session)


async def _periodic_muse_queue_recovery():
    from app.modules.muse_bridge.queue_recovery import run_configured_recovery, SWEEP_INTERVAL
    logger = logging.getLogger("uvicorn.error")
    logger.info("Muse queue recovery loop started interval_seconds=%s", SWEEP_INTERVAL)
    while True:
        try:
            report = await asyncio.to_thread(run_configured_recovery)
            if report is not None:
                await asyncio.to_thread(muse_observability.observe_recovery,
                                        os.getenv("CAM_MUSE_TENANT_ID", ""), report)
                logger.info("Muse queue recovery sweep eligible=%s new_video=%s new_review=%s skipped=%s excluded=%s",
                            report.get("eligibleInflightAfter"), report.get("newVideoCommands"),
                            report.get("newReviewCommands"), report.get("skipped"),
                            report.get("refillExcludedByReason", {}))
        except Exception:
            logger.error("Muse queue recovery sweep failed")
            await asyncio.to_thread(muse_observability.observe_recovery,
                                    os.getenv("CAM_MUSE_TENANT_ID", ""), failed=True)
        await asyncio.sleep(SWEEP_INTERVAL)


async def _periodic_muse_watchdog():
    from app.modules.muse_bridge.alerting import run_configured_watchdog, INTERVAL
    logger = logging.getLogger("uvicorn.error")
    logger.info("Muse incident watchdog started interval_seconds=%s", INTERVAL)
    from app.modules.image_orchestrator.autonomous_pool import run_configured as run_image_pool
    while True:
        try:
            await asyncio.to_thread(run_image_pool)
        except Exception:
            logger.error("Muse image pool recovery sweep failed")
        try:
            report = await asyncio.to_thread(run_configured_watchdog)
            if report and not report.get("skipped"):
                logger.info("Muse incident watchdog active=%s opened=%s resolved=%s telegram_configured=%s",
                            report["active"],len(report["opened"]),len(report["resolved"]),report["telegramConfigured"])
        except Exception:
            logger.error("Muse incident watchdog sweep failed")
        await asyncio.sleep(INTERVAL)


async def _periodic_muse_image_readback():
    from app.modules.image_orchestrator.interrupted_upload import run_configured, INTERVAL
    logger = logging.getLogger("uvicorn.error")
    while True:
        try:
            await asyncio.to_thread(run_configured)
        except Exception:
            logger.error("Muse interrupted image readback sweep failed")
        await asyncio.sleep(INTERVAL)


async def _periodic_etsy_system_logs():
    while True:
        try:
            await asyncio.to_thread(_prune_etsy_system_logs_once)
        except Exception:
            logging.getLogger("app.etsy_spy.retention").exception("Etsy Spy retention sweep failed")
        await asyncio.sleep(300)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    settings = _app.state.settings
    google_drive_stream_client = create_stream_client()
    onedrive_stream_client = create_onedrive_stream_client()
    _app.state.google_drive_stream_client = google_drive_stream_client
    _app.state.onedrive_stream_client = onedrive_stream_client
    shadow_started = False
    etsy_logs_task = None
    etsy_tm_task = None
    design_tm_task = None
    muse_recovery_task = None
    muse_watchdog_task = None
    jenca_monitor_task = None
    jenca_batch_task = None
    muse_image_admission_task = None
    muse_image_readback_task = None
    picked_approval_task = None
    try:
        from app.providers.google import drive_io
        drive_io.start_pool()
        init_database(settings)
        SHADOW_SEARCH.start()
        shadow_started = True
        # A second HTTP process serves interactive reads and covers graceful
        # restarts. Only the primary may start periodic job coordinators.
        if getattr(_app.state, "http_only", False):
            yield
            return
        etsy_logs_task = asyncio.create_task(_periodic_etsy_system_logs())
        if (settings.DATABASE_URL or "").startswith("postgresql"):
            from app.modules.etsy_spy import design_tm_screening, title_screening
            etsy_tm_task = asyncio.create_task(title_screening.serve(SessionLocal))
            design_tm_task = asyncio.create_task(design_tm_screening.serve(SessionLocal))
        from app.modules.muse_bridge.queue_recovery import recovery_enabled
        from app.modules.muse_bridge import jenca_control
        if jenca_control.monitor_enabled():
            jenca_monitor_task = asyncio.create_task(jenca_control.monitor())
            from app.operations.jenca_batch import supervise
            jenca_batch_task = asyncio.create_task(supervise())
        if recovery_enabled():
            muse_recovery_task = asyncio.create_task(_periodic_muse_queue_recovery())
        from app.modules.muse_bridge.alerting import enabled as watchdog_enabled
        if watchdog_enabled():
            muse_watchdog_task = asyncio.create_task(_periodic_muse_watchdog())
        from app.modules.image_orchestrator import interrupted_upload
        if interrupted_upload.enabled():
            muse_image_readback_task = asyncio.create_task(_periodic_muse_image_readback())
        from app.modules.image_orchestrator import auto_admission
        if auto_admission.enabled():
            muse_image_admission_task = asyncio.create_task(auto_admission.run())
        from app.modules.etsy_spy import picked_native_approval
        if picked_native_approval.enabled() and (settings.DATABASE_URL or "").startswith("postgresql"):
            picked_approval_task = asyncio.create_task(picked_native_approval.serve())
        yield
    finally:
        if design_tm_task is not None:
            design_tm_task.cancel()
            try:
                await design_tm_task
            except asyncio.CancelledError:
                pass
        if etsy_tm_task is not None:
            etsy_tm_task.cancel()
            try:
                await etsy_tm_task
            except asyncio.CancelledError:
                pass
        if picked_approval_task is not None:
            picked_approval_task.cancel()
            try:
                await picked_approval_task
            except asyncio.CancelledError:
                pass
        if muse_image_readback_task is not None:
            muse_image_readback_task.cancel()
            try:
                await muse_image_readback_task
            except asyncio.CancelledError:
                pass
        if muse_image_admission_task is not None:
            muse_image_admission_task.cancel()
            try:
                await muse_image_admission_task
            except asyncio.CancelledError:
                pass
        if jenca_batch_task is not None:
            jenca_batch_task.cancel()
            try:
                await jenca_batch_task
            except asyncio.CancelledError:
                pass
        if jenca_monitor_task is not None:
            jenca_monitor_task.cancel()
            try:
                await jenca_monitor_task
            except asyncio.CancelledError:
                pass
        if muse_watchdog_task is not None:
            muse_watchdog_task.cancel()
            try:
                await muse_watchdog_task
            except asyncio.CancelledError:
                pass
        if muse_recovery_task is not None:
            muse_recovery_task.cancel()
            try:
                await muse_recovery_task
            except asyncio.CancelledError:
                pass
        if etsy_logs_task is not None:
            etsy_logs_task.cancel()
            try:
                await etsy_logs_task
            except asyncio.CancelledError:
                pass
        try:
            if shadow_started:
                await SHADOW_SEARCH.shutdown(
                    settings.SEARCH_SHADOW_SHUTDOWN_TIMEOUT_MS / 1000
                )
        finally:
            try:
                from app.providers.google import drive_io
                from app.modules.storage.provider_factory import clear_managed_storage_provider_cache
                clear_managed_storage_provider_cache()
                await drive_io.close_pool()
                await google_drive_stream_client.aclose()
                await onedrive_stream_client.aclose()
                await API_SEARCH_INDEX_POOL.aclose_current_loop()
                SEARCH_SUGGESTION_CACHE.clear()
                jev_client = getattr(_app.state, "jev_client", None)
                close_jev = getattr(jev_client, "close", None)
                if callable(close_jev):
                    close_jev()
                visual_encoder_client = getattr(
                    _app.state,
                    "visual_encoder_client",
                    None,
                )
                close_visual_encoder = getattr(
                    visual_encoder_client,
                    "close",
                    None,
                )
                if callable(close_visual_encoder):
                    close_visual_encoder()
            finally:
                _app.state.google_drive_stream_client = None
                _app.state.onedrive_stream_client = None
                if hasattr(_app.state, "visual_encoder_client"):
                    _app.state.visual_encoder_client = None
                if hasattr(_app.state, "jev_client"):
                    _app.state.jev_client = None
                dispose_database()


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or get_settings()
    runtime_build_commit = _runtime_build_commit(settings.BUILD_COMMIT)
    # Lifespan uses this exact resolved Settings instance.
    api = FastAPI(
        title="Creative Asset Manager API",
        version=settings.APP_VERSION,
        lifespan=lifespan,
        docs_url="/docs" if settings.API_DOCS_ENABLED else None,
        redoc_url="/redoc" if settings.API_DOCS_ENABLED else None,
        openapi_url="/openapi.json" if settings.API_DOCS_ENABLED else None,
    )
    api.state.settings = settings
    api.state.jev_client = build_jev_client(settings)
    scout_log_limiter = ScoutTelemetryLimiter(rate=2.0, burst=8)
    @api.middleware("http")
    async def scout_log_admission(request: Request, call_next):
        agent_id = scout_log_agent_from_path(request.method, request.url.path)
        if agent_id and not scout_log_limiter.admit(agent_id):
            return JSONResponse(
                status_code=429,
                content={"detail": {"code": "scout_logs_backpressure", "message": "Retry Scout log upload shortly."}},
                headers={"Retry-After": "2", "Cache-Control": "no-store"},
            )
        return await call_next(request)

    @api.middleware("http")
    async def muse_observation(request: Request, call_next):
        info = muse_observability.route_info(request.url.path)
        if info is None or not muse_observability.enabled():
            return await call_next(request)
        correlation = str(uuid4())
        started = perf_counter()
        status = 500
        try:
            response = await call_next(request)
            status = response.status_code
            response.headers["X-CAM-Correlation-Id"] = correlation
            return response
        finally:
            tenant = getattr(request.state, "muse_tenant_id", None)
            worker = getattr(request.state, "muse_worker_id", None)
            if tenant and worker:
                try:
                    await asyncio.wait_for(asyncio.to_thread(
                        muse_observability.observe_api, tenant, worker, info,
                        request.method, status, (perf_counter()-started)*1000,
                        correlation, getattr(request.state, "muse_error_detail", None),
                        getattr(request.state, "muse_business_result", None),
                    ), timeout=0.5)
                except asyncio.TimeoutError:
                    logging.getLogger("uvicorn.error").warning(
                        "Muse telemetry timeout route=%s status=%s", info["route"], status)

    @api.middleware("http")
    async def operations_timing(request: Request, call_next):
        path = request.url.path
        if request.method != "GET" or path not in _timed_operations_paths:
            return await call_next(request)
        started = perf_counter()
        status = "error"
        try:
            response = await call_next(request)
            status = response.status_code
            return response
        finally:
            # Fixed path label only: no query strings, bearer tokens, tenant
            # IDs, source IDs, request bodies, or response data enter logs.
            _operations_logger.info(
                "operations_endpoint_timing endpoint=%s status=%s duration_ms=%.1f",
                path, status, (perf_counter() - started) * 1000,
            )

    @api.middleware("http")
    async def etsy_spy_performance(request: Request, call_next):
        label = route_label(request.method, request.url.path)
        if label is None:
            return await call_next(request)
        started = perf_counter()
        status = 500
        try:
            response = await call_next(request)
            status = response.status_code
            return response
        finally:
            # Only a fixed route class, status and duration enter aggregated
            # logs: never the requested tenant, listing, path or credentials.
            ETSY_PERFORMANCE.record(
                label, status_code=status,
                duration_ms=(perf_counter() - started) * 1000,
            )

    if settings.VISUAL_SEARCH_ENABLED:
        api.state.visual_encoder_client = HttpVisualEncoderClient(settings.VISUAL_ENCODER_URL, settings.VISUAL_ENCODER_TIMEOUT_SECONDS, settings.VISUAL_ENCODER_INTERNAL_KEY)
    if (settings.DATABASE_URL or "").startswith("postgresql"):
        from app.core.request_capacity import RequestCapacity

        api.add_middleware(
            RequestCapacity,
            capacity=settings.DATABASE_POOL_SIZE + settings.DATABASE_MAX_OVERFLOW,
            mcp_concurrency=settings.CAM_MCP_MAX_CONCURRENT,
            mcp_wait_seconds=settings.CAM_MCP_QUEUE_WAIT_SECONDS,
            mcp_max_queue=settings.CAM_MCP_MAX_QUEUE_DEPTH,
        )
    api.add_middleware(
        TrustedHostMiddleware,
        allowed_hosts=list(settings.trusted_hosts),
    )
    if settings.cors_allowed_origins:
        api.add_middleware(
            CORSMiddleware,
            allow_origins=list(settings.cors_allowed_origins),
            allow_credentials=True,
            allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
            allow_headers=[
                "Authorization",
                "Content-Type",
                "Idempotency-Key",
                "Mcp-Session-Id",
                "MCP-Protocol-Version",
            ],
        )

    if settings.PROXY_HEADERS_ENABLED:
        api.add_middleware(
            ProxyHeadersMiddleware,
            trusted_hosts=list(settings.proxy_trusted_ips),
        )

    api.include_router(ai_governance_router)
    api.include_router(agent_harness_router)
    api.include_router(branding_dna_router)
    api.include_router(branding_dna_access_declaration_router)
    api.include_router(branding_dna_worker_router)
    api.include_router(branding_dna_scout_session_router)
    api.include_router(branding_dna_knowledge_router)
    api.include_router(branding_dna_readiness_router)
    api.include_router(branding_dna_draft_router)
    api.include_router(branding_dna_version_router)
    api.include_router(branding_dna_evidence_router)
    api.include_router(branding_dna_evidence_assessment_router)
    api.include_router(branding_dna_task_router)
    api.include_router(branding_dna_worker_event_router)
    api.include_router(branding_dna_source_preview_router)
    api.include_router(branding_dna_browser_plan_router)
    api.include_router(branding_dna_browser_observation_router)
    api.include_router(branding_dna_browser_observation_review_router)
    api.include_router(branding_dna_handoff_router)
    api.include_router(ai_operations_router)
    api.include_router(ai_operations_control_router)
    api.include_router(ai_metadata_router)
    api.include_router(ai_metadata_bulk_router)
    api.include_router(capabilities_router)
    api.include_router(application_log_router)
    api.include_router(application_log_admin_router)
    api.include_router(auth_router, prefix="/api")
    api.include_router(microsoft_auth_router, prefix="/api")
    api.include_router(desktop_oauth_router, prefix="/api")
    api.include_router(authorization_router)
    api.include_router(public_review_router)
    api.include_router(realistic_review_ugc_router)
    api.include_router(research_intelligence_router)
    api.include_router(public_review_board_router)
    api.include_router(public_review_public_router)
    api.include_router(access_management_router)
    api.include_router(explorer_router, prefix="/api")
    api.include_router(source_router)
    api.include_router(tag_router, prefix="/api")
    api.include_router(external_ingestion_router)
    api.include_router(mcp_router)
    api.include_router(etsy_spy_router)
    api.include_router(amazon_spy_router)
    api.include_router(muse_bridge_router)
    api.include_router(image_orchestrator_read_router)
    # V6.1 candidate: literal batch routes precede dynamic role upload paths.
    # get_adapters is fail-closed; schema and live execution remain disabled.
    api.include_router(image_orchestrator_batch_router)
    api.include_router(image_orchestrator_write_router)
    api.include_router(image_orchestrator_v7_stage_router)
    api.include_router(muse_image_lite_router)
    api.include_router(muse_image_worker_driven_router)
    from app.modules.image_orchestrator.slot_rerun_worker import router as slot_rerun_worker_router
    api.include_router(slot_rerun_worker_router, prefix="/api/v1/muse-bridge/image-jobs")
    api.include_router(muse_image_shared_policy_router)
    api.include_router(image_operator_router)
    api.include_router(metadata_router, prefix="/api")
    api.include_router(processing_policy_router)
    api.include_router(asset_details_router)
    api.include_router(image_generation_router)
    api.include_router(video_generation_router)
    api.include_router(search_router)
    api.include_router(visual_search_router)
    api.include_router(visual_search_admin_router)
    api.include_router(creative_pipeline_router)
    api.include_router(video_search_router)
    api.include_router(video_delivery_admin_router)
    api.include_router(search_governance_router)
    # Inventory runtime execution remains default-off, but its authenticated
    # tenant configuration and status routes must stay reachable so an
    # administrator can configure credentials before automation is enabled.
    api.include_router(inventory_router)

    @api.get("/live")
    async def live():
        return {"status": "ok"}

    @api.get("/health")
    async def health():
        return {"status": "ok"}

    @api.get("/ready")
    def ready():
        result = readiness_report(settings)
        return JSONResponse(
            status_code=result.status_code,
            content=result.payload,
        )

    @api.get("/version")
    async def version():
        return {
            "version": settings.APP_VERSION,
            "commit": runtime_build_commit,
        }

    return api


app = create_app()