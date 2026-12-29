import ipaddress
import json
import re
from datetime import datetime, timezone
from functools import lru_cache
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
from urllib.parse import urlsplit

from pydantic import SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from app.core.test_bootstrap import activate_test_environment
from app.providers.ai.gemini import GeminiModelLimit

activate_test_environment()
_BUILD_IDENTIFIER_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._+-]{0,127}$")
_ROLE_KEY_RE = re.compile(r"^[a-z][a-z0-9_.-]{1,127}$")

FEATURE_FLAG_NAMES = (
    "UNIFIED_ASSET_INGESTION_ENABLED",
    "CONTENT_DEDUP_ENABLED",
    "INCREMENTAL_SOURCE_SYNC_ENABLED",
    "SOURCE_SYNC_SCHEDULER_ENABLED",
    "GOOGLE_AUTO_SCAN_ON_LOGIN_ENABLED",
    "GOOGLE_FULL_SCAN_ON_FIRST_LOGIN_ENABLED",
    "PROCESSING_JOBS_ENABLED",
    "EXTERNAL_ASSET_DOWNLOADER_ENABLED",
    "MANAGED_ASSET_STORAGE_ENABLED",
    "AI_ANALYSIS_SOURCE_FALLBACK_ENABLED",
    "DYNAMIC_AI_METADATA_ENABLED",
    "AI_SINGLE_ANALYSIS_ENABLED",
    "AI_BATCH_ANALYSIS_ENABLED",
    "AI_AUTO_ANALYZE_ENABLED",
    "JEV_ENABLED",
    "JEV_SCOUT_QUERY_ENABLED",
    "OPENAI_AI_ENABLED",
    "OPENAI_BATCH_ENABLED",
    "SEARCH_PROJECTION_ENABLED",
    "ELASTICSEARCH_V2_ENABLED",
    "SEARCH_V3_ENABLED",
    "SEARCH_V3_REQUIRED",
    "SEARCH_QUERY_PARSER_V2_ENABLED",
    "EXTERNAL_INGESTION_API_ENABLED",
    "CAM_MCP_ENABLED",
    "TIKTOK_MUSIC_MCP_ENABLED",
    "DRIVE_METADATA_SIDECAR_ENABLED",
    "AI_EMERGENCY_STOP_ENABLED",
    "GEMINI_EMERGENCY_STOP_ENABLED",
    "OPENAI_EMERGENCY_STOP_ENABLED",
    "AI_BATCH_FALLBACK_TO_SINGLE_ENABLED",
    "PERSISTENT_AUTH_ENABLED",
    "RETENTION_CLEANUP_ENABLED",
    "MANAGED_STORAGE_AUTO_CLEANUP_ENABLED",
    "DETERMINISTIC_ACTIVE_ANALYSIS_ENABLED",
    "SEARCH_SHADOW_COMPARISON_ENABLED",
    "ELASTICSEARCH_INDEX_LIFECYCLE_ENABLED",
    "VISUAL_SEARCH_ENABLED",
    "VISUAL_SEARCH_UPLOAD_ENABLED",
    "VISUAL_SEARCH_CROP_ENABLED",
    "VISUAL_SEARCH_HYBRID_TEXT_ENABLED",
    "VISUAL_SEARCH_BACKFILL_ENABLED",
    "INVENTORY_AUTOMATION_ENABLED",
    "INVENTORY_WORKER_ENABLED",
    "MICROSOFT_SOURCE_CONNECTIONS_ENABLED",
    "ONEDRIVE_SOURCE_ENABLED",
    "DESKTOP_OAUTH_ENABLED",
    "VIDEO_GENERATION_ENABLED",
    "DOLA_RENDER_GATEWAY_ENABLED",
    "VIDEO_CDN_DELIVERY_GLOBAL_ROLLOUT_ENABLED",
    "VIDEO_CDN_DELIVERY_GUARD_ENABLED",
    "R2_VIDEO_PLAYBACK_DERIVED_ENABLED",
    "RRUGC_DELIVERY_AUTOMATION_ENABLED",
    "RRUGC_SOURCE_AUTO_SYNC_ENABLED",
    "AGENT_HARNESS_READ_API_ENABLED",
    "AGENT_HARNESS_MANAGEMENT_API_ENABLED",
    "AGENT_HARNESS_TRIAL_REGISTRATION_ENABLED",
    "AGENT_HARNESS_TRIAL_ADMISSION_ENABLED",
    "AGENT_HARNESS_TRIAL_CONTROL_CAPTURE_ENABLED",
    "AGENT_HARNESS_TRIAL_CHALLENGER_ENABLED",
    "AGENT_HARNESS_TRIAL_ARTWORK_VERIFY_ENABLED",
    "AGENT_HARNESS_TRIAL_ARTWORK_SNAPSHOT_ENABLED",
    "AGENT_HARNESS_FEEDBACK_SYNC_ENABLED",
    "AGENT_HARNESS_FEEDBACK_AUTO_CAPTURE_ENABLED",
    "AGENT_HARNESS_FEEDBACK_AUTO_PROCESS_ENABLED",
    "AGENT_HARNESS_EXECUTION_ENABLED",
)


