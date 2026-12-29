from __future__ import annotations

import json
import logging
import os
import signal
import socket
from collections.abc import Callable, Mapping
from typing import Any

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.redaction import redact_url_queries, sanitize_log_value
from app.core.database import SessionLocal, engine
from app.providers.decision.jev import build_jev_client
from app.infrastructure.search.elasticsearch_v2 import ElasticsearchV3Config, ElasticsearchV3Index
from app.domain.processing.handlers import WorkerDependencies
from app.modules.processing.health import WorkerHealthServer, WorkerHealthState
from app.modules.ai_metadata.handler import AssetAnalyzeJobHandler
from app.modules.image_generation.handler import ImageGenerateJobHandler
from app.modules.video_generation.handler import VideoGenerateJobHandler
from app.modules.video_search.handler import VideoAnalyzeJobHandler
from app.modules.video_search.index_handler import VideoSearchIndexJobHandler
from app.modules.video_cache.handler import VideoCacheFillJobHandler
from app.modules.video_cache.playback import VideoPlaybackPrepareJobHandler
from app.modules.video_cache.cleanup import VideoCacheCleanupRunner
from app.modules.ai_batch.handlers import (
    AiBatchImportJobHandler, AiBatchPollJobHandler,
    AiBatchPrepareJobHandler, AiBatchRetryItemsJobHandler,
    AiBatchSubmitJobHandler,
)
from app.modules.pipeline.content_resolver import (
    SourceAssetPipelineContentResolver,
)
from app.modules.pipeline.stages import (
    ProviderDownloadStage,
    ProviderStorageStage,
)
from app.modules.search.index_sync_handler import SearchIndexSyncJobHandler
from app.modules.visual_search.index_handler import VisualIndexSyncJobHandler
from app.modules.visual_search.backfill_scheduler import VisualSearchBackfillScheduler
from app.modules.creative_pipeline.input_handler import CreativePipelineNodeHandler
from app.modules.creative_pipeline.canary import CreativePipelineCanaryScanHandler, CreativePipelineCanaryScheduler
from app.modules.visual_search.model_spec import VISUAL_SEARCH_ACTIVE_DESCRIPTOR
from app.modules.visual_search.encoder_client import HttpVisualEncoderClient
from app.modules.visual_search.elasticsearch import VisualSearchElasticsearchIndex
from app.modules.assets.content_resolver import SourceAssetContentResolver
from app.modules.pipeline.handlers import (
    AssetIndexJobHandler,
    AssetStoreJobHandler,
    MetadataSidecarExportJobHandler,
    SearchProjectionBuildJobHandler,
    SourceAssetDownloadJobHandler,
)
from app.modules.processing.registry import build_handler_registry
from app.modules.retention.handler import RetentionCleanupJobHandler
from app.modules.realistic_review_ugc.handler import (
    RrugcCandidateAnalyzeJobHandler,
    RrugcCandidateImportJobHandler,
)
from app.modules.realistic_review_ugc.source_plan_scheduler import RrugcSourcePlanSyncScheduler
from app.modules.agent_harness.feedback_scheduler import AgentFeedbackOutboxScheduler
from app.modules.realistic_review_ugc.maintenance import RrugcMaintenanceScheduler
from app.modules.realistic_review_ugc.source_plans import RrugcSourcePlanAnalyzeJobHandler
from app.modules.realistic_review_ugc.generation_handler import RrugcGenerateJobHandler
from app.modules.realistic_review_ugc.stage2 import RrugcStage2GenerateJobHandler
from app.modules.realistic_review_ugc.keyword_images import KeywordImageGenerateHandler
from app.modules.realistic_review_ugc.creative_brief_service import CreativeBriefGenerateHandler
from app.modules.realistic_review_ugc.colorways import ColorwayGenerateHandler
from app.modules.realistic_review_ugc.ecommerce_pipeline import EcommerceGenerateHandler
from app.modules.realistic_review_ugc.products_run_all import ProductsRunAllScheduler
from app.modules.realistic_review_ugc.stage3 import RrugcStage3AnalyzeJobHandler
from app.modules.realistic_review_ugc.cap_stack_analysis import RrugcCapStackAnalyzeHandler
from app.modules.realistic_review_ugc.research_vision import ResearchVisionJobHandler
from app.modules.realistic_review_ugc.supervisor_handler import RrugcSupervisorQaJobHandler
from app.modules.etsy_spy.tiktok_skill import EtsyTikTokListingHandler
from app.modules.realistic_review_ugc.delivery_automation import (
    RrugcDeliveryMaintenanceJobHandler,
    RrugcDeliveryMaintenanceScheduler,
)
from app.modules.retention.scheduler import RetentionCleanupScheduler
from app.modules.storage.managed_cleanup_handler import ManagedStorageCleanupJobHandler
from app.modules.storage.managed_cleanup_scheduler import (
    ManagedStorageCleanupScheduler, ManagedStorageCleanupSchedulerRunner,
)
from app.modules.storage.provider_factory import build_managed_storage_provider
from app.providers.storage.unconfigured import UnconfiguredAssetStorageProvider
from app.modules.processing.runtime import WorkerRuntime, WorkerRuntimeConfig
from app.modules.processing.worker_roles import (
    borrowable_job_types_for_role,
    enabled_job_types_for_role,
    runs_operational_schedulers,
    runs_video_cache_scheduler,
)
from app.modules.source_sync.handler import SourceSyncJobHandler
from app.modules.source_sync.scheduler import SourceSyncScheduler
from app.providers.ai.factory import build_ai_provider_registry
from app.providers.source_factory import create_source_provider