class Settings(BaseSettings):
    """Validated application settings for architecture rollout flags."""

    model_config = SettingsConfigDict(extra="ignore", hide_input_in_errors=True)

    PUBLIC_APP_URL: str = "http://localhost:5173"
    CORS_ALLOWED_ORIGINS: str = "http://localhost:5173"
    TRUSTED_HOSTS: str = "localhost,127.0.0.1,testserver"
    API_DOCS_ENABLED: bool = True
    APP_VERSION: str = "0.4.0"
    BUILD_COMMIT: str = "unknown"
    PROXY_HEADERS_ENABLED: bool = False
    PROXY_TRUSTED_IPS: str = "127.0.0.1,::1"
    HEALTHCHECK_TIMEOUT_SECONDS: float = 2.0
    # API-only worker health probes; browsers never access worker ports directly.
    IMAGE_WORKER_HEALTH_URL: str = "http://127.0.0.1:8081"
    VIDEO_WORKER_HEALTH_URL: str = "http://127.0.0.1:8082"
    VIDEO_DELIVERY_WORKER_HEALTH_URL: str = "http://127.0.0.1:8088"
    DATABASE_URL: str | None = None
    DATABASE_POOL_SIZE: int = 3
    DATABASE_MAX_OVERFLOW: int = 2
    DATABASE_POOL_TIMEOUT_SECONDS: float = 30.0
    DATABASE_POOL_RECYCLE_SECONDS: int = 1800
    DATABASE_CONNECT_TIMEOUT_SECONDS: int = 10
    DATABASE_BACKUP_ENABLED: bool = False
    # Dedicated, read-only PostgreSQL login for full backups; never change DATABASE_URL.
    DATABASE_BACKUP_DATABASE_URL: str = ""
    DATABASE_BACKUP_DRIVE_FOLDER_ID: str = ""
    DATABASE_BACKUP_RETENTION_DAYS: int = 21
    DATABASE_BACKUP_MAX_FILES: int = 6
    DATABASE_BACKUP_MIN_FREE_BYTES: int = 1536 * 1024 * 1024
    DATABASE_BACKUP_STAGING_DIRECTORY: str = "/var/lib/creative-asset-manager/database-backup"

    UNIFIED_ASSET_INGESTION_ENABLED: bool = False
    CONTENT_DEDUP_ENABLED: bool = False
    INCREMENTAL_SOURCE_SYNC_ENABLED: bool = False
    SOURCE_SYNC_SCHEDULER_ENABLED: bool = False
    GOOGLE_AUTO_SCAN_ON_LOGIN_ENABLED: bool = False
    GOOGLE_FULL_SCAN_ON_FIRST_LOGIN_ENABLED: bool = False
    # Source OAuth routes are independently gateable during production rollout.
    MICROSOFT_SOURCE_CONNECTIONS_ENABLED: bool = True
    ONEDRIVE_SOURCE_ENABLED: bool = True
    # Desktop application login remains disabled until an explicit rollout.
    DESKTOP_OAUTH_ENABLED: bool = False
    PROCESSING_JOBS_ENABLED: bool = False
    # Passive read-only Agent Harness catalog. Never enables dispatch or learning.
    AGENT_HARNESS_READ_API_ENABLED: bool = False
    # Separate reviewed configuration-write gate; does not enable execution.
    AGENT_HARNESS_MANAGEMENT_API_ENABLED: bool = False
    # Manual prospective study/keyword reservation ONLY. No generation or agent execution.
    AGENT_HARNESS_TRIAL_REGISTRATION_ENABLED: bool = False
    # Shadow-only pre-generation admission; never activates treatment/exposure.
    AGENT_HARNESS_TRIAL_ADMISSION_ENABLED: bool = False
    # Only a trusted successful Stage 1 worker may attest baseline/control.
    # OFF by default; challenger routing and promotion remain forbidden.
    AGENT_HARNESS_TRIAL_CONTROL_CAPTURE_ENABLED: bool = False
    # Disabled experimental Stage 1 challenger; strict preregistered enum policy only.
    AGENT_HARNESS_TRIAL_CHALLENGER_ENABLED: bool = False
    # Explicit, authenticated, read-only remote image-byte verification. OFF.
    AGENT_HARNESS_TRIAL_ARTWORK_VERIFY_ENABLED: bool = False
    # Explicit verified PNG copy for QA, isolated from Output History. OFF.
    AGENT_HARNESS_TRIAL_ARTWORK_SNAPSHOT_ENABLED: bool = False
    # Opt-in admin-only candidate evidence sync; never promotes or runs agents.
    AGENT_HARNESS_FEEDBACK_SYNC_ENABLED: bool = False
    # Independent, opt-in Stage 1 vote outbox capture (same DB transaction).
    AGENT_HARNESS_FEEDBACK_AUTO_CAPTURE_ENABLED: bool = False
    # Independent bounded outbox processing; does not dispatch AI or promote.
    AGENT_HARNESS_FEEDBACK_AUTO_PROCESS_ENABLED: bool = False
    # Reserved safety gate: no worker references this until a later reviewed phase.
    AGENT_HARNESS_EXECUTION_ENABLED: bool = False
    EXTERNAL_ASSET_DOWNLOADER_ENABLED: bool = False
    MANAGED_ASSET_STORAGE_ENABLED: bool = False
    # Read-only, tenant-scoped fallback when managed storage auth is permanently unavailable.
    AI_ANALYSIS_SOURCE_FALLBACK_ENABLED: bool = False
    DYNAMIC_AI_METADATA_ENABLED: bool = False
    AI_SINGLE_ANALYSIS_ENABLED: bool = False
    AI_BATCH_ANALYSIS_ENABLED: bool = False
    AI_AUTO_ANALYZE_ENABLED: bool = False
    SEARCH_PROJECTION_ENABLED: bool = False
    ELASTICSEARCH_V2_ENABLED: bool = False
    SEARCH_V3_ENABLED: bool = False
    SEARCH_V3_REQUIRED: bool = True
    SEARCH_QUERY_PARSER_V2_ENABLED: bool = False
    EXTERNAL_INGESTION_API_ENABLED: bool = False
    CAM_MCP_ENABLED: bool = False
    CAM_MCP_MAX_CONCURRENT: int = 0
    CAM_MCP_QUEUE_WAIT_SECONDS: float = 15.0
    CAM_MCP_MAX_QUEUE_DEPTH: int = 32
    DRIVE_METADATA_SIDECAR_ENABLED: bool = False
    AI_EMERGENCY_STOP_ENABLED: bool = False
    GEMINI_EMERGENCY_STOP_ENABLED: bool = False
    OPENAI_EMERGENCY_STOP_ENABLED: bool = False
    AI_BATCH_FALLBACK_TO_SINGLE_ENABLED: bool = False
    PERSISTENT_AUTH_ENABLED: bool = False
    RETENTION_CLEANUP_ENABLED: bool = False
    # "all" preserves the existing policy; production can explicitly canary only
    # completed_job_payloads without touching sessions, outbox or source history.
    RETENTION_CLEANUP_RECORD_TYPES: str = "all"
    # Explicit opt-in prevents cleanup from deleting an existing backlog on deploy.
    MANAGED_STORAGE_AUTO_CLEANUP_ENABLED: bool = False
    DEVELOPMENT_PERSONAL_TENANT_ENABLED: bool = False
    DETERMINISTIC_ACTIVE_ANALYSIS_ENABLED: bool = False
    SEARCH_SHADOW_COMPARISON_ENABLED: bool = False
    ELASTICSEARCH_INDEX_LIFECYCLE_ENABLED: bool = False
    # Visual search remains fully opt-in until a later canary rollout. These
    # flags intentionally do not load an encoder or change Search V3.
    VISUAL_SEARCH_ENABLED: bool = False
    VISUAL_SEARCH_CANARY_TENANT_IDS: str = ""
    VISUAL_SEARCH_UPLOAD_ENABLED: bool = False
    VISUAL_SEARCH_CROP_ENABLED: bool = False
    VISUAL_SEARCH_HYBRID_TEXT_ENABLED: bool = False
    VISUAL_SEARCH_BACKFILL_ENABLED: bool = False
    # Historical visual indexing is deliberately progressive. Live writes stay
    # higher priority while backfill yields once this tenant-scoped queue cap is hit.
    VISUAL_SEARCH_BACKFILL_MAX_QUEUED_JOBS: int = 250
    VISUAL_SEARCH_BACKFILL_MAX_SLICE_ASSETS: int = 100
    VISUAL_SEARCH_BACKFILL_RECENT_DAYS: int = 30
    VISUAL_SEARCH_BACKFILL_SCHEDULER_INTERVAL_SECONDS: float = 15.0
    VISUAL_SEARCH_RANKING_IMAGE_WEIGHT: float = 0.82
    VISUAL_SEARCH_RANKING_TEXT_WEIGHT: float = 0.18
    VISUAL_SEARCH_RANKING_MAX_PER_SOURCE: int = 0
    VISUAL_ENCODER_URL: str = 'http://127.0.0.1:8091'
    VISUAL_ENCODER_TIMEOUT_SECONDS: float = 30.0
    VISUAL_ENCODER_INTERNAL_KEY: str = ''
    VIDEO_SEARCH_ENABLED: bool = False
    R2_VIDEO_CACHE_ENABLED: bool = False
    R2_ACCOUNT_ID: str = ""
    R2_BUCKET_NAME: str = ""
    R2_ACCESS_KEY_ID: SecretStr = SecretStr("")
    R2_SECRET_ACCESS_KEY: SecretStr = SecretStr("")
    R2_ENDPOINT: str = ""
    R2_VIDEO_CACHE_SOFT_LIMIT_BYTES: int = 8_000_000_000
    R2_VIDEO_CACHE_HARD_LIMIT_BYTES: int = 9_000_000_000
    R2_VIDEO_CACHE_MAX_OBJECT_BYTES: int = 1_800_000_000
    R2_VIDEO_CACHE_ACCESS_TOUCH_SECONDS: int = 300
    R2_VIDEO_CACHE_PREPARING_STALE_SECONDS: int = 3600
    # Absolute R2 video-cache retention: access never extends the deadline.
    R2_VIDEO_CACHE_MAX_AGE_DAYS: int = 30
    R2_VIDEO_CACHE_CLEANUP_INTERVAL_SECONDS: int = 600
    R2_VIDEO_CACHE_CLEANUP_BATCH_SIZE: int = 25
    R2_VIDEO_CACHE_CLEANUP_MAX_ITEMS_PER_RUN: int = 100
    R2_VIDEO_CACHE_REAL_SMOKE: bool = False
    # Derived review playback stays opt-in until the worker/migration is rolled out.
    R2_VIDEO_PLAYBACK_DERIVED_ENABLED: bool = False
    R2_VIDEO_PLAYBACK_MAX_SOURCE_BYTES: int = 1_800_000_000
    R2_VIDEO_PLAYBACK_MAX_OUTPUT_BYTES: int = 1_000_000_000
    R2_VIDEO_PLAYBACK_PROXY_THRESHOLD_KBPS: int = 12_000
    R2_VIDEO_PLAYBACK_MAX_WIDTH: int = 1920
    R2_VIDEO_PLAYBACK_MAX_HEIGHT: int = 1080
    R2_VIDEO_PLAYBACK_VIDEO_BITRATE_KBPS: int = 6_000
    R2_VIDEO_PLAYBACK_AUDIO_BITRATE_KBPS: int = 128
    R2_VIDEO_PLAYBACK_PREPARATION_TIMEOUT_SECONDS: int = 3600
    # Backfill is admitted in bounded bursts by the dedicated delivery lane.
    R2_VIDEO_PLAYBACK_BACKFILL_BATCH_SIZE: int = 8
    R2_VIDEO_PLAYBACK_BACKFILL_MAX_QUEUED_JOBS: int = 16
    R2_VIDEO_MEDIA_BASE_URL: str = ""
    # Exceptional zero-custom-domain mode. Keep false unless the operator
    # intentionally accepts a workers.dev delivery hostname for this deployment.
    R2_VIDEO_MEDIA_ALLOW_WORKERS_DEV: bool = False
    R2_VIDEO_MEDIA_SIGNING_SECRET: SecretStr = SecretStr("")
    R2_VIDEO_MEDIA_TICKET_TTL_SECONDS: int = 600
    VIDEO_CDN_DELIVERY_CANARY_TENANT_IDS: str = ""
    VIDEO_CDN_DELIVERY_GLOBAL_ROLLOUT_ENABLED: bool = False
    VIDEO_CDN_DELIVERY_GUARD_ENABLED: bool = False
    VIDEO_CDN_DELIVERY_GUARD_FAILURE_THRESHOLD: int = 3
    VIDEO_CDN_DELIVERY_GUARD_PROBE_INTERVAL_SECONDS: int = 30
    VIDEO_CDN_DELIVERY_GUARD_COOLDOWN_SECONDS: int = 120
    VIDEO_CDN_DELIVERY_GUARD_TIMEOUT_SECONDS: float = 2.0
    # Image generation is deny-by-default. Provider selection is explicit and
    # Firefly/Gemini never fall back to one another.
    IMAGE_GENERATION_ENABLED: bool = False
    FIREFLY_IMAGE_GENERATION_ENABLED: bool = False
    GEMINI_IMAGE_GENERATION_ENABLED: bool = False
    CODEX_IMAGE_GENERATION_ENABLED: bool = False
    RRUGC_IMAGE_GENERATION_PROVIDER: str = "gemini"
    CODEX_IMAGE_BINARY: str = "codex"
    CODEX_IMAGE_HOME: str = "/var/lib/creative-asset-manager/codex"
    CODEX_IMAGE_SKILL: str = "worker-hat-v1"
    CODEX_IMAGE_MODEL: str = ""
    # Queue one draft automatically for each newly Picked Etsy listing.
    # Existing Picked history is still backfilled in small bounded batches;
    # never requeue all historical records on startup or auto-publish drafts.
    ETSY_TIKTOK_LISTING_ENABLED: bool = True
    ETSY_TIKTOK_AUTO_ON_PICK_ENABLED: bool = True
    ETSY_TIKTOK_BACKFILL_MAX_PER_REQUEST: int = 5
    # Read-only YTuong YTrends MCP gives Etsy market snapshots only.
    # Enabled for manual Picked drafts; no TikTok Shop search metrics implied.
    ETSY_TIKTOK_YTRENDS_ENABLED: bool = True
    ETSY_TIKTOK_YTRENDS_BEARER_TOKEN: SecretStr = SecretStr("")
    ETSY_TIKTOK_YTRENDS_TIMEOUT_SECONDS: float = 8.0
    # Always-on 5-tier US commercial trending & CC0 studio music pool for Jenca 9:16 videos.
    # Cascades Apify MCP -> Openverse CC0 -> Multi-CDN studio backup -> stale cache -> offline harmonic groove.
    TIKTOK_MUSIC_MCP_ENABLED: bool = True
    TIKTOK_MUSIC_APIFY_TOKEN: SecretStr = SecretStr("")
    TIKTOK_MUSIC_MCP_URL: str = "https://mcp.apify.com?tools=call-actor,get-actor-run,get-dataset-items"
    TIKTOK_MUSIC_CACHE_TTL_SECONDS: int = 86400
    TIKTOK_MUSIC_MIN_POOL_TRACKS: int = 15
    TIKTOK_MUSIC_MAX_POOL_TRACKS: int = 36
    TIKTOK_MUSIC_MAX_AUDIO_BYTES: int = 15 * 1024 * 1024
    TIKTOK_MUSIC_SYNC_MAX_CHARGE_USD: float = 0.35
    # Manual Picked draft engine is Codex-only; Gemini settings are rejected.
    # Codex uses the existing ChatGPT CLI login, not OPENAI_API_KEY,
    # and is serialised across the worker host.
    ETSY_TIKTOK_EXECUTION_ENGINE: str = "codex"
    ETSY_TIKTOK_CODEX_HOME: str = "/var/lib/creative-asset-manager/codex"
    ETSY_TIKTOK_CODEX_TIMEOUT_SECONDS: int = 240
    ETSY_TIKTOK_CODEX_MODEL: str = ""
    RRUGC_CREATIVE_BRIEF_ENABLED: bool = True
    # Temporarily disable provider/quota retry loops; users may retry a brief manually.
    RRUGC_CREATIVE_BRIEF_AUTO_RETRY_ENABLED: bool = False
    RRUGC_CREATIVE_BRIEF_MODEL: str = ""
    RRUGC_CREATIVE_BRIEF_TIMEOUT_SECONDS: int = 180
    # Bound Codex text-only analysis across image workers (legacy: 1 slot).
    # A value of 1 is an immediate operational fallback for provider pressure.
    RRUGC_CREATIVE_BRIEF_MAX_CONCURRENCY: int = 2
    # Creative Engine V3 P1 read-only bridge: requires explicit tenant canary.
    # Disabled by default; never enables a worker, image generation or handoff.
    CREATIVE_ENGINE_V3_ENABLED: bool = False
    CREATIVE_ENGINE_V3_CANARY_TENANT_IDS: str = ""
    # Explicit opt-in, independent from read-only V3 preview or Creative Brief V1.
    CREATIVE_ENGINE_V3_IMAGEGEN_ENABLED: bool = False
    # V3 is Codex CLI only: no Images API cost, provider switching, or fallback.
    # Unknown values intentionally disable generation rather than using API.
    CREATIVE_ENGINE_V3_IMAGE_PROVIDER: str = "codex"
    CODEX_IMAGE_TIMEOUT_SECONDS: int = 900
    # Stage 1 uses meaning-first Creative Brief V3 exclusively for new artwork.
    # Old Google Fonts/keyword Skills are retained only for historical records
    # and the upload of already generated PNGs; never create another legacy run.
    RRUGC_STAGE1_LEGACY_GENERATION_ENABLED: bool = False
    RRUGC_STAGE1_EXPECTED_OUTPUT_COUNT: int = 6
    # Typography V2 is additive and invisible until the gated pilot is approved.
    # Empty canary list means disabled for all tenants even when the global
    # flag is true: intentional deny-by-default safety boundary.
    TYPOGRAPHY_V2_ENABLED: bool = False
    TYPOGRAPHY_V2_CANARY_TENANT_IDS: str = ""
    # Separate server-side opt-in for one-shot G3 pilot runs; never schedules work.
    TYPOGRAPHY_V2_PILOT_WORKER_ENABLED: bool = False
    # A distinct, default-off ImageGen pilot gate, independent of the G3
    # analyzer worker; no automatic Stage 1 dispatch can activate this.
    TYPOGRAPHY_V2_IMAGEGEN_PILOT_ENABLED: bool = False
    # One-shot, agent-authenticated Pinterest Design Scout intake only. Never enables generation.
    TYPOGRAPHY_V2_DESIGN_SCOUT_ENABLED: bool = False
    # Never set until migration, backend rollback and capacity are verified.
    TYPOGRAPHY_V2_PILOT_ROLLBACK_VERIFIED: bool = False
    TYPOGRAPHY_V2_OUTPUT_PUBLISH_ENABLED: bool = False
    TYPOGRAPHY_V2_STAGE2_HANDOFF_ENABLED: bool = False  # Private V2 history; default OFF
    CLOUDFLARE_IMAGE_GENERATION_ENABLED: bool = False
    CONCEPT_SHORT_CLOUDFLARE_EDIT_ENABLED: bool = False
    CLOUDFLARE_AI_ACCOUNT_ID: str = ""
    CLOUDFLARE_AI_API_TOKEN: str = ""
    GEMINI_IMAGE_API_KEY: str | None = None
    IMAGE_GENERATION_STAGING_ROOT: str = "/var/lib/creative-asset-manager/image-generation"
    FIREFLY_SERVICES_CLIENT_ID: str = ""
    FIREFLY_SERVICES_CLIENT_SECRET: str = ""
    GEMINI_IMAGE_MODEL: str = "gemini-3.1-flash-image"
    VIDEO_GENERATION_ENABLED: bool = False
    DOLA_RENDER_GATEWAY_ENABLED: bool = False
    VIDEO_GENERATION_CANARY_TENANT_IDS: str = ""
    DOLA_RENDER_GATEWAY_URL: str = "http://127.0.0.1:8100"
    DOLA_RENDER_GATEWAY_INTERNAL_KEY: str = ""
    DOLA_RENDER_GATEWAY_TIMEOUT_SECONDS: float = 10.0
    DOLA_RENDER_GATEWAY_CONTENT_TIMEOUT_SECONDS: float = 300.0
    VIDEO_GENERATION_POLL_SECONDS: float = 10.0
    VIDEO_GENERATION_STAGING_ROOT: str = "/var/lib/creative-asset-manager/video-generation"
    VIDEO_GENERATION_MAX_OUTPUT_BYTES: int = 256 * 1024 * 1024
    VIDEO_ANALYSIS_ENABLED: bool = False
    VIDEO_PROXY_ENABLED: bool = False
    VIDEO_PROXY_STALE_RETENTION_HOURS: int = 24
    # Covers the complete source download and FFmpeg preparation phase.
    VIDEO_PROXY_PREPARATION_TIMEOUT_SECONDS: int = 3600
    VIDEO_PROXY_SOURCE_DOWNLOAD_ATTEMPTS: int = 3
    VIDEO_GEMINI_FILE_PROCESSING_TIMEOUT_SECONDS: int = 600
    VIDEO_AI_TOKEN_SAFETY_RATIO: float = 0.80
    VIDEO_AI_DAILY_BUDGET_RATIO: float = 0.90
    # Video uses an independent Gemini project on the Free Tier. It must never
    # silently consume the Image/Creative project quota.
    VIDEO_GEMINI_PROJECT_QUOTA_SCOPE: str = "video"
    VIDEO_GEMINI_MODEL_POOL: str = ""
    VIDEO_GEMINI_MODEL_LIMITS: str = ""
    VIDEO_GEMINI_PROJECT_DAILY_REQUEST_LIMIT: int | None = None
    VIDEO_AI_REQUIRE_EXPLICIT_MODEL_LIMITS: bool = True
    VIDEO_AI_PROMPT_VERSION: str = "video-search-prompt-v1"
    VIDEO_AI_ANALYSIS_VERSION: str = "video-search-analysis-v1"
    VIDEO_PROXY_MAX_WIDTH: int = 1280
    VIDEO_PROXY_MAX_HEIGHT: int = 720
    VIDEO_PROXY_FPS: int = 15
    VIDEO_PROXY_VIDEO_BITRATE_KBPS: int = 1500
    VIDEO_PROXY_AUDIO_BITRATE_KBPS: int = 64
    VIDEO_CHUNK_SECONDS: int = 1200
    VIDEO_PROXY_MAX_CHUNK_BYTES: int = 1_500_000_000
    VIDEO_PROXY_MAX_SOURCE_BYTES: int = 1_500_000_000
    # Host safety ceiling is independent from tenant/runtime overrides. Production
    # can lower it, but an oversized source must not consume the VPS disk first.
    VIDEO_PROXY_HOST_SOURCE_CEILING_BYTES: int = 1_500_000_000
    # Keep enough filesystem headroom for PostgreSQL, Elasticsearch and deploys
    # while a proxy source + output chunks coexist.
    VIDEO_PROXY_MIN_FREE_DISK_BYTES: int = 8 * 1024 * 1024 * 1024
    VIDEO_TEMP_DIRECTORY: str = ""
    PIPELINE_TEMP_DIRECTORY: str = ""
    PIPELINE_TEMP_GOOGLE_DRIVE_FOLDER_ID: str = ""
    PIPELINE_TEMP_MAX_FILES: int = 2000
    PIPELINE_DOWNLOAD_TIMEOUT_SECONDS: float = 120.0
    INVENTORY_AUTOMATION_ENABLED: bool = False
    INVENTORY_WORKER_ENABLED: bool = False
    INVENTORY_DRIVE_POLLER_ENABLED: bool = False
    INVENTORY_DAILY_SCHEDULER_ENABLED: bool = False
    INVENTORY_DAILY_SCHEDULER_POLL_SECONDS: int = 30
    # Deployment controls are deny-by-default. Tenant IDs and credentials stay in deployment secrets.
    INVENTORY_TENANT_ALLOWLIST: str = ""
    INVENTORY_SHADOW_MODE: bool = False
    INVENTORY_AI_GEMINI_API_KEY: str | None = None
    # Canonical runtime fallback; legacy INVENTORY_AI_GEMINI_API_KEY remains supported.
    INVENTORY_GEMINI_API_KEY: str | None = None
    # Within the same tenant, Inventory can borrow Image/Video Gemini keys only
    # when its own selected key is missing or rejected (401/403). Never borrow on 429.
    INVENTORY_GEMINI_SHARED_FALLBACK_ENABLED: bool = True
    # Dedicated AES-256-GCM master key for tenant-configured Inventory AI secrets.
    INVENTORY_CREDENTIAL_ENCRYPTION_KEY: str = ""
    INVENTORY_AI_PROJECT_QUOTA_SCOPE: str = "inventory"
    AUTH_PROCESSING_ADMIN_ALLOWLIST_COMPAT_ENABLED: bool = False
    AUTH_SELF_SIGNUP_ENABLED: bool = False
    AI_STORE_RAW_RESPONSE_ENABLED: bool = False
    GEMINI_API_KEY: str | None = None
    GEMINI_FAILOVER_DEFERRED_THRESHOLD: int = 100
    # Separate AES-256-GCM master key for tenant-configured Creative AI secrets.
    # This is intentionally independent from Inventory credentials and OAuth keys.
    CREATIVE_AI_CREDENTIAL_ENCRYPTION_KEY: str = ""
    GEMINI_MODEL: str = "gemini-3.5-flash-lite"
    GEMINI_TIMEOUT_SECONDS: float = 45.0
    GEMINI_ALLOWED_MODELS: str = "gemini-3.5-flash-lite,gemini-3.1-flash-lite,gemini-3.6-flash,gemini-3.7-flash,gemini-2.5-flash-lite,gemini-2.5-flash"
    GEMINI_MODEL_POOL: str = "gemini-3.5-flash-lite,gemini-3.1-flash-lite,gemini-3.6-flash,gemini-3.7-flash,gemini-2.5-flash-lite,gemini-2.5-flash"
    GEMINI_MODEL_LIMITS: str = ""
    GEMINI_MODEL_COOLDOWN_SECONDS: float = 60.0
    GEMINI_PROJECT_QUOTA_SCOPE: str = "default"
    GEMINI_PROJECT_DAILY_REQUEST_LIMIT: int | None = None
    AI_MODEL_RPM_LIMITS: str = ""
    AI_MODEL_RPM_GEMINI_2_5_FLASH: int | None = None
    AI_MODEL_RPM_GPT_4_1_MINI: int | None = None
    AI_JOB_MIN_INTERVAL_SECONDS: float = 10.0
    # RRUGC/Pinterest shares the Creative/Image Gemini keys but runs as a
    # deliberately slower background lane so reference discovery cannot flood
    # the same provider pool used by normal image analysis.
    RRUGC_GEMINI_MIN_INTERVAL_SECONDS: float = 20.0
    RRUGC_GEMINI_MAX_CONCURRENCY: int = 1
    # When the visible Pinterest candidate queue grows large and several
    # independent Gemini credentials are healthy, drain it faster without
    # changing the normal low-impact RRUGC background pace.
    RRUGC_GEMINI_DRAIN_MODE_ENABLED: bool = True
    RRUGC_GEMINI_DRAIN_BACKLOG_THRESHOLD: int = 120
    RRUGC_GEMINI_DRAIN_MIN_CREDENTIALS: int = 4
    # Review and Keyword share an approximately equal start budget during backlog.
    # Independent Gemini model/key/project quota checks remain authoritative.
    RRUGC_GEMINI_DRAIN_MIN_INTERVAL_SECONDS: float = 12.0
    RRUGC_GEMINI_DRAIN_MAX_CONCURRENCY: int = 2
    AI_JOB_RATE_LIMIT_SAFETY_SECONDS: float = 0.5
    AI_RATE_LIMIT_429_MAX_RETRIES: int = 8
    AI_RATE_LIMIT_BACKOFF_MAX_SECONDS: float = 300.0
    # TypeSafe AI Jev is an optional decision layer. It must never be
    # required for pipeline completion; when disabled, unconfigured, out of
    # credit, rate-limited, or unavailable, callers fall back to existing logic.
    JEV_ENABLED: bool = False
    # RRUGC/Pinterest Scout query-controller rollout is separately gated so
    # enabling Jev for another workflow cannot create Scout traffic.
    JEV_SCOUT_QUERY_ENABLED: bool = False
    JEV_API_KEY: SecretStr = SecretStr("")
    JEV_BASE_URL: str = "https://api.typesafe.ai"
    JEV_MODEL: str = "jev-latest"
    JEV_MODE: str = "shadow"
    JEV_TIMEOUT_SECONDS: float = 1.5
    JEV_MAX_RETRIES: int = 1
    JEV_CIRCUIT_FAILURE_THRESHOLD: int = 5
    JEV_CIRCUIT_OPEN_SECONDS: int = 300
    JEV_BILLING_RECHECK_SECONDS: int = 3600
    JEV_CACHE_TTL_SECONDS: int = 1800
    JEV_DAILY_BUDGET_USD: float = 1.0
    JEV_MONTHLY_BUDGET_USD: float = 10.0
    JEV_INPUT_PRICE_PER_MILLION_USD: float = 0.042
    OPENAI_AI_ENABLED: bool = False
    OPENAI_API_KEY: str | None = None
    OPENAI_BASE_URL: str | None = None
    OPENAI_DEFAULT_MODEL: str = ""
    OPENAI_ALLOWED_MODELS: str = ""
    OPENAI_TIMEOUT_SECONDS: float = 60.0
    OPENAI_MAX_RETRIES: int = 2
    OPENAI_IMAGE_DETAIL: str = "auto"
    OPENAI_STORE_RESPONSES: bool = False
    OPENAI_ORGANIZATION: str | None = None
    OPENAI_PROJECT: str | None = None
    CREATIVE_PIPELINE_SEEDANCE_MODEL: str | None = None
    CREATIVE_PIPELINE_GOOGLE_OMNI_MODEL: str | None = None
    # CP-13: deny-by-default daily discovery canary.
    CREATIVE_PIPELINE_CANARY_ENABLED: bool = False
    CREATIVE_PIPELINE_CANARY_ROOT_FOLDER_ID: str = ""
    CREATIVE_PIPELINE_CANARY_TIMEZONE: str = "Asia/Ho_Chi_Minh"
    CREATIVE_PIPELINE_CANARY_SCAN_HOUR: int = 6
    CREATIVE_PIPELINE_CANARY_POLL_INTERVAL_SECONDS: float = 60.0
    CREATIVE_PIPELINE_CANARY_MAX_ACTIVE_RUNS: int = 1
    # CP-16: execution stays disabled until all exact canary scopes are configured.
    CREATIVE_PIPELINE_ROLLOUT_ENABLED: bool = False
    CREATIVE_PIPELINE_ROLLOUT_TENANT_IDS: str = ""
    CREATIVE_PIPELINE_ROLLOUT_EXTERNAL_SOURCE_IDS: str = ""
    CREATIVE_PIPELINE_ROLLOUT_SOURCE_GROUP_FOLDER_IDS: str = ""
    CREATIVE_PIPELINE_ROLLOUT_LISTING_FOLDER_IDS: str = ""
    CREATIVE_PIPELINE_ROLLOUT_MAX_ACTIVE_RUNS: int = 1
    OPENAI_BATCH_ENABLED: bool = False
    OPENAI_BATCH_COMPLETION_WINDOW: str = "24h"
    OPENAI_BATCH_MAX_ITEMS: int = 1000
    OPENAI_BATCH_MAX_FILE_BYTES: int = 150_000_000
    OPENAI_BATCH_POLL_INTERVAL_SECONDS: float = 60.0
    OPENAI_BATCH_RESULT_PAGE_OR_CHUNK_SIZE: int = 65_536
    OPENAI_BATCH_INPUT_RETENTION_HOURS: int = 24
    OPENAI_BATCH_OUTPUT_RETENTION_HOURS: int = 24
    AI_ANALYSIS_MAX_SOURCE_BYTES: int = 25_000_000
    AI_ANALYSIS_MAX_SOURCE_WIDTH: int = 20_000
    AI_ANALYSIS_MAX_SOURCE_HEIGHT: int = 20_000
    AVIF_PREVIEW_MAX_INPUT_BYTES: int = 25_000_000
    AI_ANALYSIS_MAX_OUTPUT_BYTES: int = 8_000_000
    AI_ANALYSIS_MAX_WIDTH: int = 2048
    AI_ANALYSIS_MAX_HEIGHT: int = 2048
    AI_ANALYSIS_MAX_PIXELS: int = 4_194_304
    AI_ANALYSIS_MAX_DECODE_PIXELS: int = 120_000_000
    AI_ANALYSIS_JPEG_QUALITY: int = 88
    AI_ANALYSIS_MAX_VALIDATION_ATTEMPTS: int = 2
    AI_ESTIMATED_OUTPUT_UNITS: int = 4096
    AI_PILOT_CONFIRMATION_THRESHOLD_MICROS: int = 1_000_000
    AI_BATCH_MAX_ITEMS: int = 100
    AI_BATCH_MAX_REQUEST_BYTES: int = 20_000_000
    AI_ANALYSIS_BULK_MAX_ITEMS: int = 100
    AI_ANALYSIS_BULK_MAX_PAYLOAD_BYTES: int = 262_144
    AI_BATCH_MINIMUM_AGE_SECONDS: int = 300
    AI_BATCH_POLL_INTERVAL_SECONDS: float = 30.0
    AI_BATCH_MAX_ITEM_ATTEMPTS: int = 3
    GOOGLE_CLIENT_ID: str | None = None
    GOOGLE_CLIENT_SECRET: str | None = None
    GOOGLE_MANAGED_STORAGE_ROOT_FOLDER_ID: str | None = None
    ELASTICSEARCH_URL: str | None = None
    ELASTICSEARCH_INDEX_PREFIX: str = "creative-assets"
    SEARCH_SUGGESTIONS_REQUEST_TIMEOUT_SECONDS: float = 0.8
    SEARCH_SUGGESTIONS_QUERY_TIMEOUT_MS: int = 300
    SEARCH_SUGGESTIONS_CACHE_TTL_SECONDS: int = 45
    SEARCH_SUGGESTIONS_CACHE_MAX_ENTRIES: int = 512
    SEARCH_SHADOW_DEFAULT_TIMEOUT_MS: int = 250
    SEARCH_SHADOW_MAX_TIMEOUT_MS: int = 2000
    SEARCH_SHADOW_DEFAULT_SAMPLE_PERCENTAGE: int = 0
    SEARCH_SHADOW_OBSERVATION_RETENTION_DAYS: int = 30
    SEARCH_SHADOW_SHUTDOWN_TIMEOUT_MS: int = 2000
    ELASTICSEARCH_INDEX_MIN_RETIREMENT_AGE_HOURS: int = 24
    ELASTICSEARCH_INDEX_MIN_PREVIOUS_VERSIONS: int = 1


    WORKER_ID: str | None = None
    WORKER_ROLE: str = "all"
    WORKER_LEASE_SECONDS: int = 60
    WORKER_HEARTBEAT_SECONDS: float = 15.0
    WORKER_IDLE_POLL_SECONDS: float = 2.0
    # Stage-1 PostgreSQL wakeups; safe to disable without changing claim SQL.
    WORKER_NOTIFY_ENABLED: bool = False
    WORKER_NOTIFY_INTERACTIVE_MAX_IDLE_SECONDS: float = 13.0
    WORKER_NOTIFY_DEDICATED_MAX_IDLE_SECONDS: float = 35.0
    WORKER_DRAIN_TIMEOUT_SECONDS: float = 30.0
    WORKER_SOURCE_DOWNLOAD_FAIRNESS_EVERY: int = 2
    # Production may run several workers for throughput, but recurring
    # operational schedulers must have a single elected process.
    WORKER_RUN_OPERATIONAL_SCHEDULERS: bool = True
    WORKER_HEALTH_HOST: str = "127.0.0.1"
    WORKER_HEALTH_PORT: int = 8081
    WORKER_LOG_LEVEL: str = "INFO"
    INVENTORY_WORKER_ID: str | None = None
    INVENTORY_WORKER_CONCURRENCY: int = 1
    INVENTORY_WORKER_LEASE_SECONDS: int = 60
    INVENTORY_WORKER_HEARTBEAT_SECONDS: float = 15.0
    INVENTORY_WORKER_IDLE_POLL_SECONDS: float = 2.0
    INVENTORY_WORKER_DRAIN_TIMEOUT_SECONDS: float = 30.0
    INVENTORY_WORKER_HEALTH_HOST: str = "127.0.0.1"
    INVENTORY_WORKER_HEALTH_PORT: int = 8082
    INVENTORY_SOURCE_STORAGE_ROOT: str = "/var/lib/creative-asset-manager/inventory"
    INVENTORY_DOWNLOAD_MAX_BYTES: int = 100 * 1024 * 1024
    INVENTORY_PREPARE_MAX_SOURCE_BYTES: int = 100 * 1024 * 1024
    INVENTORY_PREPARE_MAX_SOURCE_WIDTH: int = 20_000
    INVENTORY_PREPARE_MAX_SOURCE_HEIGHT: int = 20_000
    INVENTORY_PREPARE_MAX_DECODE_PIXELS: int = 120_000_000
    INVENTORY_PREPARE_MAX_OUTPUT_BYTES: int = 8 * 1024 * 1024
    INVENTORY_PREPARE_MAX_WIDTH: int = 2048
    INVENTORY_PREPARE_MAX_HEIGHT: int = 2048
    INVENTORY_PREPARE_JPEG_QUALITY: int = 85
    INVENTORY_AI_ENABLED: bool = False
    INVENTORY_AI_PROVIDER: str = "gemini"
    INVENTORY_CODEX_ACCOUNT: str = "account-1"
    # 16 bounded carry-forward rounds must fit the 30-minute systemd lifecycle.
    INVENTORY_CODEX_TIMEOUT_SECONDS: int = 80
    INVENTORY_AI_ALLOWED_MODELS: str = ""
    INVENTORY_AI_TIMEOUT_SECONDS: float = 45.0
    INVENTORY_AI_DEFAULT_DAILY_BUDGET_MICROS: int = 0
    INVENTORY_AI_DEFAULT_MONTHLY_BUDGET_MICROS: int = 0
    AI_ANALYSIS_LEASE_SECONDS: int = 300
    PROCESSING_POLICY_CACHE_TTL_SECONDS: float = 5.0
    PROCESSING_POLICY_ADMIN_IDS: str = ""
    OAUTH_TOKEN_ENCRYPTION_KEYS: str = ""
    OAUTH_ACTIVE_KEY_VERSION: str = "v1"
    SENSITIVE_URL_ENCRYPTION_KEYS: str = ""
    SENSITIVE_URL_ACTIVE_KEY_VERSION: str = "v1"
    RETENTION_INGESTION_URL_HOURS: int = 24
    RETENTION_COMPLETED_INGESTION_DAYS: int = 30
    RETENTION_RAW_AI_RESPONSE_DAYS: int = 7
    RETENTION_COMPLETED_JOB_DAYS: int = 30
    RETENTION_DEAD_LETTER_DAYS: int = 30
    RETENTION_RATE_LIMIT_HOURS: int = 2
    RETENTION_OUTBOX_DAYS: int = 30
    RETENTION_TEMP_EXPORT_DAYS: int = 7
    RETENTION_SOURCE_SYNC_RUN_DAYS: int = 30
    SOURCE_SYNC_POLL_INTERVAL_SECONDS: int = 60
    # Suppress redundant scheduled provider polls after a successful completed
    # incremental sync; never delays manual/full/bootstrap/continuation work.
    SOURCE_SYNC_COMPLETED_BACKOFF_SECONDS: int = 180
    SOURCE_SYNC_MAX_SOURCES_PER_TICK: int = 100
    SOURCE_SYNC_JOB_STALE_SECONDS: int = 900
    # Yield large provider traversals back to the durable queue instead of
    # monopolizing one image worker for an entire 60k+ asset reconciliation.
    SOURCE_SYNC_MAX_PAGES_PER_JOB: int = 25
    # A daily reconciliation catches provider changes that incremental cursors can miss.
    SOURCE_SYNC_DAILY_FULL_SCAN_ENABLED: bool = True
    SOURCE_SYNC_DAILY_FULL_SCAN_HOUR: int = 10
    SOURCE_SYNC_DAILY_FULL_SCAN_TIMEZONE: str = "Asia/Ho_Chi_Minh"
    SOURCE_SYNC_FULL_SCAN_PRIORITY: int = 20
    SOURCE_SYNC_INCREMENTAL_PRIORITY: int = 5
    RETENTION_CLEANUP_BATCH_SIZE: int = 500
    RETENTION_CLEANUP_MAX_ROWS: int = 5000
    RETENTION_CLEANUP_INTERVAL_SECONDS: int = 86400
    # Production retention never starts without this much actual free space and
    # a recently verified remote database backup receipt.
    RETENTION_CLEANUP_MIN_FREE_BYTES: int = 8 * 1024 * 1024 * 1024
    RETENTION_CLEANUP_BACKUP_MAX_AGE_HOURS: int = 108
    MANAGED_STORAGE_COMPLETED_RETENTION_HOURS: int = 6
    MANAGED_STORAGE_FAILED_RETENTION_HOURS: int = 24
    MANAGED_STORAGE_CLEANUP_INTERVAL_SECONDS: int = 3600
    MANAGED_STORAGE_CLEANUP_BATCH_SIZE: int = 100
    MANAGED_STORAGE_CLEANUP_MAX_ITEMS_PER_RUN: int = 500
    MANAGED_STORAGE_CLEANUP_PEAK_START_HOUR: int = 8
    MANAGED_STORAGE_CLEANUP_PEAK_END_HOUR: int = 22
    MANAGED_STORAGE_CLEANUP_PEAK_INTERVAL_SECONDS: int = 300
    MANAGED_STORAGE_CLEANUP_PEAK_BATCH_SIZE: int = 50
    MANAGED_STORAGE_CLEANUP_OFFPEAK_BATCH_SIZE: int = 300
    MANAGED_STORAGE_CLEANUP_PRESSURE_PERCENT: int = 80
    MANAGED_STORAGE_CLEANUP_CRITICAL_PERCENT: int = 95
    # RRUGC delivery automation stays opt-in. It only retries previously-created
    # delivery packages and reconciles package lifecycle; it never invents a
    # destination or auto-exports new catalog assets.
    RRUGC_DELIVERY_AUTOMATION_ENABLED: bool = False
    RRUGC_SOURCE_AUTO_SYNC_ENABLED: bool = True
    RRUGC_SOURCE_AUTO_SYNC_INTERVAL_SECONDS: int = 120
    RRUGC_MAINTENANCE_ENABLED: bool = True
    RRUGC_MAINTENANCE_INTERVAL_SECONDS: int = 60
    RRUGC_MAINTENANCE_BATCH_SIZE: int = 100
    RRUGC_IMPORT_STALE_SECONDS: int = 3600
    RRUGC_IMPORT_RECOVERY_BATCH_SIZE: int = 25
    RRUGC_GEMINI_RETRY_WAKE_BATCH_SIZE: int = 10
    RRUGC_DELIVERY_MAINTENANCE_INTERVAL_SECONDS: int = 300
    RRUGC_DELIVERY_MAINTENANCE_MAX_PACKAGES_PER_RUN: int = 20
    RRUGC_DELIVERY_AUTO_RETRY_MAX_ATTEMPTS: int = 5
    RRUGC_DELIVERY_AUTO_RETRY_BASE_SECONDS: int = 300
    RRUGC_DELIVERY_AUTO_RETRY_MAX_SECONDS: int = 10800
    # Bounded Google Drive staging capacity. Zero disables byte-based admission.
    MANAGED_STORAGE_STAGING_MAX_BYTES: int = 0
    AUTH_SESSION_TTL_SECONDS: int = 30 * 24 * 60 * 60
    AUTH_STATE_TTL_SECONDS: int = 600
    AUTH_REFRESH_LEASE_SECONDS: int = 30
    AUTH_COOKIE_SECURE: bool = False
    AUTH_COOKIE_SAMESITE: str = "lax"
    AUTH_COOKIE_DOMAIN: str | None = None
    AUTH_COOKIE_PATH: str = "/"
    AUTH_DEFAULT_TENANT_ID: str = ""
    AUTH_ALLOWED_EMAIL_DOMAINS: str = ""
    AUTH_SELF_SIGNUP_DEFAULT_ROLE: str = "viewer"
    AUTH_LEGACY_ACTOR_SESSION_COMPAT_UNTIL: str = ""
    APP_ENV: str = "development"

    @field_validator(
        *FEATURE_FLAG_NAMES,
        "API_DOCS_ENABLED",
        "PROXY_HEADERS_ENABLED",
        "OPENAI_STORE_RESPONSES",
        "DEVELOPMENT_PERSONAL_TENANT_ENABLED",
        "AUTH_PROCESSING_ADMIN_ALLOWLIST_COMPAT_ENABLED",
        "AUTH_SELF_SIGNUP_ENABLED",
        mode="before",
    )
    @classmethod
    def validate_boolean_flags(cls, value: Any) -> bool:
        if isinstance(value, bool):
            return value
        if isinstance(value, str):
            normalized = value.strip().lower()
            if normalized == "true":
                return True
            if normalized == "false":
                return False
        raise ValueError("feature flags must be either 'true' or 'false'")

    @field_validator("SOURCE_SYNC_COMPLETED_BACKOFF_SECONDS")
    @classmethod
    def validate_source_sync_completed_backoff(cls, value: int) -> int:
        if value < 0 or value > 86400:
            raise ValueError("SOURCE_SYNC_COMPLETED_BACKOFF_SECONDS must be between 0 and 86400")
        return value

    @field_validator(
        "SOURCE_SYNC_POLL_INTERVAL_SECONDS",
        "SOURCE_SYNC_MAX_SOURCES_PER_TICK",
        "SOURCE_SYNC_JOB_STALE_SECONDS",
        "SOURCE_SYNC_MAX_PAGES_PER_JOB",
    )
    @classmethod
    def validate_source_sync_scheduler_limits(cls, value: int) -> int:
        if value < 1:
            raise ValueError("source sync scheduler limits must be positive")
        return value

    @field_validator("SOURCE_SYNC_DAILY_FULL_SCAN_HOUR")
    @classmethod
    def validate_source_sync_daily_full_scan_hour(cls, value: int) -> int:
        if not 0 <= value <= 23:
            raise ValueError("source sync daily full scan hour must be between 0 and 23")
        return value

    @field_validator("SOURCE_SYNC_FULL_SCAN_PRIORITY", "SOURCE_SYNC_INCREMENTAL_PRIORITY")
    @classmethod
    def validate_source_sync_priorities(cls, value: int) -> int:
        if value < 0:
            raise ValueError("source sync priority must be non-negative")
        return value

    @field_validator("SOURCE_SYNC_DAILY_FULL_SCAN_TIMEZONE")
    @classmethod
    def validate_source_sync_daily_full_scan_timezone(cls, value: str) -> str:
        try:
            ZoneInfo(value)
        except ZoneInfoNotFoundError as exc:
            raise ValueError("source sync daily full scan timezone must be an IANA timezone") from exc
        return value

    @property
    def inventory_tenant_allowlist(self) -> frozenset[str]:
        return frozenset(value.strip() for value in self.INVENTORY_TENANT_ALLOWLIST.split(",") if value.strip())

    @property
    def inventory_ai_allowed_models(self) -> tuple[str, ...]:
        return tuple(dict.fromkeys(
            value.strip()
            for value in self.INVENTORY_AI_ALLOWED_MODELS.split(",")
            if value.strip()
        ))

    @property
    def cors_allowed_origins(self) -> tuple[str, ...]:
        return tuple(
            value.strip().rstrip("/")
            for value in self.CORS_ALLOWED_ORIGINS.split(",")
            if value.strip()
        )

    @property
    def trusted_hosts(self) -> tuple[str, ...]:
        return tuple(
            value.strip() for value in self.TRUSTED_HOSTS.split(",") if value.strip()
        )

    @property
    def proxy_trusted_ips(self) -> tuple[str, ...]:
        return tuple(
            value.strip() for value in self.PROXY_TRUSTED_IPS.split(",") if value.strip()
        )

    @property
    def gemini_allowed_models(self) -> tuple[str, ...]:
        return tuple(
            value.strip()
            for value in self.GEMINI_ALLOWED_MODELS.split(",")
            if value.strip()
        )

    @property
    def gemini_model_pool(self) -> tuple[str, ...]:
        pool = tuple(dict.fromkeys(
            value.strip()
            for value in self.GEMINI_MODEL_POOL.split(",")
            if value.strip()
        ))
        return pool or (self.GEMINI_MODEL,)

    @property
    def inventory_gemini_api_key(self) -> str | None:
        """Inventory-only emergency fallback; never inherits GEMINI_API_KEY."""
        return self.INVENTORY_GEMINI_API_KEY or self.INVENTORY_AI_GEMINI_API_KEY

    @property
    def gemini_model_limits(self) -> dict[str, GeminiModelLimit]:
        defaults = {
            "gemini-3.5-flash-lite": GeminiModelLimit(rpm=12, tpm=200000, rpd=400),
            "gemini-3.1-flash-lite": GeminiModelLimit(rpm=12, tpm=200000, rpd=400),
            "gemini-3.6-flash": GeminiModelLimit(rpm=4, tpm=200000, rpd=16),
            "gemini-3.7-flash": GeminiModelLimit(rpm=5, tpm=250000, rpd=20),
            "gemini-2.5-flash-lite": GeminiModelLimit(rpm=8, tpm=200000, rpd=16),
            "gemini-2.5-flash": GeminiModelLimit(rpm=4, tpm=200000, rpd=16),
        }
        configured: dict[str, GeminiModelLimit] = {}
        if self.GEMINI_MODEL_LIMITS.strip():
            try:
                raw = json.loads(self.GEMINI_MODEL_LIMITS)
            except json.JSONDecodeError as exc:
                raise ValueError("GEMINI_MODEL_LIMITS must be a JSON object") from exc
            if not isinstance(raw, dict):
                raise ValueError("GEMINI_MODEL_LIMITS must be a JSON object")
            for model, limits in raw.items():
                if (
                    not isinstance(model, str)
                    or model != model.strip()
                    or any(character.isspace() for character in model)
                    or not isinstance(limits, dict)
                ):
                    raise ValueError(
                        "GEMINI_MODEL_LIMITS model keys must not contain whitespace"
                    )
                rpm, tpm, rpd = limits.get("rpm"), limits.get("tpm"), limits.get("rpd")
                if any(type(value) is not int or value < 1 for value in (rpm, tpm, rpd)):
                    raise ValueError(
                        "GEMINI_MODEL_LIMITS rpm, tpm and rpd must be positive integers"
                    )
                configured[model] = GeminiModelLimit(rpm=rpm, tpm=tpm, rpd=rpd)

        unknown_configured_models = sorted(
            set(configured) - set(self.gemini_model_pool)
        )
        if unknown_configured_models:
            raise ValueError(
                "GEMINI_MODEL_LIMITS defines models outside GEMINI_MODEL_POOL: "
                + ", ".join(unknown_configured_models)
            )

        limits_by_model: dict[str, GeminiModelLimit] = {}
        for model in self.gemini_model_pool:
            limit = configured.get(model, defaults.get(model))
            if limit is None:
                raise ValueError(
                    "GEMINI_MODEL_LIMITS must define rpm, tpm and rpd for every model in GEMINI_MODEL_POOL"
                )
            limits_by_model[model] = limit
        return limits_by_model

    @property
    def gemini_project_daily_request_limit(self) -> int:
        configured = self.GEMINI_PROJECT_DAILY_REQUEST_LIMIT
        if configured is not None:
            if configured < 1:
                raise ValueError("GEMINI_PROJECT_DAILY_REQUEST_LIMIT must be positive")
            return configured
        return sum(limit.rpd for limit in self.gemini_model_limits.values())

    @property
    def video_gemini_model_pool(self) -> tuple[str, ...]:
        configured = self.VIDEO_GEMINI_MODEL_POOL.strip()
        if not configured:
            return self.gemini_model_pool
        return tuple(dict.fromkeys(
            value.strip() for value in configured.split(",") if value.strip()
        ))

    @property
    def video_gemini_model_limits(self) -> dict[str, GeminiModelLimit]:
        if not self.VIDEO_GEMINI_MODEL_LIMITS.strip() and not self.VIDEO_GEMINI_MODEL_POOL.strip():
            return self.gemini_model_limits
        try:
            raw = json.loads(self.VIDEO_GEMINI_MODEL_LIMITS)
        except json.JSONDecodeError as exc:
            raise ValueError("VIDEO_GEMINI_MODEL_LIMITS must be a JSON object") from exc
        if not isinstance(raw, dict):
            raise ValueError("VIDEO_GEMINI_MODEL_LIMITS must be a JSON object")
        pool = self.video_gemini_model_pool
        if set(raw) != set(pool):
            raise ValueError("VIDEO_GEMINI_MODEL_LIMITS must define rpm, tpm and rpd for every VIDEO_GEMINI_MODEL_POOL model")
        limits: dict[str, GeminiModelLimit] = {}
        for model in pool:
            values = raw.get(model)
            if not isinstance(values, dict):
                raise ValueError("VIDEO_GEMINI_MODEL_LIMITS entries must be objects")
            rpm, tpm, rpd = values.get("rpm"), values.get("tpm"), values.get("rpd")
            if any(type(value) is not int or value < 1 for value in (rpm, tpm, rpd)):
                raise ValueError("VIDEO_GEMINI_MODEL_LIMITS rpm, tpm and rpd must be positive integers")
            limits[model] = GeminiModelLimit(rpm=rpm, tpm=tpm, rpd=rpd)
        return limits

    @property
    def video_gemini_project_daily_request_limit(self) -> int:
        configured = self.VIDEO_GEMINI_PROJECT_DAILY_REQUEST_LIMIT
        if configured is not None:
            if configured < 1:
                raise ValueError("VIDEO_GEMINI_PROJECT_DAILY_REQUEST_LIMIT must be positive")
            return configured
        return sum(limit.rpd for limit in self.video_gemini_model_limits.values())
    @property
    def ai_model_rpm_limits(self) -> dict[tuple[str, str], int]:
        """Configured per-provider/model RPM values.

        AI_MODEL_RPM_LIMITS is JSON: {"gemini":{"gemini-2.5-flash":5},
        "openai":{"gpt-4.1-mini":3}}. Gemini model-pool defaults remain an
        while models without an explicit shared limit remain unlimited.
        """
        values: dict[tuple[str, str], int] = {}
        if self.AI_MODEL_RPM_GEMINI_2_5_FLASH is not None:
            if self.AI_MODEL_RPM_GEMINI_2_5_FLASH < 1:
                raise ValueError("AI_MODEL_RPM_GEMINI_2_5_FLASH must be positive")
            values[("gemini", "gemini-2.5-flash")] = self.AI_MODEL_RPM_GEMINI_2_5_FLASH
        if self.AI_MODEL_RPM_GPT_4_1_MINI is not None:
            if self.AI_MODEL_RPM_GPT_4_1_MINI < 1:
                raise ValueError("AI_MODEL_RPM_GPT_4_1_MINI must be positive")
            values[("openai", "gpt-4.1-mini")] = self.AI_MODEL_RPM_GPT_4_1_MINI
        if not self.AI_MODEL_RPM_LIMITS.strip():
            return values
        try:
            raw = json.loads(self.AI_MODEL_RPM_LIMITS)
        except json.JSONDecodeError as exc:
            raise ValueError("AI_MODEL_RPM_LIMITS must be a JSON object") from exc
        if not isinstance(raw, dict):
            raise ValueError("AI_MODEL_RPM_LIMITS must be a JSON object")
        for provider, models in raw.items():
            if not isinstance(provider, str) or not isinstance(models, dict):
                raise ValueError("AI_MODEL_RPM_LIMITS must contain provider model objects")
            for model, rpm in models.items():
                if (
                    not isinstance(model, str)
                    or model != model.strip()
                    or any(character.isspace() for character in model)
                    or type(rpm) is not int
                    or rpm < 1
                ):
                    raise ValueError(
                        "AI_MODEL_RPM_LIMITS model keys must be whitespace-free positive integer entries"
                    )
                normalized_provider = provider.strip().lower()
                if normalized_provider == "gemini" and model not in self.gemini_model_pool:
                    raise ValueError(
                        "AI_MODEL_RPM_LIMITS Gemini models must exist in GEMINI_MODEL_POOL: "
                        + model
                    )
                values[(normalized_provider, model)] = rpm
        return values

    def ai_model_rpm(self, provider: str, model: str) -> int | None:
        return self.ai_model_rpm_limits.get((provider.strip().lower(), model.strip()))

    @property
    def openai_allowed_models(self) -> tuple[str, ...]:
        return tuple(
            value.strip()
            for value in self.OPENAI_ALLOWED_MODELS.split(",")
            if value.strip()
        )

    @property
    def elasticsearch_readiness_required(self) -> bool:
        return any(
            (
                self.ELASTICSEARCH_V2_ENABLED,
                self.SEARCH_V3_ENABLED,
                self.ELASTICSEARCH_INDEX_LIFECYCLE_ENABLED,
                self.SEARCH_SHADOW_COMPARISON_ENABLED,
            )
        )

    @property
    def is_production(self) -> bool:
        return self.APP_ENV.strip().lower() in {"production", "prod"}

    @property
    def auth_allowed_email_domains(self) -> tuple[str, ...]:
        return tuple(
            value.strip().casefold()
            for value in self.AUTH_ALLOWED_EMAIL_DOMAINS.split(",")
            if value.strip()
        )

    @property
    def legacy_actor_session_compatibility_enabled(self) -> bool:
        value = self.AUTH_LEGACY_ACTOR_SESSION_COMPAT_UNTIL.strip()
        if not value:
            return False
        deadline = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return datetime.now(timezone.utc) < deadline

    @field_validator("DATABASE_URL", mode="before")
    @classmethod
    def normalize_database_url(cls, value: Any) -> str | None:
        if value is None:
            return None
        normalized = str(value).strip()
        return normalized or None

    @field_validator(
        "OPENAI_API_KEY",
        "OPENAI_BASE_URL",
        "OPENAI_ORGANIZATION",
        "OPENAI_PROJECT",
        mode="before",
    )
    @classmethod
    def normalize_optional_openai_setting(cls, value: Any) -> str | None:
        if value is None:
            return None
        normalized = str(value).strip()
        return normalized or None

    @field_validator("OPENAI_DEFAULT_MODEL", "OPENAI_IMAGE_DETAIL")
    @classmethod
    def normalize_openai_setting(cls, value: str) -> str:
        return value.strip()

    @field_validator("RRUGC_IMAGE_GENERATION_PROVIDER")
    @classmethod
    def validate_rrugc_image_generation_provider(cls, value: str) -> str:
        normalized = value.strip().lower()
        if normalized not in {"gemini", "codex"}:
            raise ValueError(
                "RRUGC_IMAGE_GENERATION_PROVIDER must be gemini or codex"
            )
        return normalized

    @field_validator("CODEX_IMAGE_SKILL")
    @classmethod
    def validate_codex_image_skill(cls, value: str) -> str:
        normalized = value.strip().lower()
        if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,63}", normalized):
            raise ValueError("CODEX_IMAGE_SKILL is invalid")
        return normalized

    @field_validator("CODEX_IMAGE_BINARY")
    @classmethod
    def validate_codex_image_binary(cls, value: str) -> str:
        normalized = value.strip()
        if not normalized or any(char.isspace() for char in normalized):
            raise ValueError("CODEX_IMAGE_BINARY is invalid")
        return normalized

    @field_validator("CODEX_IMAGE_TIMEOUT_SECONDS")
    @classmethod
    def validate_codex_image_timeout(cls, value: int) -> int:
        if not 30 <= value <= 3600:
            raise ValueError(
                "CODEX_IMAGE_TIMEOUT_SECONDS must be between 30 and 3600"
            )
        return value

    @field_validator("RRUGC_STAGE1_EXPECTED_OUTPUT_COUNT")
    @classmethod
    def validate_stage1_output_count(cls, value: int) -> int:
        if not 1 <= value <= 24:
            raise ValueError("RRUGC_STAGE1_EXPECTED_OUTPUT_COUNT must be between 1 and 24")
        return value

    @field_validator("APP_VERSION", "BUILD_COMMIT")
    @classmethod
    def validate_build_identifier(cls, value: str) -> str:
        normalized = value.strip()
        if not _BUILD_IDENTIFIER_RE.fullmatch(normalized):
            raise ValueError("Build identifiers contain invalid characters")
        return normalized

    @field_validator("AUTH_COOKIE_SAMESITE")
    @classmethod
    def validate_cookie_samesite(cls, value: str) -> str:
        normalized = value.strip().lower()
        if normalized not in {"lax", "strict", "none"}:
            raise ValueError("AUTH_COOKIE_SAMESITE must be lax, strict or none")
        return normalized

    @field_validator("AUTH_SELF_SIGNUP_DEFAULT_ROLE")
    @classmethod
    def validate_self_signup_default_role(cls, value: str) -> str:
        normalized = value.strip().casefold()
        if not _ROLE_KEY_RE.fullmatch(normalized):
            raise ValueError("AUTH_SELF_SIGNUP_DEFAULT_ROLE is invalid")
        if normalized in {"tenant_admin", "platform_admin"}:
            raise ValueError(
                "AUTH_SELF_SIGNUP_DEFAULT_ROLE cannot grant administration"
            )
        return normalized

    @field_validator("WORKER_ROLE")
    @classmethod
    def validate_worker_role(cls, value: str) -> str:
        normalized = value.strip().casefold()
        if normalized not in {
            "all", "image", "video", "video-heavy", "video-delivery", "visual"
        }:
            raise ValueError(
                "WORKER_ROLE must be one of: all, image, video, video-heavy, "
                "video-delivery, visual"
            )
        return normalized

    @field_validator("WORKER_LOG_LEVEL")
    @classmethod
    def validate_worker_log_level(cls, value: str) -> str:
        normalized = value.strip().upper()
        if normalized not in {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}:
            raise ValueError("WORKER_LOG_LEVEL is invalid")
        return normalized

    @property
    def r2_endpoint_url(self) -> str:
        return self.R2_ENDPOINT.strip() or f"https://{self.R2_ACCOUNT_ID}.r2.cloudflarestorage.com"
    @property
    def video_media_base_url(self) -> str:
        return self.R2_VIDEO_MEDIA_BASE_URL.strip().rstrip("/")

    @property
    def video_media_origin_kind(self) -> str:
        hostname = (urlsplit(self.video_media_base_url).hostname or "").casefold()
        if (
            hostname == "r2.dev"
            or hostname.endswith(".r2.dev")
            or hostname == "r2.cloudflarestorage.com"
            or hostname.endswith(".r2.cloudflarestorage.com")
        ):
            return "raw_r2"
        if hostname == "workers.dev":
            return "workers_dev_root"
        if hostname.endswith(".workers.dev"):
            return "workers_dev"
        return "custom"

    @property
    def video_media_origin_approved(self) -> bool:
        kind = self.video_media_origin_kind
        if kind in {"raw_r2", "workers_dev_root"}:
            return False
        if kind == "workers_dev":
            return bool(self.R2_VIDEO_MEDIA_ALLOW_WORKERS_DEV)
        return bool(self.video_media_base_url)

    @property
    def video_delivery_configured(self) -> bool:
        return bool(
            self.video_media_base_url
            and self.R2_VIDEO_MEDIA_SIGNING_SECRET.get_secret_value()
            and self.video_media_origin_approved
        )

    @property
    def video_delivery_canary_tenant_ids(self) -> frozenset[str]:
        return frozenset(
            item.strip()
            for item in self.VIDEO_CDN_DELIVERY_CANARY_TENANT_IDS.split(",")
            if item.strip()
        )

    @property
    def video_delivery_rollout_mode(self) -> str:
        if self.VIDEO_CDN_DELIVERY_GLOBAL_ROLLOUT_ENABLED:
            return "global"
        if self.video_delivery_canary_tenant_ids:
            return "canary"
        return "disabled"

    def video_delivery_tenant_allowed(self, tenant_id: str) -> bool:
        return bool(
            isinstance(tenant_id, str)
            and tenant_id
            and (
                self.VIDEO_CDN_DELIVERY_GLOBAL_ROLLOUT_ENABLED
                or tenant_id in self.video_delivery_canary_tenant_ids
            )
        )

    @field_validator("VIDEO_CDN_DELIVERY_CANARY_TENANT_IDS")
    @classmethod
    def validate_video_delivery_canary_tenant_ids(cls, value: str) -> str:
        items = [item.strip() for item in value.split(",") if item.strip()]
        if len(items) > 100 or len(items) != len(set(items)):
            raise ValueError("VIDEO_CDN_DELIVERY_CANARY_TENANT_IDS is invalid")
        if any(
            not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,254}", item)
            for item in items
        ):
            raise ValueError("VIDEO_CDN_DELIVERY_CANARY_TENANT_IDS is invalid")
        return ",".join(items)

    @model_validator(mode="after")
    def validate_worker_runtime(self) -> "Settings":
        if not 0 < self.R2_VIDEO_CACHE_SOFT_LIMIT_BYTES < self.R2_VIDEO_CACHE_HARD_LIMIT_BYTES < 10_000_000_000:
            raise ValueError("R2 video cache limits are invalid")
        if not 0 < self.R2_VIDEO_CACHE_MAX_OBJECT_BYTES <= self.R2_VIDEO_CACHE_HARD_LIMIT_BYTES:
            raise ValueError("R2_VIDEO_CACHE_MAX_OBJECT_BYTES is invalid")
        if not 0 < self.R2_VIDEO_PLAYBACK_MAX_SOURCE_BYTES <= self.R2_VIDEO_CACHE_MAX_OBJECT_BYTES:
            raise ValueError("R2_VIDEO_PLAYBACK_MAX_SOURCE_BYTES is invalid")
        if not 0 < self.R2_VIDEO_PLAYBACK_MAX_OUTPUT_BYTES <= self.R2_VIDEO_CACHE_HARD_LIMIT_BYTES:
            raise ValueError("R2_VIDEO_PLAYBACK_MAX_OUTPUT_BYTES is invalid")
        if min(
            self.R2_VIDEO_PLAYBACK_PROXY_THRESHOLD_KBPS,
            self.R2_VIDEO_PLAYBACK_MAX_WIDTH,
            self.R2_VIDEO_PLAYBACK_MAX_HEIGHT,
            self.R2_VIDEO_PLAYBACK_VIDEO_BITRATE_KBPS,
            self.R2_VIDEO_PLAYBACK_AUDIO_BITRATE_KBPS,
            self.R2_VIDEO_PLAYBACK_PREPARATION_TIMEOUT_SECONDS,
        ) <= 0:
            raise ValueError("R2 video playback derivative limits must be positive")
        if not (
            1 <= self.R2_VIDEO_PLAYBACK_BACKFILL_BATCH_SIZE
            <= self.R2_VIDEO_PLAYBACK_BACKFILL_MAX_QUEUED_JOBS
            <= 100
        ):
            raise ValueError("R2 video playback backfill queue limits are invalid")
        if self.R2_VIDEO_CACHE_ACCESS_TOUCH_SECONDS <= 0:
            raise ValueError("R2_VIDEO_CACHE_ACCESS_TOUCH_SECONDS must be positive")
        if not 300 <= self.R2_VIDEO_CACHE_PREPARING_STALE_SECONDS <= 7 * 24 * 3600:
            raise ValueError("R2_VIDEO_CACHE_PREPARING_STALE_SECONDS is invalid")
        if not 1 <= self.R2_VIDEO_CACHE_MAX_AGE_DAYS <= 30:
            raise ValueError("R2_VIDEO_CACHE_MAX_AGE_DAYS must be 1..30")
        if not 60 <= self.R2_VIDEO_CACHE_CLEANUP_INTERVAL_SECONDS <= 24 * 3600:
            raise ValueError("R2_VIDEO_CACHE_CLEANUP_INTERVAL_SECONDS is invalid")
        if not 1 <= self.R2_VIDEO_CACHE_CLEANUP_BATCH_SIZE <= self.R2_VIDEO_CACHE_CLEANUP_MAX_ITEMS_PER_RUN <= 1000:
            raise ValueError("R2 video cache cleanup batch limits are invalid")
        if not 0 < self.R2_VIDEO_MEDIA_TICKET_TTL_SECONDS <= 3600:
            raise ValueError("R2_VIDEO_MEDIA_TICKET_TTL_SECONDS must be between 1 and 3600")
        if (
            self.VIDEO_CDN_DELIVERY_GLOBAL_ROLLOUT_ENABLED
            and self.video_delivery_canary_tenant_ids
        ):
            raise ValueError(
                "Global video CDN rollout and canary tenant IDs cannot be configured together"
            )
        if not 1 <= self.VIDEO_CDN_DELIVERY_GUARD_FAILURE_THRESHOLD <= 20:
            raise ValueError("VIDEO_CDN_DELIVERY_GUARD_FAILURE_THRESHOLD is invalid")
        if not 5 <= self.VIDEO_CDN_DELIVERY_GUARD_PROBE_INTERVAL_SECONDS <= 300:
            raise ValueError("VIDEO_CDN_DELIVERY_GUARD_PROBE_INTERVAL_SECONDS is invalid")
        if not 10 <= self.VIDEO_CDN_DELIVERY_GUARD_COOLDOWN_SECONDS <= 3600:
            raise ValueError("VIDEO_CDN_DELIVERY_GUARD_COOLDOWN_SECONDS is invalid")
        if not 0.1 <= self.VIDEO_CDN_DELIVERY_GUARD_TIMEOUT_SECONDS <= 10.0:
            raise ValueError("VIDEO_CDN_DELIVERY_GUARD_TIMEOUT_SECONDS is invalid")
        base = self.R2_VIDEO_MEDIA_BASE_URL
        if base:
            parsed = urlsplit(base)
            try:
                port = parsed.port
            except ValueError as exc:
                raise ValueError("R2_VIDEO_MEDIA_BASE_URL must be an HTTP(S) origin") from exc
            if (
                any(ord(char) <= 32 or ord(char) == 127 for char in base)
                or any(char in base for char in ("\\", "%"))
                or parsed.scheme not in {"http", "https"}
                or not parsed.hostname
                or not re.fullmatch(
                    r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
                    r"(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?)*|::1",
                    parsed.hostname,
                )
                or parsed.username is not None
                or parsed.password is not None
                or parsed.path not in ("", "/")
                or parsed.query or parsed.fragment
                or (port is not None and not 1 <= port <= 65535)
                or (parsed.scheme == "http" and (
                    self.is_production or parsed.hostname not in {"localhost", "127.0.0.1", "::1"}
                ))
            ):
                raise ValueError("R2_VIDEO_MEDIA_BASE_URL must be a safe HTTP(S) origin")
        secret = self.R2_VIDEO_MEDIA_SIGNING_SECRET.get_secret_value()
        if secret and (
            len(secret.encode("utf-8")) < 32
            or len(set(secret)) < 8
            or any(ord(char) <= 32 or ord(char) == 127 for char in secret)
        ):
            raise ValueError("R2_VIDEO_MEDIA_SIGNING_SECRET is invalid")
        if self.R2_VIDEO_CACHE_ENABLED:
            if not all((self.R2_ACCOUNT_ID, self.R2_BUCKET_NAME, self.R2_ACCESS_KEY_ID.get_secret_value(), self.R2_SECRET_ACCESS_KEY.get_secret_value())):
                raise ValueError("R2 video cache configuration is incomplete")
            if not re.fullmatch(r"[a-z0-9][a-z0-9-]*", self.R2_ACCOUNT_ID):
                raise ValueError("R2_ACCOUNT_ID is invalid")
            if not re.fullmatch(r"[a-z0-9][a-z0-9.-]*", self.R2_BUCKET_NAME):
                raise ValueError("R2_BUCKET_NAME is invalid")
            endpoint = urlsplit(self.r2_endpoint_url)
            if (
                endpoint.scheme != "https"
                or endpoint.hostname != f"{self.R2_ACCOUNT_ID}.r2.cloudflarestorage.com"
                or endpoint.port not in (None, 443)
                or endpoint.username or endpoint.password
                or endpoint.path not in ("", "/") or endpoint.query or endpoint.fragment
            ):
                raise ValueError("R2_ENDPOINT must be the account R2 HTTPS origin")
        public_url = urlsplit(self.PUBLIC_APP_URL)
        if (
            public_url.scheme not in {"http", "https"}
            or not public_url.hostname
            or public_url.username
            or public_url.password
            or public_url.query
            or public_url.fragment
        ):
            raise ValueError(
                "PUBLIC_APP_URL must be an absolute HTTP(S) URL without credentials"
            )
        origins = self.cors_allowed_origins
        for origin in origins:
            parsed = urlsplit(origin)
            if (
                "*" in origin
                or parsed.scheme not in {"http", "https"}
                or not parsed.hostname
                or parsed.username
                or parsed.password
                or parsed.path not in {"", "/"}
                or parsed.query
                or parsed.fragment
            ):
                raise ValueError(
                    "CORS_ALLOWED_ORIGINS must contain comma-separated HTTP(S) origins"
                )
        proxy_ips = self.proxy_trusted_ips
        if self.PROXY_HEADERS_ENABLED and not proxy_ips:
            raise ValueError("PROXY_TRUSTED_IPS is required when proxy headers are enabled")
        for value in proxy_ips:
            if value == "*":
                raise ValueError("Wildcard proxy trust is not allowed")
            try:
                network = ipaddress.ip_network(value, strict=False)
            except ValueError as exc:
                raise ValueError("PROXY_TRUSTED_IPS must contain IPs or CIDRs") from exc
            if network.prefixlen == 0:
                raise ValueError("Trusting every proxy address is not allowed")
        if not 0 < self.HEALTHCHECK_TIMEOUT_SECONDS <= 30:
            raise ValueError("HEALTHCHECK_TIMEOUT_SECONDS must be between 0 and 30")
        hosts = self.trusted_hosts
        if not hosts:
            raise ValueError("TRUSTED_HOSTS must contain at least one hostname")
        if any(
            "://" in host
            or "/" in host
            or ":" in host
            or any(char.isspace() for char in host)
            for host in hosts
        ):
            raise ValueError("TRUSTED_HOSTS must contain hostnames, not URLs")
        if self.is_production:
            if (
                public_url.scheme != "https"
                or public_url.hostname in {"localhost", "127.0.0.1", "::1"}
            ):
                raise ValueError(
                    "PUBLIC_APP_URL must use a non-local HTTPS URL in production"
                )
            if self.API_DOCS_ENABLED:
                raise ValueError("API_DOCS_ENABLED must be false in production")
            if not hosts or any(
                host == "*" or "localhost" in host or host.startswith("127.")
                for host in hosts
            ):
                raise ValueError(
                    "TRUSTED_HOSTS must be explicit non-local hosts in production"
                )
            if origins:
                public_origin = (
                    f"{public_url.scheme}://{public_url.netloc}".rstrip("/")
                )
                if public_origin not in origins:
                    raise ValueError(
                        "CORS_ALLOWED_ORIGINS must include PUBLIC_APP_URL origin "
                        "in production"
                    )
                if any(
                    urlsplit(origin).scheme != "https"
                    or urlsplit(origin).hostname
                    in {"localhost", "127.0.0.1", "::1"}
                    for origin in origins
                ):
                    raise ValueError(
                        "Production CORS origins must use non-local HTTPS URLs"
                    )
            if not self.DATABASE_URL:
                raise ValueError("DATABASE_URL is required in production")
            if self.DATABASE_URL.lower().startswith("sqlite"):
                raise ValueError("SQLite is not supported in production")
            if self.DEVELOPMENT_PERSONAL_TENANT_ENABLED:
                raise ValueError("DEVELOPMENT_PERSONAL_TENANT_ENABLED is forbidden in production")
            if (
                self.AUTH_PROCESSING_ADMIN_ALLOWLIST_COMPAT_ENABLED
                or self.PROCESSING_POLICY_ADMIN_IDS.strip()
            ):
                raise ValueError("legacy processing admin allowlist is forbidden in production")
            if self.AUTH_SELF_SIGNUP_ENABLED and not self.AUTH_DEFAULT_TENANT_ID.strip():
                raise ValueError("AUTH_DEFAULT_TENANT_ID is required for production self-signup")
        domains = self.auth_allowed_email_domains
        if any(
            "@" in domain
            or "." not in domain
            or any(character.isspace() for character in domain)
            for domain in domains
        ):
            raise ValueError("AUTH_ALLOWED_EMAIL_DOMAINS contains an invalid domain")
        legacy_deadline = self.AUTH_LEGACY_ACTOR_SESSION_COMPAT_UNTIL.strip()
        if legacy_deadline:
            try:
                parsed_deadline = datetime.fromisoformat(legacy_deadline.replace("Z", "+00:00"))
            except ValueError as exc:
                raise ValueError("AUTH_LEGACY_ACTOR_SESSION_COMPAT_UNTIL must be ISO-8601") from exc
            if parsed_deadline.tzinfo is None:
                raise ValueError("AUTH_LEGACY_ACTOR_SESSION_COMPAT_UNTIL must include a timezone")
        if min(
            self.DATABASE_POOL_SIZE,
            self.DATABASE_POOL_TIMEOUT_SECONDS,
            self.DATABASE_POOL_RECYCLE_SECONDS,
            self.DATABASE_CONNECT_TIMEOUT_SECONDS,
        ) <= 0:
            raise ValueError("Database pool and timeout settings must be positive")
        if self.DATABASE_MAX_OVERFLOW < 0:
            raise ValueError("DATABASE_MAX_OVERFLOW cannot be negative")
        if self.DATABASE_BACKUP_MIN_FREE_BYTES <= 0:
            raise ValueError("DATABASE_BACKUP_MIN_FREE_BYTES must be positive")
        if self.DATABASE_BACKUP_RETENTION_DAYS <= 0:
            raise ValueError("DATABASE_BACKUP_RETENTION_DAYS must be positive")
        if self.DATABASE_BACKUP_MAX_FILES <= 0:
            raise ValueError("DATABASE_BACKUP_MAX_FILES must be positive")
        if not Path(self.DATABASE_BACKUP_STAGING_DIRECTORY).is_absolute():
            raise ValueError("DATABASE_BACKUP_STAGING_DIRECTORY must be absolute")
        if self.DATABASE_BACKUP_ENABLED and not self.DATABASE_BACKUP_DRIVE_FOLDER_ID.strip():
            raise ValueError("DATABASE_BACKUP_DRIVE_FOLDER_ID is required when database backup is enabled")
        if self.PERSISTENT_AUTH_ENABLED:
            import base64
            versions = set()
            for item in self.OAUTH_TOKEN_ENCRYPTION_KEYS.split(","):
                if not item.strip() or ":" not in item:
                    raise ValueError("OAUTH_TOKEN_ENCRYPTION_KEYS must contain versioned keys")
                version, encoded = item.strip().split(":", 1)
                try:
                    decoded = base64.urlsafe_b64decode(encoded + "=" * (-len(encoded) % 4))
                except Exception as exc:
                    raise ValueError("OAUTH_TOKEN_ENCRYPTION_KEYS is invalid") from exc
                if not version or version in versions or len(decoded) != 32:
                    raise ValueError("OAuth keys require unique versions and 32-byte values")
                versions.add(version)
            if self.OAUTH_ACTIVE_KEY_VERSION not in versions:
                raise ValueError("OAUTH_ACTIVE_KEY_VERSION is unavailable")
            if self.APP_ENV.lower() in {"production", "prod"} and not self.AUTH_COOKIE_SECURE:
                raise ValueError("AUTH_COOKIE_SECURE must be true in production")
            if self.AUTH_COOKIE_SAMESITE == "none" and not self.AUTH_COOKIE_SECURE:
                raise ValueError("SameSite=None requires secure cookies")
        if self.EXTERNAL_INGESTION_API_ENABLED:
            import base64
            versions = set()
            for item in self.SENSITIVE_URL_ENCRYPTION_KEYS.split(","):
                if not item.strip() or ":" not in item:
                    raise ValueError("SENSITIVE_URL_ENCRYPTION_KEYS must contain versioned keys")
                version, encoded = item.strip().split(":", 1)
                try:
                    decoded = base64.urlsafe_b64decode(encoded + "=" * (-len(encoded) % 4))
                except Exception as exc:
                    raise ValueError("SENSITIVE_URL_ENCRYPTION_KEYS is invalid") from exc
                if not version or version in versions or len(decoded) != 32:
                    raise ValueError("Sensitive URL keys require unique versions and 32-byte values")
                versions.add(version)
            if self.SENSITIVE_URL_ACTIVE_KEY_VERSION not in versions:
                raise ValueError("SENSITIVE_URL_ACTIVE_KEY_VERSION is unavailable")
        retention_values = (
            self.RETENTION_INGESTION_URL_HOURS,
            self.RETENTION_COMPLETED_INGESTION_DAYS,
            self.RETENTION_RAW_AI_RESPONSE_DAYS,
            self.RETENTION_COMPLETED_JOB_DAYS,
            self.RETENTION_DEAD_LETTER_DAYS,
            self.RETENTION_RATE_LIMIT_HOURS,
            self.RETENTION_OUTBOX_DAYS,
            self.RETENTION_TEMP_EXPORT_DAYS,
            self.RETENTION_SOURCE_SYNC_RUN_DAYS,
            self.RETENTION_CLEANUP_BATCH_SIZE,
            self.RETENTION_CLEANUP_MAX_ROWS,
            self.RETENTION_CLEANUP_INTERVAL_SECONDS,
            self.RETENTION_CLEANUP_MIN_FREE_BYTES,
            self.RETENTION_CLEANUP_BACKUP_MAX_AGE_HOURS,
        )
        if min(retention_values) <= 0:
            raise ValueError("Retention settings must be positive")
        if self.RETENTION_CLEANUP_BATCH_SIZE > self.RETENTION_CLEANUP_MAX_ROWS:
            raise ValueError("RETENTION_CLEANUP_BATCH_SIZE cannot exceed RETENTION_CLEANUP_MAX_ROWS")
        if min(self.MANAGED_STORAGE_COMPLETED_RETENTION_HOURS, self.MANAGED_STORAGE_FAILED_RETENTION_HOURS) < 0:
            raise ValueError("Managed storage retention hours cannot be negative")
        if min(self.MANAGED_STORAGE_CLEANUP_INTERVAL_SECONDS, self.MANAGED_STORAGE_CLEANUP_BATCH_SIZE, self.MANAGED_STORAGE_CLEANUP_MAX_ITEMS_PER_RUN) <= 0:
            raise ValueError("Managed storage cleanup limits must be positive")
        if self.MANAGED_STORAGE_CLEANUP_INTERVAL_SECONDS < 60:
            raise ValueError("MANAGED_STORAGE_CLEANUP_INTERVAL_SECONDS must be at least 60")
        if self.MANAGED_STORAGE_CLEANUP_BATCH_SIZE > self.MANAGED_STORAGE_CLEANUP_MAX_ITEMS_PER_RUN:
            raise ValueError("MANAGED_STORAGE_CLEANUP_BATCH_SIZE cannot exceed MANAGED_STORAGE_CLEANUP_MAX_ITEMS_PER_RUN")
        if self.MANAGED_STORAGE_STAGING_MAX_BYTES < 0:
            raise ValueError("MANAGED_STORAGE_STAGING_MAX_BYTES cannot be negative")
        if not (0 <= self.MANAGED_STORAGE_CLEANUP_PEAK_START_HOUR <= 23 and 0 <= self.MANAGED_STORAGE_CLEANUP_PEAK_END_HOUR <= 23):
            raise ValueError("Managed storage cleanup peak hours must be between 0 and 23")
        if min(self.MANAGED_STORAGE_CLEANUP_PEAK_INTERVAL_SECONDS, self.MANAGED_STORAGE_CLEANUP_PEAK_BATCH_SIZE, self.MANAGED_STORAGE_CLEANUP_OFFPEAK_BATCH_SIZE) <= 0:
            raise ValueError("Managed storage cleanup adaptive limits must be positive")
        if not 1 <= self.MANAGED_STORAGE_CLEANUP_PRESSURE_PERCENT <= self.MANAGED_STORAGE_CLEANUP_CRITICAL_PERCENT <= 100:
            raise ValueError("Managed storage cleanup pressure percentages must be ordered between 1 and 100")
        rrugc_delivery_values = (
            self.RRUGC_DELIVERY_MAINTENANCE_INTERVAL_SECONDS,
            self.RRUGC_DELIVERY_MAINTENANCE_MAX_PACKAGES_PER_RUN,
            self.RRUGC_DELIVERY_AUTO_RETRY_MAX_ATTEMPTS,
            self.RRUGC_DELIVERY_AUTO_RETRY_BASE_SECONDS,
            self.RRUGC_DELIVERY_AUTO_RETRY_MAX_SECONDS,
        )
        if min(rrugc_delivery_values) <= 0:
            raise ValueError("RRUGC delivery automation limits must be positive")
        if self.RRUGC_SOURCE_AUTO_SYNC_INTERVAL_SECONDS < 60:
            raise ValueError("RRUGC_SOURCE_AUTO_SYNC_INTERVAL_SECONDS must be at least 60")
        if self.RRUGC_DELIVERY_MAINTENANCE_INTERVAL_SECONDS < 60:
            raise ValueError("RRUGC_DELIVERY_MAINTENANCE_INTERVAL_SECONDS must be at least 60")
        if self.RRUGC_DELIVERY_AUTO_RETRY_BASE_SECONDS > self.RRUGC_DELIVERY_AUTO_RETRY_MAX_SECONDS:
            raise ValueError("RRUGC delivery retry base cannot exceed retry maximum")
        if not 0 < self.SEARCH_SUGGESTIONS_REQUEST_TIMEOUT_SECONDS <= 5:
            raise ValueError("SEARCH_SUGGESTIONS_REQUEST_TIMEOUT_SECONDS must be between 0 and 5")
        if not 0 < self.SEARCH_SUGGESTIONS_QUERY_TIMEOUT_MS <= 5000:
            raise ValueError("SEARCH_SUGGESTIONS_QUERY_TIMEOUT_MS must be between 0 and 5000")
        if self.SEARCH_SUGGESTIONS_CACHE_TTL_SECONDS < 1:
            raise ValueError("SEARCH_SUGGESTIONS_CACHE_TTL_SECONDS must be positive")
        if self.SEARCH_SUGGESTIONS_CACHE_MAX_ENTRIES < 1:
            raise ValueError("SEARCH_SUGGESTIONS_CACHE_MAX_ENTRIES must be positive")
        if not 0 <= self.SEARCH_SHADOW_DEFAULT_SAMPLE_PERCENTAGE <= 100:
            raise ValueError("SEARCH_SHADOW_DEFAULT_SAMPLE_PERCENTAGE must be between 0 and 100")
        if not 0 < self.SEARCH_SHADOW_DEFAULT_TIMEOUT_MS <= self.SEARCH_SHADOW_MAX_TIMEOUT_MS:
            raise ValueError("Search shadow timeout must be positive and within its maximum")
        if self.SEARCH_SHADOW_SHUTDOWN_TIMEOUT_MS <= 0:
            raise ValueError("Search shadow shutdown timeout must be positive")
        if min(
            self.SEARCH_SHADOW_OBSERVATION_RETENTION_DAYS,
            self.ELASTICSEARCH_INDEX_MIN_RETIREMENT_AGE_HOURS,
            self.ELASTICSEARCH_INDEX_MIN_PREVIOUS_VERSIONS,
        ) <= 0:
            raise ValueError("Search shadow retention and index lifecycle settings must be positive")
        if min(self.AUTH_SESSION_TTL_SECONDS, self.AUTH_STATE_TTL_SECONDS, self.AUTH_REFRESH_LEASE_SECONDS) <= 0:
            raise ValueError("Authentication TTL and lease settings must be positive")
        if not self.AUTH_COOKIE_PATH.startswith("/"):
            raise ValueError("AUTH_COOKIE_PATH must be absolute")
        if self.WORKER_LEASE_SECONDS <= 0:
            raise ValueError("WORKER_LEASE_SECONDS must be positive")
        if not 0 < self.WORKER_HEARTBEAT_SECONDS < self.WORKER_LEASE_SECONDS:
            raise ValueError(
                "WORKER_HEARTBEAT_SECONDS must be positive and shorter than the lease"
            )
        if self.WORKER_IDLE_POLL_SECONDS <= 0:
            raise ValueError("WORKER_IDLE_POLL_SECONDS must be positive")
        if not 0 < self.WORKER_NOTIFY_INTERACTIVE_MAX_IDLE_SECONDS <= 14:
            raise ValueError("WORKER_NOTIFY_INTERACTIVE_MAX_IDLE_SECONDS must be in (0, 14]")
        if not 0 < self.WORKER_NOTIFY_DEDICATED_MAX_IDLE_SECONDS <= 60:
            raise ValueError("WORKER_NOTIFY_DEDICATED_MAX_IDLE_SECONDS must be in (0, 60]")
        if self.WORKER_DRAIN_TIMEOUT_SECONDS < 0:
            raise ValueError("WORKER_DRAIN_TIMEOUT_SECONDS cannot be negative")
        if self.WORKER_SOURCE_DOWNLOAD_FAIRNESS_EVERY < 1:
            raise ValueError("WORKER_SOURCE_DOWNLOAD_FAIRNESS_EVERY must be positive")
        if self.PIPELINE_DOWNLOAD_TIMEOUT_SECONDS <= 0:
            raise ValueError("PIPELINE_DOWNLOAD_TIMEOUT_SECONDS must be positive")
        if not 1 <= self.WORKER_HEALTH_PORT <= 65535:
            raise ValueError("WORKER_HEALTH_PORT must be between 1 and 65535")
        if self.INVENTORY_WORKER_ENABLED and not self.INVENTORY_AUTOMATION_ENABLED:
            raise ValueError(
                "INVENTORY_AUTOMATION_ENABLED is required when the Inventory worker is enabled"
            )
        if self.INVENTORY_DRIVE_POLLER_ENABLED and not (
            self.INVENTORY_AUTOMATION_ENABLED and self.INVENTORY_WORKER_ENABLED
        ):
            raise ValueError(
                "Inventory automation and worker flags are required when the Drive poller is enabled"
            )
        if self.INVENTORY_DAILY_SCHEDULER_ENABLED and not self.INVENTORY_AUTOMATION_ENABLED:
            raise ValueError("INVENTORY_AUTOMATION_ENABLED is required when the Inventory daily scheduler is enabled")
        inventory_runtime_enabled = any((
            self.INVENTORY_AUTOMATION_ENABLED,
            self.INVENTORY_WORKER_ENABLED,
            self.INVENTORY_DRIVE_POLLER_ENABLED,
            self.INVENTORY_DAILY_SCHEDULER_ENABLED,
            self.INVENTORY_AI_ENABLED,
        ))
        if inventory_runtime_enabled and not self.inventory_tenant_allowlist:
            raise ValueError("INVENTORY_TENANT_ALLOWLIST is required whenever Inventory runtime is enabled")
        # Inventory AI may instead resolve a tenant-scoped encrypted credential at execution time.
        if not self.INVENTORY_AI_PROJECT_QUOTA_SCOPE.strip():
            raise ValueError("INVENTORY_AI_PROJECT_QUOTA_SCOPE is required")
        if self.INVENTORY_DAILY_SCHEDULER_POLL_SECONDS <= 0:
            raise ValueError("INVENTORY_DAILY_SCHEDULER_POLL_SECONDS must be positive")
        if self.INVENTORY_DOWNLOAD_MAX_BYTES <= 0:
            raise ValueError("INVENTORY_DOWNLOAD_MAX_BYTES must be positive")
        if self.INVENTORY_PREPARE_MAX_SOURCE_BYTES <= 0:
            raise ValueError("INVENTORY_PREPARE_MAX_SOURCE_BYTES must be positive")
        if min(self.INVENTORY_PREPARE_MAX_SOURCE_WIDTH, self.INVENTORY_PREPARE_MAX_SOURCE_HEIGHT) <= 0:
            raise ValueError("Inventory preparation source dimensions must be positive")
        if self.INVENTORY_PREPARE_MAX_DECODE_PIXELS <= 0:
            raise ValueError("INVENTORY_PREPARE_MAX_DECODE_PIXELS must be positive")
        if self.INVENTORY_PREPARE_MAX_OUTPUT_BYTES <= 0:
            raise ValueError("INVENTORY_PREPARE_MAX_OUTPUT_BYTES must be positive")
        if min(self.INVENTORY_PREPARE_MAX_WIDTH, self.INVENTORY_PREPARE_MAX_HEIGHT) <= 0:
            raise ValueError("Inventory preparation output dimensions must be positive")
        if not 1 <= self.INVENTORY_PREPARE_JPEG_QUALITY <= 95:
            raise ValueError("INVENTORY_PREPARE_JPEG_QUALITY must be between 1 and 95")
        if not self.INVENTORY_SOURCE_STORAGE_ROOT.strip():
            raise ValueError("INVENTORY_SOURCE_STORAGE_ROOT is required")
        if self.INVENTORY_WORKER_CONCURRENCY <= 0:
            raise ValueError("INVENTORY_WORKER_CONCURRENCY must be positive")
        if self.INVENTORY_WORKER_LEASE_SECONDS <= 0:
            raise ValueError("INVENTORY_WORKER_LEASE_SECONDS must be positive")
        if not (
            0
            < self.INVENTORY_WORKER_HEARTBEAT_SECONDS
            < self.INVENTORY_WORKER_LEASE_SECONDS
        ):
            raise ValueError(
                "INVENTORY_WORKER_HEARTBEAT_SECONDS must be positive and shorter than the lease"
            )
        if self.INVENTORY_WORKER_IDLE_POLL_SECONDS <= 0:
            raise ValueError("INVENTORY_WORKER_IDLE_POLL_SECONDS must be positive")
        if self.INVENTORY_WORKER_DRAIN_TIMEOUT_SECONDS < 0:
            raise ValueError("INVENTORY_WORKER_DRAIN_TIMEOUT_SECONDS cannot be negative")
        if not 1 <= self.INVENTORY_WORKER_HEALTH_PORT <= 65535:
            raise ValueError("INVENTORY_WORKER_HEALTH_PORT must be between 1 and 65535")
        if self.GEMINI_TIMEOUT_SECONDS <= 0:
            raise ValueError("GEMINI_TIMEOUT_SECONDS must be positive")
        if self.GEMINI_MODEL_COOLDOWN_SECONDS < 0:
            raise ValueError("GEMINI_MODEL_COOLDOWN_SECONDS cannot be negative")
        if self.VIDEO_PROXY_PREPARATION_TIMEOUT_SECONDS <= 0:
            raise ValueError("VIDEO_PROXY_PREPARATION_TIMEOUT_SECONDS must be positive")
        if self.VIDEO_PROXY_SOURCE_DOWNLOAD_ATTEMPTS <= 0:
            raise ValueError("VIDEO_PROXY_SOURCE_DOWNLOAD_ATTEMPTS must be positive")
        if self.VIDEO_PROXY_HOST_SOURCE_CEILING_BYTES <= 0:
            raise ValueError("VIDEO_PROXY_HOST_SOURCE_CEILING_BYTES must be positive")
        if self.VIDEO_PROXY_MIN_FREE_DISK_BYTES < 0:
            raise ValueError("VIDEO_PROXY_MIN_FREE_DISK_BYTES cannot be negative")
        if self.VIDEO_GEMINI_FILE_PROCESSING_TIMEOUT_SECONDS <= 0:
            raise ValueError("VIDEO_GEMINI_FILE_PROCESSING_TIMEOUT_SECONDS must be positive")
        if not 0 < self.VIDEO_AI_TOKEN_SAFETY_RATIO <= 1 or not 0 < self.VIDEO_AI_DAILY_BUDGET_RATIO <= 1:
            raise ValueError("VIDEO AI safety ratios must be between 0 and 1")
        if any(not isinstance(value, str) or not value.strip() for value in (self.VIDEO_AI_PROMPT_VERSION, self.VIDEO_AI_ANALYSIS_VERSION)):
            raise ValueError("VIDEO AI versions must be non-empty strings")
        if self.AI_JOB_MIN_INTERVAL_SECONDS < 10:
            raise ValueError("AI_JOB_MIN_INTERVAL_SECONDS must be at least 10 seconds")
        if self.RRUGC_GEMINI_MIN_INTERVAL_SECONDS <= 0:
            raise ValueError("RRUGC_GEMINI_MIN_INTERVAL_SECONDS must be positive")
        if not 1 <= self.RRUGC_GEMINI_MAX_CONCURRENCY <= 8:
            raise ValueError("RRUGC_GEMINI_MAX_CONCURRENCY must be between 1 and 8")
        if self.RRUGC_GEMINI_DRAIN_BACKLOG_THRESHOLD < 1:
            raise ValueError("RRUGC_GEMINI_DRAIN_BACKLOG_THRESHOLD must be positive")
        if self.RRUGC_GEMINI_DRAIN_MIN_CREDENTIALS < 1:
            raise ValueError("RRUGC_GEMINI_DRAIN_MIN_CREDENTIALS must be positive")
        if not 0 < self.RRUGC_GEMINI_DRAIN_MIN_INTERVAL_SECONDS <= self.RRUGC_GEMINI_MIN_INTERVAL_SECONDS:
            raise ValueError(
                "RRUGC_GEMINI_DRAIN_MIN_INTERVAL_SECONDS must be positive and "
                "no slower than RRUGC_GEMINI_MIN_INTERVAL_SECONDS"
            )
        if not self.RRUGC_GEMINI_MAX_CONCURRENCY <= self.RRUGC_GEMINI_DRAIN_MAX_CONCURRENCY <= 8:
            raise ValueError(
                "RRUGC_GEMINI_DRAIN_MAX_CONCURRENCY must be between the normal "
                "RRUGC concurrency and 8"
            )
        if self.AI_JOB_RATE_LIMIT_SAFETY_SECONDS < 0:
            raise ValueError("AI_JOB_RATE_LIMIT_SAFETY_SECONDS cannot be negative")
        if self.AI_RATE_LIMIT_429_MAX_RETRIES < 0:
            raise ValueError("AI_RATE_LIMIT_429_MAX_RETRIES cannot be negative")
        if self.AI_RATE_LIMIT_BACKOFF_MAX_SECONDS < 10:
            raise ValueError("AI_RATE_LIMIT_BACKOFF_MAX_SECONDS must be at least 10 seconds")
        # Parse once during startup so malformed per-model limits fail closed.
        _ = self.ai_model_rpm_limits
        if self.JEV_MODE not in {"shadow", "assisted", "active"}:
            raise ValueError("JEV_MODE must be shadow, assisted, or active")
        if self.JEV_TIMEOUT_SECONDS <= 0:
            raise ValueError("JEV_TIMEOUT_SECONDS must be positive")
        if self.JEV_MAX_RETRIES < 0:
            raise ValueError("JEV_MAX_RETRIES cannot be negative")
        if self.JEV_CIRCUIT_FAILURE_THRESHOLD < 1:
            raise ValueError("JEV_CIRCUIT_FAILURE_THRESHOLD must be positive")
        if min(
            self.JEV_CIRCUIT_OPEN_SECONDS,
            self.JEV_BILLING_RECHECK_SECONDS,
            self.JEV_CACHE_TTL_SECONDS,
        ) < 0:
            raise ValueError("Jev cooldown/cache values cannot be negative")
        if min(self.JEV_DAILY_BUDGET_USD, self.JEV_MONTHLY_BUDGET_USD) < 0:
            raise ValueError("Jev budgets cannot be negative")
        if self.JEV_INPUT_PRICE_PER_MILLION_USD <= 0:
            raise ValueError("JEV_INPUT_PRICE_PER_MILLION_USD must be positive")
        if self.OPENAI_TIMEOUT_SECONDS <= 0:
            raise ValueError("OPENAI_TIMEOUT_SECONDS must be positive")
        if self.OPENAI_MAX_RETRIES < 0:
            raise ValueError("OPENAI_MAX_RETRIES cannot be negative")
        if self.OPENAI_IMAGE_DETAIL not in {"auto", "low", "high", "original"}:
            raise ValueError("OPENAI_IMAGE_DETAIL is invalid")
        if self.OPENAI_BATCH_COMPLETION_WINDOW != "24h":
            raise ValueError("OPENAI_BATCH_COMPLETION_WINDOW must be 24h")
        if min(
            self.OPENAI_BATCH_MAX_ITEMS,
            self.OPENAI_BATCH_MAX_FILE_BYTES,
            self.OPENAI_BATCH_RESULT_PAGE_OR_CHUNK_SIZE,
            self.OPENAI_BATCH_INPUT_RETENTION_HOURS,
            self.OPENAI_BATCH_OUTPUT_RETENTION_HOURS,
        ) <= 0:
            raise ValueError("OpenAI batch limits and retention must be positive")
        if self.OPENAI_BATCH_POLL_INTERVAL_SECONDS <= 0:
            raise ValueError("OPENAI_BATCH_POLL_INTERVAL_SECONDS must be positive")
        if (
            self.OPENAI_BATCH_INPUT_RETENTION_HOURS > 720
            or self.OPENAI_BATCH_OUTPUT_RETENTION_HOURS > 720
        ):
            raise ValueError("OpenAI batch retention cannot exceed 720 hours")
        if not 0 < self.PROCESSING_POLICY_CACHE_TTL_SECONDS <= 60:
            raise ValueError("PROCESSING_POLICY_CACHE_TTL_SECONDS must be between 0 and 60")
        if self.AI_ANALYSIS_LEASE_SECONDS <= 0:
            raise ValueError("AI_ANALYSIS_LEASE_SECONDS must be positive")
        if min(
            self.AI_ANALYSIS_MAX_SOURCE_BYTES,
            self.AI_ANALYSIS_MAX_SOURCE_WIDTH,
            self.AI_ANALYSIS_MAX_SOURCE_HEIGHT,
            self.AVIF_PREVIEW_MAX_INPUT_BYTES,
            self.AI_ANALYSIS_MAX_OUTPUT_BYTES,
            self.AI_ANALYSIS_MAX_WIDTH,
            self.AI_ANALYSIS_MAX_HEIGHT,
            self.AI_ANALYSIS_MAX_PIXELS,
            self.AI_ANALYSIS_MAX_DECODE_PIXELS,
            self.AI_ANALYSIS_MAX_VALIDATION_ATTEMPTS,
            self.AI_ESTIMATED_OUTPUT_UNITS,
            self.AI_BATCH_MAX_ITEMS,
            self.AI_BATCH_MAX_REQUEST_BYTES,
            self.AI_ANALYSIS_BULK_MAX_ITEMS,
            self.AI_ANALYSIS_BULK_MAX_PAYLOAD_BYTES,
            self.AI_BATCH_MAX_ITEM_ATTEMPTS,
        ) <= 0:
            raise ValueError("AI analysis limits must be positive")
        if self.AI_ANALYSIS_BULK_MAX_ITEMS > 1_000:
            raise ValueError("AI_ANALYSIS_BULK_MAX_ITEMS cannot exceed 1000")
        if self.AI_BATCH_MINIMUM_AGE_SECONDS < 0:
            raise ValueError("AI_BATCH_MINIMUM_AGE_SECONDS cannot be negative")
        if self.AI_BATCH_POLL_INTERVAL_SECONDS <= 0:
            raise ValueError("AI_BATCH_POLL_INTERVAL_SECONDS must be positive")
        if self.AI_PILOT_CONFIRMATION_THRESHOLD_MICROS < 0:
            raise ValueError("AI_PILOT_CONFIRMATION_THRESHOLD_MICROS cannot be negative")
        if not 1 <= self.AI_ANALYSIS_JPEG_QUALITY <= 95:
            raise ValueError("AI_ANALYSIS_JPEG_QUALITY must be between 1 and 95")
        if self.GEMINI_MODEL not in self.gemini_allowed_models:
            raise ValueError(
                "GEMINI_MODEL must be in GEMINI_ALLOWED_MODELS"
            )
        self.gemini_model_limits
        if self.OPENAI_BASE_URL:
            openai_url = urlsplit(self.OPENAI_BASE_URL)
            if (
                openai_url.scheme not in {"http", "https"}
                or not openai_url.hostname
                or openai_url.username
                or openai_url.password
                or openai_url.query
                or openai_url.fragment
            ):
                raise ValueError("OPENAI_BASE_URL must be an absolute HTTP(S) URL")
            if self.is_production and openai_url.scheme != "https":
                raise ValueError("OPENAI_BASE_URL must use HTTPS in production")
        if self.OPENAI_AI_ENABLED:
            if not self.OPENAI_API_KEY:
                raise ValueError(
                    "OPENAI_API_KEY is required when OpenAI AI is enabled"
                )
            if not self.OPENAI_DEFAULT_MODEL:
                raise ValueError(
                    "OPENAI_DEFAULT_MODEL is required when OpenAI AI is enabled"
                )
            if self.OPENAI_DEFAULT_MODEL not in self.openai_allowed_models:
                raise ValueError(
                    "OPENAI_DEFAULT_MODEL must be in OPENAI_ALLOWED_MODELS"
                )
        if (
            self.DYNAMIC_AI_METADATA_ENABLED
            and self.AI_SINGLE_ANALYSIS_ENABLED
            and not (
                self.GEMINI_API_KEY
                or self.CREATIVE_AI_CREDENTIAL_ENCRYPTION_KEY
                or (self.OPENAI_AI_ENABLED and self.OPENAI_API_KEY)
            )
        ):
            raise ValueError(
                "At least one configured AI provider is required for single analysis"
            )
        if (
            self.DYNAMIC_AI_METADATA_ENABLED
            and self.AI_BATCH_ANALYSIS_ENABLED
            and not (
                self.GEMINI_API_KEY
                or self.CREATIVE_AI_CREDENTIAL_ENCRYPTION_KEY
                or (self.OPENAI_AI_ENABLED and self.OPENAI_BATCH_ENABLED
                    and self.OPENAI_API_KEY)
            )
        ):
            raise ValueError(
                "A configured batch-capable AI provider is required for batch analysis"
            )
        if not 300 <= self.TIKTOK_MUSIC_CACHE_TTL_SECONDS <= 7 * 86400:
            raise ValueError("TIKTOK_MUSIC_CACHE_TTL_SECONDS must be between 300 and 604800")
        if not (1 <= self.TIKTOK_MUSIC_MIN_POOL_TRACKS <= self.TIKTOK_MUSIC_MAX_POOL_TRACKS <= 100):
            raise ValueError("TIKTOK_MUSIC_MIN_POOL_TRACKS and TIKTOK_MUSIC_MAX_POOL_TRACKS are invalid")
        if not 262144 <= self.TIKTOK_MUSIC_MAX_AUDIO_BYTES <= 25 * 1024 * 1024:
            raise ValueError("TIKTOK_MUSIC_MAX_AUDIO_BYTES must be between 262144 and 26214400")
        if not 0.02 <= self.TIKTOK_MUSIC_SYNC_MAX_CHARGE_USD <= 5.0:
            raise ValueError("TIKTOK_MUSIC_SYNC_MAX_CHARGE_USD must be between 0.02 and 5.0")
        tt_mcp = urlsplit(self.TIKTOK_MUSIC_MCP_URL)
        if (
            tt_mcp.scheme != "https"
            or (tt_mcp.hostname or "").lower() != "mcp.apify.com"
            or tt_mcp.port not in (None, 443)
            or tt_mcp.username is not None
            or tt_mcp.password is not None
            or tt_mcp.fragment
        ):
            raise ValueError("TIKTOK_MUSIC_MCP_URL must use https on mcp.apify.com without credentials")
        return self

@lru_cache
def get_settings() -> Settings:
    return Settings()