_STANDARD_LOG_FIELDS = set(logging.makeLogRecord({}).__dict__)

_JOB_GLOBAL_FLAGS: dict[str, tuple[str, ...]] = {
    "source_sync": ("PROCESSING_JOBS_ENABLED", "UNIFIED_ASSET_INGESTION_ENABLED", "INCREMENTAL_SOURCE_SYNC_ENABLED"),
    "source_asset_download": ("PROCESSING_JOBS_ENABLED", "UNIFIED_ASSET_INGESTION_ENABLED", "CONTENT_DEDUP_ENABLED"),
    "asset_store": ("PROCESSING_JOBS_ENABLED", "UNIFIED_ASSET_INGESTION_ENABLED", "MANAGED_ASSET_STORAGE_ENABLED"),
    "asset_analyze": ("PROCESSING_JOBS_ENABLED", "UNIFIED_ASSET_INGESTION_ENABLED", "DYNAMIC_AI_METADATA_ENABLED", "AI_SINGLE_ANALYSIS_ENABLED"),
    "video_analyze": ("PROCESSING_JOBS_ENABLED", "VIDEO_SEARCH_ENABLED", "VIDEO_ANALYSIS_ENABLED", "VIDEO_PROXY_ENABLED"),
    "video_search_index": ("PROCESSING_JOBS_ENABLED", "VIDEO_SEARCH_ENABLED", "SEARCH_V3_ENABLED"),
    "video_cache_fill": ("PROCESSING_JOBS_ENABLED", "R2_VIDEO_CACHE_ENABLED"),
    "video_playback_prepare": ("PROCESSING_JOBS_ENABLED", "R2_VIDEO_CACHE_ENABLED", "R2_VIDEO_PLAYBACK_DERIVED_ENABLED"),
    "ai_batch_prepare": ("PROCESSING_JOBS_ENABLED", "UNIFIED_ASSET_INGESTION_ENABLED", "DYNAMIC_AI_METADATA_ENABLED", "AI_BATCH_ANALYSIS_ENABLED"),
    "ai_batch_submit": ("PROCESSING_JOBS_ENABLED", "UNIFIED_ASSET_INGESTION_ENABLED", "DYNAMIC_AI_METADATA_ENABLED", "AI_BATCH_ANALYSIS_ENABLED"),
    "ai_batch_poll": ("PROCESSING_JOBS_ENABLED", "UNIFIED_ASSET_INGESTION_ENABLED", "DYNAMIC_AI_METADATA_ENABLED", "AI_BATCH_ANALYSIS_ENABLED"),
    "ai_batch_import": ("PROCESSING_JOBS_ENABLED", "UNIFIED_ASSET_INGESTION_ENABLED", "DYNAMIC_AI_METADATA_ENABLED", "AI_BATCH_ANALYSIS_ENABLED"),
    "ai_batch_retry_items": ("PROCESSING_JOBS_ENABLED", "UNIFIED_ASSET_INGESTION_ENABLED", "DYNAMIC_AI_METADATA_ENABLED", "AI_BATCH_ANALYSIS_ENABLED"),
    "search_projection_build": ("PROCESSING_JOBS_ENABLED", "UNIFIED_ASSET_INGESTION_ENABLED", "SEARCH_PROJECTION_ENABLED"),
    "asset_index": ("PROCESSING_JOBS_ENABLED", "UNIFIED_ASSET_INGESTION_ENABLED", "ELASTICSEARCH_V2_ENABLED"),
    "search_index_sync": ("PROCESSING_JOBS_ENABLED", "UNIFIED_ASSET_INGESTION_ENABLED", "ELASTICSEARCH_V2_ENABLED"),
    "visual_index_sync": ("PROCESSING_JOBS_ENABLED", "VISUAL_SEARCH_ENABLED", "ELASTICSEARCH_URL"),
    "metadata_sidecar_export": ("PROCESSING_JOBS_ENABLED", "UNIFIED_ASSET_INGESTION_ENABLED", "DRIVE_METADATA_SIDECAR_ENABLED"),
    "retention_cleanup": ("PROCESSING_JOBS_ENABLED", "RETENTION_CLEANUP_ENABLED"),
    "managed_storage_cleanup": ("PROCESSING_JOBS_ENABLED", "MANAGED_STORAGE_AUTO_CLEANUP_ENABLED"),
    "image_generate": ("PROCESSING_JOBS_ENABLED", "IMAGE_GENERATION_ENABLED", "MANAGED_ASSET_STORAGE_ENABLED"),
    "video_generate": ("PROCESSING_JOBS_ENABLED", "VIDEO_GENERATION_ENABLED", "DOLA_RENDER_GATEWAY_ENABLED", "MANAGED_ASSET_STORAGE_ENABLED"),
    "creative_pipeline_node": ("PROCESSING_JOBS_ENABLED",),
    "creative_pipeline_scan": ("PROCESSING_JOBS_ENABLED", "CREATIVE_PIPELINE_CANARY_ENABLED"),
    "rrugc_source_plan_analyze": ("PROCESSING_JOBS_ENABLED", "MANAGED_ASSET_STORAGE_ENABLED"),
    "rrugc_candidate_analyze": ("PROCESSING_JOBS_ENABLED",),
    "rrugc_candidate_import": ("PROCESSING_JOBS_ENABLED", "MANAGED_ASSET_STORAGE_ENABLED"),
    "rrugc_generate": (
        "PROCESSING_JOBS_ENABLED",
        "IMAGE_GENERATION_ENABLED",
        "MANAGED_ASSET_STORAGE_ENABLED",
    ),
    "rrugc_creative_brief_generate": ("PROCESSING_JOBS_ENABLED", "RRUGC_CREATIVE_BRIEF_ENABLED"),
    "rrugc_keyword_image_generate": (
        "PROCESSING_JOBS_ENABLED", "IMAGE_GENERATION_ENABLED",
        "MANAGED_ASSET_STORAGE_ENABLED", "CODEX_IMAGE_GENERATION_ENABLED",
    ),
    "rrugc_ecommerce_generate": (
        "PROCESSING_JOBS_ENABLED", "IMAGE_GENERATION_ENABLED",
        "MANAGED_ASSET_STORAGE_ENABLED", "CODEX_IMAGE_GENERATION_ENABLED",
    ),
    "rrugc_colorway_generate": (
        "PROCESSING_JOBS_ENABLED", "IMAGE_GENERATION_ENABLED",
        "MANAGED_ASSET_STORAGE_ENABLED", "CODEX_IMAGE_GENERATION_ENABLED",
    ),
    "rrugc_stage2_generate": (
        "PROCESSING_JOBS_ENABLED",
        "IMAGE_GENERATION_ENABLED",
        "MANAGED_ASSET_STORAGE_ENABLED",
        "CODEX_IMAGE_GENERATION_ENABLED",
    ),
    "rrugc_cap_stack_analyze": (
        "PROCESSING_JOBS_ENABLED", "DYNAMIC_AI_METADATA_ENABLED", "AI_SINGLE_ANALYSIS_ENABLED",
    ),
    "rrugc_research_vision": (
        "PROCESSING_JOBS_ENABLED", "DYNAMIC_AI_METADATA_ENABLED", "AI_SINGLE_ANALYSIS_ENABLED",
    ),
    "rrugc_stage3_analyze": (
        "PROCESSING_JOBS_ENABLED",
        "DYNAMIC_AI_METADATA_ENABLED",
        "AI_SINGLE_ANALYSIS_ENABLED",
        "MANAGED_ASSET_STORAGE_ENABLED",
    ),
    "etsy_tiktok_listing_generate": ("PROCESSING_JOBS_ENABLED", "ETSY_TIKTOK_LISTING_ENABLED"),
    "rrugc_supervisor_qa": (
        "PROCESSING_JOBS_ENABLED",
        "DYNAMIC_AI_METADATA_ENABLED",
        "AI_SINGLE_ANALYSIS_ENABLED",
        "MANAGED_ASSET_STORAGE_ENABLED",
    ),
    "rrugc_delivery_maintenance": (
        "PROCESSING_JOBS_ENABLED",
        "MANAGED_ASSET_STORAGE_ENABLED",
        "RRUGC_DELIVERY_AUTOMATION_ENABLED",
    ),
}

def globally_enabled_job_types(settings: Settings) -> tuple[str, ...]:
    def enabled(job_type: str, flags: tuple[str, ...]) -> bool:
        if job_type in {"asset_index", "search_index_sync"}:
            return (
                settings.PROCESSING_JOBS_ENABLED
                and settings.UNIFIED_ASSET_INGESTION_ENABLED
                and (settings.ELASTICSEARCH_V2_ENABLED or settings.SEARCH_V3_ENABLED)
            )
        if job_type in {"rrugc_stage2_generate", "rrugc_keyword_image_generate", "rrugc_colorway_generate", "rrugc_ecommerce_generate"}:
            return all(bool(getattr(settings, flag)) for flag in flags)
        if job_type == "rrugc_generate":
            provider = str(
                getattr(settings, "RRUGC_IMAGE_GENERATION_PROVIDER", "gemini")
            ).strip().lower()
            provider_enabled = (
                bool(getattr(settings, "CODEX_IMAGE_GENERATION_ENABLED", False))
                if provider == "codex"
                else bool(getattr(settings, "GEMINI_IMAGE_GENERATION_ENABLED", False))
            )
            return provider_enabled and all(
                bool(getattr(settings, flag)) for flag in flags
            )
        return all(bool(getattr(settings, flag)) for flag in flags)

    def gemini_emergency_applies(job_type: str) -> bool:
        if job_type == "rrugc_generate":
            return str(
                getattr(settings, "RRUGC_IMAGE_GENERATION_PROVIDER", "gemini")
            ).strip().lower() == "gemini"
        return job_type in {
            "video_analyze",
            "rrugc_candidate_analyze",
            "rrugc_stage3_analyze",
            "rrugc_cap_stack_analyze",
            "rrugc_research_vision",
            "rrugc_supervisor_qa",
        }

    return tuple(
        job_type for job_type, flags in _JOB_GLOBAL_FLAGS.items()
        if enabled(job_type, flags)
        and not (
            settings.AI_EMERGENCY_STOP_ENABLED
            and (
                job_type.startswith(("asset_analyze", "video_analyze", "ai_batch_"))
                or job_type in {"rrugc_candidate_analyze", "rrugc_stage3_analyze", "rrugc_cap_stack_analyze", "rrugc_research_vision", "rrugc_generate", "rrugc_supervisor_qa"}
            )
        )
        and not (
            settings.GEMINI_EMERGENCY_STOP_ENABLED
            and gemini_emergency_applies(job_type)
        )
    )



class JsonWorkerLogFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "level": record.levelname,
            "event": redact_url_queries(record.getMessage()),
            "logger": record.name,
        }
        for key, value in record.__dict__.items():
            if key not in _STANDARD_LOG_FIELDS and key not in {"message", "asctime"}:
                payload[key] = sanitize_log_value(value)
        if record.exc_info:
            payload["exception"] = redact_url_queries(
                self.formatException(record.exc_info)
            )
        return json.dumps(payload, default=str, separators=(",", ":"))


def configure_worker_logging(level: str) -> logging.Logger:
    handler = logging.StreamHandler()
    handler.setFormatter(JsonWorkerLogFormatter())
    logger = logging.getLogger("cam.worker")
    logger.handlers.clear()
    logger.addHandler(handler)
    logger.setLevel(level)
    logger.propagate = False
    return logger


def default_worker_id(role: str = "all") -> str:
    return f"creativeasset-{role}-{socket.gethostname()}-{os.getpid()}"


def probe_database(session_factory: Callable[[], Session]) -> None:
    with session_factory() as session:
        session.execute(text("SELECT 1"))


def build_worker_runtime(
    settings: Settings,
    *,
    session_factory: Callable[[], Session] = SessionLocal,
    logger: logging.Logger | None = None,
    dependency_closers: tuple[Callable[[], Any], ...] = (),
    resources: Mapping[str, Any] | None = None,
) -> WorkerRuntime:
    worker_role = settings.WORKER_ROLE
    worker_id = settings.WORKER_ID or default_worker_id(worker_role)
    probe_database(session_factory)
    operational_schedulers_enabled = (
        runs_operational_schedulers(worker_role)
        and settings.WORKER_RUN_OPERATIONAL_SCHEDULERS
    )
    if (
        operational_schedulers_enabled
        and settings.PROCESSING_JOBS_ENABLED
        and settings.RETENTION_CLEANUP_ENABLED
    ):
        RetentionCleanupScheduler(session_factory, settings).schedule_known_tenants()
    storage_provider = build_managed_storage_provider(settings)
    storage_configured = not isinstance(
        storage_provider, UnconfiguredAssetStorageProvider
    )
    enabled_job_types = globally_enabled_job_types(settings)
    if not storage_configured:
        if not settings.AI_ANALYSIS_SOURCE_FALLBACK_ENABLED:
            enabled_job_types = tuple(
                job_type for job_type in enabled_job_types if job_type != "asset_store"
            )
            (logger or logging.getLogger("cam.worker")).warning(
                "managed_storage_unavailable_asset_store_paused"
            )
        else:
            (logger or logging.getLogger("cam.worker")).warning(
                "managed_storage_unavailable_asset_store_source_fallback"
            )
    if (
        storage_configured
        and operational_schedulers_enabled
        and settings.PROCESSING_JOBS_ENABLED
        and settings.MANAGED_STORAGE_AUTO_CLEANUP_ENABLED
    ):
        ManagedStorageCleanupScheduler(session_factory, settings).schedule_known_tenants()
    allowed_job_types = enabled_job_types_for_role(worker_role, enabled_job_types)
    borrowed_job_types = borrowable_job_types_for_role(worker_role, enabled_job_types)
    ai_provider_registry = build_ai_provider_registry(settings, session_factory=session_factory)
    resolver = SourceAssetPipelineContentResolver(session_factory)
    worker_dependency_closers = list(dependency_closers)
    explicit_resources = resources or {}
    default_resources: dict[str, Any] = {
        "pipeline_content_resolver": resolver,
        "pipeline_download_stage": ProviderDownloadStage(
            session_factory, resolver,
            temp_directory=settings.PIPELINE_TEMP_DIRECTORY or None,
            max_temp_files=settings.PIPELINE_TEMP_MAX_FILES,
            download_timeout_seconds=settings.PIPELINE_DOWNLOAD_TIMEOUT_SECONDS,
            google_drive_temp_folder_id=(
                settings.PIPELINE_TEMP_GOOGLE_DRIVE_FOLDER_ID or None
            ),
            google_drive_file_counter=getattr(
                storage_provider, "count_folder_files_up_to", None
            ),
        ),
    }
    jev_client = build_jev_client(settings)
    if jev_client is not None and "jev_client" not in explicit_resources:
        default_resources["jev_client"] = jev_client
        worker_dependency_closers.append(jev_client.close)

    if storage_configured:
        default_resources["pipeline_storage_stage"] = ProviderStorageStage(
            session_factory, resolver, storage_provider,
            staging_folder_id=settings.GOOGLE_MANAGED_STORAGE_ROOT_FOLDER_ID,
            staging_max_bytes=settings.MANAGED_STORAGE_STAGING_MAX_BYTES,
            download_timeout_seconds=settings.PIPELINE_DOWNLOAD_TIMEOUT_SECONDS,
        )
    if settings.ELASTICSEARCH_URL:
        default_resources["search_index_provider"] = ElasticsearchV3Index(
            ElasticsearchV3Config(
                settings.ELASTICSEARCH_URL,
                settings.ELASTICSEARCH_INDEX_PREFIX,
                index_generation="v3" if settings.SEARCH_V3_ENABLED else "v2",
            )
        )
    if settings.VISUAL_SEARCH_ENABLED and settings.ELASTICSEARCH_URL:
        default_resources["visual_index_provider"] = VisualSearchElasticsearchIndex(
            ElasticsearchV3Config(settings.ELASTICSEARCH_URL, settings.ELASTICSEARCH_INDEX_PREFIX, index_generation="v3"),
            VISUAL_SEARCH_ACTIVE_DESCRIPTOR,
        )
        default_resources["visual_content_resolver"] = SourceAssetContentResolver(session_factory)
        if "visual_encoder_client" not in explicit_resources:
            visual_encoder_client = HttpVisualEncoderClient(
                settings.VISUAL_ENCODER_URL,
                settings.VISUAL_ENCODER_TIMEOUT_SECONDS,
                settings.VISUAL_ENCODER_INTERNAL_KEY,
            )
            default_resources["visual_encoder_client"] = visual_encoder_client
            worker_dependency_closers.append(visual_encoder_client.close)

    # Explicit resources are deliberate test/operational overrides.
    default_resources.update(explicit_resources)
    dependencies = WorkerDependencies(
        session_factory=session_factory,
        settings=settings,
        source_provider_factory=create_source_provider,
        storage_provider=storage_provider,
        ai_provider_registry=ai_provider_registry,
        closers=tuple(worker_dependency_closers),
        resources=default_resources,
    )
    return WorkerRuntime(
        config=WorkerRuntimeConfig(
            worker_id=worker_id,
            worker_role=worker_role,
            enabled=settings.PROCESSING_JOBS_ENABLED,
            lease_seconds=settings.WORKER_LEASE_SECONDS,
            heartbeat_seconds=settings.WORKER_HEARTBEAT_SECONDS,
            idle_poll_seconds=settings.WORKER_IDLE_POLL_SECONDS,
            drain_timeout_seconds=settings.WORKER_DRAIN_TIMEOUT_SECONDS,
            enforce_tenant_policy=True,
            allowed_job_types=allowed_job_types,
            borrowed_job_types=borrowed_job_types,
            source_download_fairness_every=(
                settings.WORKER_SOURCE_DOWNLOAD_FAIRNESS_EVERY
            ),
            notify_enabled=settings.WORKER_NOTIFY_ENABLED,
            notify_interactive_max_idle_seconds=settings.WORKER_NOTIFY_INTERACTIVE_MAX_IDLE_SECONDS,
            notify_dedicated_max_idle_seconds=settings.WORKER_NOTIFY_DEDICATED_MAX_IDLE_SECONDS,
        ),
        dependencies=dependencies,
        registry=build_handler_registry(
            (
                ("source_sync", SourceSyncJobHandler(settings)),
                ("source_asset_download", SourceAssetDownloadJobHandler(settings)),
                ("asset_store", AssetStoreJobHandler(settings)),
                ("asset_analyze", AssetAnalyzeJobHandler(settings)),
                ("video_analyze", VideoAnalyzeJobHandler(settings)),
                ("video_search_index", VideoSearchIndexJobHandler(settings)),
                ("video_cache_fill", VideoCacheFillJobHandler(settings)),
                ("video_playback_prepare", VideoPlaybackPrepareJobHandler(settings)),
                ("ai_batch_prepare", AiBatchPrepareJobHandler(settings)),
                ("ai_batch_submit", AiBatchSubmitJobHandler(settings)),
                ("ai_batch_poll", AiBatchPollJobHandler(settings)),
                ("ai_batch_import", AiBatchImportJobHandler(settings)),
                ("ai_batch_retry_items", AiBatchRetryItemsJobHandler(settings)),
                ("search_projection_build", SearchProjectionBuildJobHandler(settings)),
                ("asset_index", AssetIndexJobHandler(settings)),
                ("search_index_sync", SearchIndexSyncJobHandler(settings)),
                ("visual_index_sync", VisualIndexSyncJobHandler(settings)),
                ("metadata_sidecar_export", MetadataSidecarExportJobHandler(settings)),
                ("retention_cleanup", RetentionCleanupJobHandler(settings)),
                ("managed_storage_cleanup", ManagedStorageCleanupJobHandler(settings)),
                ("image_generate", ImageGenerateJobHandler(settings)),
                ("video_generate", VideoGenerateJobHandler(settings)),
                ("creative_pipeline_node", CreativePipelineNodeHandler(settings)),
                ("creative_pipeline_scan", CreativePipelineCanaryScanHandler(settings)),
                ("rrugc_source_plan_analyze", RrugcSourcePlanAnalyzeJobHandler(settings)),
                ("rrugc_candidate_analyze", RrugcCandidateAnalyzeJobHandler(settings)),
                ("rrugc_candidate_import", RrugcCandidateImportJobHandler(settings)),
                ("rrugc_generate", RrugcGenerateJobHandler(settings)),
                ("rrugc_stage2_generate", RrugcStage2GenerateJobHandler(settings)),
                ("rrugc_keyword_image_generate", KeywordImageGenerateHandler(settings)),
                ("rrugc_creative_brief_generate", CreativeBriefGenerateHandler(settings)),
                ("rrugc_colorway_generate", ColorwayGenerateHandler(settings)),
                ("rrugc_ecommerce_generate", EcommerceGenerateHandler(settings)),
                ("rrugc_stage3_analyze", RrugcStage3AnalyzeJobHandler()),
                ("rrugc_cap_stack_analyze", RrugcCapStackAnalyzeHandler()),
                ("rrugc_research_vision", ResearchVisionJobHandler()),
                ("rrugc_supervisor_qa", RrugcSupervisorQaJobHandler(settings)),
                ("etsy_tiktok_listing_generate", EtsyTikTokListingHandler()),
                (
                    "rrugc_delivery_maintenance",
                    RrugcDeliveryMaintenanceJobHandler(settings),
                ),
            )
        ),
        health=WorkerHealthState(worker_id),
        logger=logger,
    )


def run_worker(
    settings: Settings,
    *,
    session_factory: Callable[[], Session] = SessionLocal,
    logger: logging.Logger | None = None,
    health_server_factory: Callable[[WorkerHealthState, str, int], WorkerHealthServer] = WorkerHealthServer,
    install_signal_handlers: bool = True,
    dependency_closers: tuple[Callable[[], Any], ...] = (),
) -> int:
    worker_logger = logger or configure_worker_logging(settings.WORKER_LOG_LEVEL)
    runtime: WorkerRuntime | None = None
    health_server: WorkerHealthServer | None = None
    source_sync_scheduler: SourceSyncScheduler | None = None
    creative_pipeline_canary_scheduler: CreativePipelineCanaryScheduler | None = None
    managed_cleanup_scheduler: ManagedStorageCleanupSchedulerRunner | None = None
    rrugc_delivery_scheduler: RrugcDeliveryMaintenanceScheduler | None = None
    rrugc_maintenance_scheduler: RrugcMaintenanceScheduler | None = None
    products_run_all_scheduler: ProductsRunAllScheduler | None = None
    rrugc_source_scheduler: RrugcSourcePlanSyncScheduler | None = None
    agent_feedback_scheduler: AgentFeedbackOutboxScheduler | None = None
    video_cache_cleanup: VideoCacheCleanupRunner | None = None
    visual_backfill_scheduler: VisualSearchBackfillScheduler | None = None
    try:
        runtime = build_worker_runtime(
            settings,
            session_factory=session_factory,
            logger=worker_logger,
            dependency_closers=dependency_closers,
        )
        health_server = health_server_factory(
            runtime.health,
            settings.WORKER_HEALTH_HOST,
            settings.WORKER_HEALTH_PORT,
        )
        health_server.start()
        if runtime.config.worker_role.strip().casefold() == "video-heavy":
            from app.modules.etsy_spy.tiktok_music_mcp import start_background_pool_warmup

            start_background_pool_warmup(settings, logger=worker_logger)
        if runtime.config.worker_role.strip().casefold() == "visual":
            visual_backfill_scheduler = VisualSearchBackfillScheduler(
                session_factory,
                settings,
                getattr(runtime.dependencies, "resources", {}).get(
                    "visual_index_provider"
                ),
                async_executor=getattr(runtime.dependencies, "resources", {}).get(
                    "async_executor"
                ),
                logger=worker_logger,
            )
            visual_backfill_scheduler.start()
        if (
            runs_operational_schedulers(runtime.config.worker_role)
            and settings.WORKER_RUN_OPERATIONAL_SCHEDULERS
        ):
            source_sync_scheduler = SourceSyncScheduler(
                session_factory, settings, logger=worker_logger,
            )
            source_sync_scheduler.start()
            rrugc_source_scheduler = RrugcSourcePlanSyncScheduler(
                session_factory,
                settings,
                logger=worker_logger,
            )
            rrugc_source_scheduler.start()
            # Opt-in metadata-only feedback drain shares operational scheduler
            # lifecycle; never creates processing jobs or AI model requests.
            if getattr(settings, "AGENT_HARNESS_FEEDBACK_AUTO_PROCESS_ENABLED", False):
                agent_feedback_scheduler = AgentFeedbackOutboxScheduler(
                    session_factory, settings, logger=worker_logger,
                )
                agent_feedback_scheduler.start()
            # Durable seven-slot generation must outlive browser sessions.
            # Start only on the operational-scheduler worker to avoid busy polling.
            products_run_all_scheduler = ProductsRunAllScheduler(session_factory, settings)
            products_run_all_scheduler.start()
            if settings.RRUGC_MAINTENANCE_ENABLED:
                rrugc_maintenance_scheduler = RrugcMaintenanceScheduler(
                    session_factory,
                    settings,
                    logger=worker_logger,
                )
                rrugc_maintenance_scheduler.start()
            creative_pipeline_canary_scheduler = CreativePipelineCanaryScheduler(session_factory, settings, logger=worker_logger)
            creative_pipeline_canary_scheduler.start()
            if settings.MANAGED_STORAGE_AUTO_CLEANUP_ENABLED:
                managed_cleanup_scheduler = ManagedStorageCleanupSchedulerRunner(
                    session_factory, settings, logger=worker_logger,
                )
                managed_cleanup_scheduler.start()
            if settings.RRUGC_DELIVERY_AUTOMATION_ENABLED:
                rrugc_delivery_scheduler = RrugcDeliveryMaintenanceScheduler(
                    session_factory,
                    settings,
                    logger=worker_logger,
                )
                rrugc_delivery_scheduler.start()
        if (
            runs_video_cache_scheduler(runtime.config.worker_role)
            and settings.R2_VIDEO_CACHE_ENABLED
        ):
            video_cache_cleanup = VideoCacheCleanupRunner(
                session_factory, settings, logger=worker_logger
            )
            video_cache_cleanup.start()

        if install_signal_handlers:
            def stop(_signum: int, _frame: object) -> None:
                runtime.request_shutdown()

            signal.signal(signal.SIGTERM, stop)
            signal.signal(signal.SIGINT, stop)

        runtime_resources = getattr(
            getattr(runtime, "dependencies", None),
            "resources",
            {},
        )
        worker_logger.info(
            "worker_configuration",
            extra={
                "worker_role": runtime.config.worker_role,
                "worker_id": runtime.config.worker_id,
                "allowed_job_types": runtime.config.allowed_job_types,
                "processing_enabled": runtime.config.enabled,
                "health_host": settings.WORKER_HEALTH_HOST,
                "health_port": settings.WORKER_HEALTH_PORT,
                "lease_seconds": runtime.config.lease_seconds,
                "heartbeat_seconds": runtime.config.heartbeat_seconds,
                "drain_timeout_seconds": runtime.config.drain_timeout_seconds,
                "registered_job_types": runtime.registry.job_types,
                "operational_schedulers_enabled": (
                    runs_operational_schedulers(runtime.config.worker_role)
                    and settings.WORKER_RUN_OPERATIONAL_SCHEDULERS
                ),
                "pipeline_download_stage_configured": (
                    "pipeline_download_stage"
                    in runtime_resources
                ),
                "pipeline_storage_stage_configured": (
                    "pipeline_storage_stage"
                    in runtime_resources
                ),
            },
        )
        runtime.run_forever()
        return 0
    except Exception as exc:
        worker_logger.critical(
            "worker_startup_failed",
            exc_info=True,
            extra={
                "worker_id": settings.WORKER_ID or "uninitialized",
                "error_code": type(exc).__name__,
                "error_message": "Worker dependency initialization failed.",
            },
        )
        return 1
    finally:
        if creative_pipeline_canary_scheduler is not None:
            creative_pipeline_canary_scheduler.stop()
        if source_sync_scheduler is not None:
            source_sync_scheduler.stop()
        if rrugc_source_scheduler is not None:
            rrugc_source_scheduler.stop()
        if agent_feedback_scheduler is not None:
            agent_feedback_scheduler.stop()
        if rrugc_maintenance_scheduler is not None:
            rrugc_maintenance_scheduler.stop()
        if products_run_all_scheduler is not None:
            products_run_all_scheduler.stop()
        if managed_cleanup_scheduler is not None:
            managed_cleanup_scheduler.stop()
        if rrugc_delivery_scheduler is not None:
            rrugc_delivery_scheduler.stop()
        if video_cache_cleanup is not None:
            video_cache_cleanup.stop()
        if visual_backfill_scheduler is not None:
            visual_backfill_scheduler.stop()
        if runtime is not None:
            runtime.close()
        if health_server is not None:
            health_server.close()


def run_default_worker() -> int:
    settings = Settings()
    return run_worker(settings, dependency_closers=(engine.dispose,))