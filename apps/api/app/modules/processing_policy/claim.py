from __future__ import annotations

from datetime import datetime, timedelta, timezone

from sqlalchemy import String, and_, any_, case, exists, false, func, or_, select, true, tuple_, update
from sqlalchemy.dialects.postgresql import array
from sqlalchemy.orm import Session, aliased

from app.core.config import Settings, get_settings
from app.domain.processing.types import JobStatus
from app.modules.ai_governance.rate_limit import AiModelRateLimitRepository, configured_model_rates
from app.modules.ai_metadata.model import AssetAiAnalysisModel
from app.modules.ai_operations.credentials import CreativeAiCredentialRepository
from app.modules.assets.model import AssetModel
from app.modules.pipeline.model import AssetPipelineModel
from app.modules.processing.model import ProcessingJobModel
from app.modules.realistic_review_ugc.model import RrugcStage4QueueControlModel
from app.modules.storage.model import AssetStorageObjectModel
from app.modules.ai_governance.model import AiRuntimeControlModel
from app.modules.processing_policy.model import TenantProcessingPolicyModel, TenantProviderPolicyModel
from app.modules.processing.worker_roles import (
    IMAGE_AI_JOB_TYPES,
    IMAGE_WORKER_JOB_TYPES,
    VIDEO_AI_JOB_TYPES,
    VIDEO_DELIVERY_JOB_TYPES,
    VIDEO_HEAVY_JOB_TYPES,
    VIDEO_WORKER_JOB_TYPES,
    VISUAL_WORKER_JOB_TYPES,
)

def rate_limit_provider_key(
    session: Session, settings: Settings, tenant_id: str, provider: str, **kwargs: object,
) -> str | None:
    """Resolve the active Gemini quota bucket without package-init cycles."""
    from app.modules.ai_operations.gemini_failover import rate_limit_provider_key as resolve_provider_key

    return resolve_provider_key(session, settings, tenant_id, provider, **kwargs)

AI_JOB_TYPES = (
    "asset_analyze", "video_analyze", "ai_batch_prepare", "ai_batch_submit",
    "ai_batch_poll", "ai_batch_import", "ai_batch_retry_items", "image_generate",
    "rrugc_source_plan_analyze", "rrugc_candidate_analyze", "rrugc_generate",
    "rrugc_stage2_generate", "rrugc_keyword_image_generate", "rrugc_creative_brief_generate", "rrugc_colorway_generate",
    "rrugc_ecommerce_generate",
    "rrugc_stage3_analyze",
    "rrugc_cap_stack_analyze",
    "rrugc_research_vision",
    "rrugc_supervisor_qa",
    "etsy_tiktok_listing_generate",
)
SOURCE_JOB_TYPES = ("source_sync", "source_asset_download", "creative_pipeline_scan")
STORAGE_JOB_TYPES = ("asset_store", "metadata_sidecar_export", "rrugc_candidate_import")
AI_MODEL_SLOT_PAYLOAD_KEY = "_ai_model_start_slot"
AI_ANALYSIS_MODEL_GATE_UNRESOLVABLE = "ai_analysis_model_gate_unresolvable"
RRUGC_GEMINI_ANALYZE_JOB_TYPES = (
    "rrugc_source_plan_analyze",
    "rrugc_candidate_analyze",
    "rrugc_stage3_analyze",
    "rrugc_cap_stack_analyze",
    "rrugc_research_vision",
)
MODEL_GATED_AI_JOB_TYPES = ("asset_analyze", *RRUGC_GEMINI_ANALYZE_JOB_TYPES)
RRUGC_GEMINI_LANE_PROVIDER = "gemini_rrugc_lane"
RRUGC_GEMINI_LANE_MODEL = "__rrugc_shared__"
RRUGC_GEMINI_MODEL_GATE_PREFIX = "gemini_rrugc_model:"
_ANALYSIS_MODEL_GATE_UNRESOLVABLE = object()
_RRUGC_GEMINI_LANE_UNAVAILABLE = object()

# Keep a sustained stream of newly-created high-priority jobs from starving
# already-due work forever. Fifteen minutes preserves the normal new-content
# priority while bounding the wait for backlog.
STARVATION_PREVENTION_AGE = timedelta(minutes=15)
STARVATION_PREVENTION_PRIORITY = 50
# Stage 5 review analysis is an interactive, user-visible completion step.
# Its normal priority (15) loses to hundreds of older candidate jobs after
# generic aging boosts those jobs to 50. Raise only *waiting* Stage 5 work
# above that background backlog after five minutes, preserving the single
# shared Gemini rate-limit and concurrency gates.
STAGE5_QUEUED_PRIORITY_BOOST_AGE = timedelta(minutes=5)
STAGE5_QUEUED_PRIORITY = 60
# Guarantee a bounded slice of the shared Gemini lane to existing Drive source
# context plans. Without a turn, source plans cannot ever beat candidate jobs
# older than 15m and the user-facing Stage 3 gets stuck in Queued for hours.
# Rotate time windows so a fixed Gemini start cadence cannot permanently
# miss sources. Aged (>30m) source context needs half of the windows instead
# of the baseline quarter to drain a long-running Stage 3 backlog.
SOURCE_PLAN_FAIRNESS_AGE = timedelta(minutes=5)
SOURCE_PLAN_URGENT_FAIRNESS_AGE = timedelta(minutes=30)
SOURCE_PLAN_FAIRNESS_PRIORITY = 51
# Low-frequency fairness for queued research image validation. This must never
# outrank interactive Stage 5 or bypass the shared Gemini model/quota gates.
RESEARCH_VISION_FAIRNESS_AGE = timedelta(minutes=20)
RESEARCH_VISION_FAIRNESS_PRIORITY = 51
# Stage 1 image creation is intentionally serial per tenant. Promote a waiting
# interactive batch after five minutes, ahead of generic 15-minute backlog,
# without allowing a second concurrent Stage 1 Codex invocation.
STAGE1_QUEUED_PRIORITY_BOOST_AGE = timedelta(minutes=5)
STAGE1_QUEUED_PRIORITY = 51


def source_plan_fairness_turn(now: datetime, *, urgent: bool = False) -> bool:
    return (now.minute + now.second // 15) % (2 if urgent else 4) == 0

# Source-plan context analysis is prerequisite/background enrichment. It shares
# the same paced RRUGC Gemini lane as candidate analysis, so letting a large
# source-plan refresh backlog receive the global starvation boost can freeze
# visible Pinterest candidates in "analysis pending" for a long time. Keep
# source plans background-only; source downloads already have their own explicit
# fairness path in the worker runtime.
VIDEO_PROVIDER_POLICY = aliased(TenantProviderPolicyModel, name="video_provider_policy")

STARVATION_PREVENTION_EXCLUDED_JOB_TYPES = (
    "source_asset_download",
    "rrugc_source_plan_analyze",
    "rrugc_cap_stack_analyze",
    "rrugc_research_vision",
)

STAGE_POLICY = {
    "source_sync": "source_sync_enabled",
    "source_asset_download": "download_enabled",
    "asset_store": "managed_storage_enabled",
    "asset_analyze": "ai_analysis_enabled",
    "video_analyze": "pipeline_enabled",
    "ai_batch_prepare": "ai_analysis_enabled",
    "ai_batch_submit": "ai_analysis_enabled",
    "ai_batch_poll": "ai_analysis_enabled",
    "ai_batch_import": "ai_analysis_enabled",
    "ai_batch_retry_items": "ai_analysis_enabled",
    "search_projection_build": "search_v2_enabled",
    "asset_index": "search_v2_enabled",
    "search_index_sync": "search_v2_enabled",
    "visual_index_sync": "search_v2_enabled",
    "video_search_index": "search_v2_enabled",
    "metadata_sidecar_export": "sidecar_enabled",
    "retention_cleanup": "pipeline_enabled",
    "managed_storage_cleanup": "pipeline_enabled",
    "image_generate": "pipeline_enabled",
    "video_generate": "pipeline_enabled",
    "video_cache_fill": "pipeline_enabled",
    "video_playback_prepare": "pipeline_enabled",
    # Creative Pipeline execution and its catalog scan use the same canonical
    # tenant pause/total-cap gate as other pipeline work.
    "creative_pipeline_node": "pipeline_enabled",
    "creative_pipeline_scan": "pipeline_enabled",
    "rrugc_source_plan_analyze": "ai_analysis_enabled",
    "rrugc_candidate_analyze": "ai_analysis_enabled",
    "rrugc_candidate_import": "managed_storage_enabled",
    "rrugc_generate": "pipeline_enabled",
    "rrugc_stage2_generate": "pipeline_enabled",
    "rrugc_colorway_generate": "pipeline_enabled",
    "rrugc_ecommerce_generate": "pipeline_enabled",
    "rrugc_keyword_image_generate": "pipeline_enabled",
    # Text-only Creative Brief uses Codex, not Gemini, but must pass the same
    # tenant-scoped AI concurrency/analysis policy to be claimable.
    "rrugc_creative_brief_generate": "ai_analysis_enabled",
    "rrugc_stage3_analyze": "ai_analysis_enabled",
    "rrugc_cap_stack_analyze": "ai_analysis_enabled",
    "rrugc_research_vision": "ai_analysis_enabled",
    "rrugc_supervisor_qa": "ai_analysis_enabled",
    "etsy_tiktok_listing_generate": "ai_analysis_enabled",
    "rrugc_delivery_maintenance": "pipeline_enabled",
}


class TenantAwareJobClaimer:
    def __init__(self, session: Session, settings: Settings | None = None):
        self.session = session
        self.settings = settings or get_settings()

    def claim(self, *, worker_id: str, lease_seconds: int, now: datetime,
              allowed_job_types: tuple[str, ...],
              preferred_job_types: tuple[str, ...] = (),
              worker_role: str = "all") -> ProcessingJobModel | None:
        if not allowed_job_types:
            return None
        excluded_ai_scopes: set[tuple[str, str | None]] = set()
        excluded_rrugc_scopes: set[tuple[str, str | None]] = set()
        # A preferred pass may only claim jobs in the actual allowed set.
        # Narrow eligibility before building its SQL so a download-only pass
        # does not carry storage-capacity subqueries that it can never use.
        preferred = set(preferred_job_types)
        preferred_allowed = tuple(kind for kind in allowed_job_types if kind in preferred)
        while True:
            candidate = None
            if preferred_allowed:
                preferred_eligibility = self._eligibility(
                    now,
                    preferred_allowed,
                    excluded_ai_scopes=excluded_ai_scopes,
                    excluded_rrugc_scopes=excluded_rrugc_scopes,
                    worker_role=worker_role,
                )
                candidate = self._next_candidate(
                    preferred_eligibility, now=now, worker_role=worker_role,
                )
            if candidate is None:
                eligibility = self._eligibility(
                    now,
                    allowed_job_types,
                    excluded_ai_scopes=excluded_ai_scopes,
                    excluded_rrugc_scopes=excluded_rrugc_scopes,
                    worker_role=worker_role,
                )
                candidate = self._next_candidate(
                    eligibility, now=now, worker_role=worker_role,
                )
            if candidate is None:
                return None

            already_accounted = candidate.concurrency_accounted
            if not already_accounted and not self._reserve(candidate, now):
                if candidate.job_type in RRUGC_GEMINI_ANALYZE_JOB_TYPES:
                    excluded_rrugc_scopes.add(
                        (candidate.tenant_id, candidate.provider_key)
                    )
                    continue
                return None

            model_slot = None
            if candidate.job_type in MODEL_GATED_AI_JOB_TYPES:
                model_slot = self._reserve_model_slot(candidate, now)
                if model_slot is _ANALYSIS_MODEL_GATE_UNRESOLVABLE:
                    if candidate.concurrency_accounted:
                        self.release(candidate)
                    self._terminalize_unresolvable_analysis(candidate, now)
                    continue
                if model_slot is _RRUGC_GEMINI_LANE_UNAVAILABLE:
                    if not already_accounted:
                        self.release(candidate)
                    excluded_rrugc_scopes.add(
                        (candidate.tenant_id, candidate.provider_key)
                    )
                    continue
                if model_slot is None:
                    if not already_accounted:
                        self.release(candidate)
                    excluded_ai_scopes.add(
                        (candidate.tenant_id, candidate.provider_key)
                    )
                    continue

            lease_expires_at = now + timedelta(seconds=lease_seconds)
            values = {
                "status": JobStatus.PROCESSING.value,
                "claimed_by": worker_id,
                "claimed_at": now,
                "lease_expires_at": lease_expires_at,
                "attempt_count": ProcessingJobModel.attempt_count + 1,
                "concurrency_accounted": True,
                "updated_at": now,
            }
            if model_slot is not None:
                payload = dict(candidate.payload_json or {})
                slot_marker = {
                    "provider": model_slot["provider"],
                    "credential_provider": model_slot.get(
                        "credential_provider", model_slot["provider"]
                    ),
                    "model": model_slot["model"],
                    "reserved_at": now.isoformat(),
                    "next_eligible_at": model_slot["next_eligible_at"].isoformat(),
                    "attempt_count": candidate.attempt_count + 1,
                    "worker_id": worker_id,
                }
                for optional_key in (
                    "rrugc_drain_mode",
                    "rrugc_min_interval_seconds",
                    "rrugc_concurrency_limit",
                ):
                    if optional_key in model_slot:
                        slot_marker[optional_key] = model_slot[optional_key]
                payload[AI_MODEL_SLOT_PAYLOAD_KEY] = slot_marker
                values["payload_json"] = payload
            claimed = self.session.scalars(
                update(ProcessingJobModel)
                .where(ProcessingJobModel.id == candidate.id, self._base_eligibility(now), self._stage4_available())
                .values(**values)
                .returning(ProcessingJobModel)
                .execution_options(
                    synchronize_session=False, populate_existing=True
                )
            ).first()
            if claimed is None and not already_accounted:
                self.release(candidate)
            return claimed

    def _next_candidate(
        self, eligibility, *, now: datetime,
        preferred_job_types: tuple[str, ...] = (),
        worker_role: str = "all",
    ) -> ProcessingJobModel | None:
        conditions = [eligibility]
        if preferred_job_types:
            conditions.append(ProcessingJobModel.job_type.in_(preferred_job_types))
        starvation_cutoff = now - STARVATION_PREVENTION_AGE
        stage5_cutoff = now - STAGE5_QUEUED_PRIORITY_BOOST_AGE
        source_cutoff = now - SOURCE_PLAN_FAIRNESS_AGE
        stage1_cutoff = now - STAGE1_QUEUED_PRIORITY_BOOST_AGE
        urgent_source_cutoff = now - SOURCE_PLAN_URGENT_FAIRNESS_AGE
        research_cutoff = now - RESEARCH_VISION_FAIRNESS_AGE
        # A narrow time slice (one in twelve 15-second slots) prevents a long
        # interactive queue from starving Agent-Reach indefinitely.
        research_fairness_turn = (now.minute * 4 + now.second // 15) % 12 == 7
        source_fairness_window = source_plan_fairness_turn(now)
        urgent_source_window = source_plan_fairness_turn(now, urgent=True)
        effective_priority = case(
            (
                and_(
                    ProcessingJobModel.job_type == "rrugc_keyword_image_generate",
                    ProcessingJobModel.created_at <= stage1_cutoff,
                ),
                case(
                    (ProcessingJobModel.priority < STAGE1_QUEUED_PRIORITY,
                     STAGE1_QUEUED_PRIORITY),
                    else_=ProcessingJobModel.priority,
                ),
            ),
            (
                and_(
                    ProcessingJobModel.job_type == "rrugc_source_plan_analyze",
                    or_(
                        and_(
                            ProcessingJobModel.created_at <= urgent_source_cutoff,
                            urgent_source_window,
                        ),
                        and_(
                            ProcessingJobModel.created_at <= source_cutoff,
                            source_fairness_window,
                        ),
                    ),
                ),
                SOURCE_PLAN_FAIRNESS_PRIORITY,
            ),
            (
                and_(
                    ProcessingJobModel.job_type == "rrugc_research_vision",
                    ProcessingJobModel.created_at <= research_cutoff,
                    research_fairness_turn,
                ),
                RESEARCH_VISION_FAIRNESS_PRIORITY,
            ),
            (
                and_(
                    ProcessingJobModel.job_type == "rrugc_stage3_analyze",
                    ProcessingJobModel.next_attempt_at <= stage5_cutoff,
                ),
                case(
                    (
                        ProcessingJobModel.priority < STAGE5_QUEUED_PRIORITY,
                        STAGE5_QUEUED_PRIORITY,
                    ),
                    else_=ProcessingJobModel.priority,
                ),
            ),
            (
                and_(
                    ProcessingJobModel.next_attempt_at <= starvation_cutoff,
                    ProcessingJobModel.job_type.notin_(
                        STARVATION_PREVENTION_EXCLUDED_JOB_TYPES
                    ),
                ),
                case(
                    (
                        ProcessingJobModel.priority < STARVATION_PREVENTION_PRIORITY,
                        STARVATION_PREVENTION_PRIORITY,
                    ),
                    else_=ProcessingJobModel.priority,
                ),
            ),
            else_=ProcessingJobModel.priority,
        )
        background_rank = case(
            (
                ProcessingJobModel.job_type == "rrugc_source_plan_analyze",
                1,
            ),
            else_=0,
        )
        # Join policy rows before global ordering so the planner can filter
        # ineligible tenants/providers ahead of Sort. Both policies are unique
        # on their join keys; no candidate job is duplicated.
        statement = (
            select(ProcessingJobModel.id)
            .join(
                TenantProcessingPolicyModel,
                TenantProcessingPolicyModel.tenant_id == ProcessingJobModel.tenant_id,
            )
            .outerjoin(
                TenantProviderPolicyModel,
                and_(
                    TenantProviderPolicyModel.tenant_id == ProcessingJobModel.tenant_id,
                    TenantProviderPolicyModel.provider_key == ProcessingJobModel.provider_key,
                    TenantProviderPolicyModel.provider_scope == ProcessingJobModel.provider_scope,
                ),
            )
            .where(*conditions)
            .order_by(
                effective_priority.desc(),
                background_rank.asc(),
                ProcessingJobModel.next_attempt_at,
                ProcessingJobModel.created_at,
            )
            .limit(1)
        )
        if worker_role.strip().casefold() in {"image", "video"}:
            statement = statement.outerjoin(
                VIDEO_PROVIDER_POLICY,
                and_(
                    VIDEO_PROVIDER_POLICY.tenant_id == ProcessingJobModel.tenant_id,
                    VIDEO_PROVIDER_POLICY.provider_key == "gemini",
                    VIDEO_PROVIDER_POLICY.provider_scope == "video",
                ),
            )
        if self.session.get_bind().dialect.name == "postgresql":
            statement = statement.with_for_update(skip_locked=True, of=ProcessingJobModel)
        candidate_id = self.session.scalar(statement)
        return self.session.get(ProcessingJobModel, candidate_id) if candidate_id is not None else None

    def release(self, job: ProcessingJobModel) -> None:
        if not job.concurrency_accounted:
            return
        self._release_tenant_reservation(job)
        if job.provider_key and job.provider_scope:
            self.session.execute(
                update(TenantProviderPolicyModel)
                .where(
                    TenantProviderPolicyModel.tenant_id == job.tenant_id,
                    TenantProviderPolicyModel.provider_key == job.provider_key,
                    TenantProviderPolicyModel.provider_scope == job.provider_scope,
                )
                .values(**self._provider_release_values(job))
                .execution_options(synchronize_session=False)
            )
        job.concurrency_accounted = False
        self.session.flush()

    def _release_tenant_reservation(self, job: ProcessingJobModel) -> None:
        category = self._category(job.job_type)
        # Counters can be out of sync after an interrupted legacy worker. A
        # release must repair that state, never drive a CHECK-constrained
        # counter negative and block every subsequent worker poll.
        total = TenantProcessingPolicyModel.total_active_jobs
        values = {
            "total_active_jobs": case((total > 0, total - 1), else_=0),
            "updated_at": datetime.now(timezone.utc),
        }
        if category:
            column = getattr(TenantProcessingPolicyModel, f"{category}_active_jobs")
            values[f"{category}_active_jobs"] = case(
                (column > 0, column - 1),
                else_=0,
            )
        self.session.execute(
            update(TenantProcessingPolicyModel)
            .where(TenantProcessingPolicyModel.tenant_id == job.tenant_id)
            .values(**values)
            .execution_options(synchronize_session=False)
        )

    def release_exhausted(self, now: datetime) -> None:
        jobs = list(self.session.scalars(select(ProcessingJobModel).where(
            ProcessingJobModel.status == JobStatus.PROCESSING.value,
            ProcessingJobModel.lease_expires_at <= now,
            ProcessingJobModel.attempt_count >= ProcessingJobModel.max_attempts,
            ProcessingJobModel.concurrency_accounted.is_(True),
        )))
        for job in jobs:
            self.release(job)

    def _rrugc_active_credential_count(self, tenant_id: str) -> int:
        repository = CreativeAiCredentialRepository(self.session, None)
        primary = repository.get_metadata(tenant_id, provider="gemini")
        primary_available = bool(
            (primary is not None and primary.status == "active")
            or ((self.settings.GEMINI_API_KEY or "").strip())
        )
        backups = sum(
            1
            for item in repository.list_backup_metadata(tenant_id)
            if item.status == "active"
        )
        return int(primary_available) + backups

    def _rrugc_due_analysis_backlog(
        self, tenant_id: str, now: datetime
    ) -> int:
        return int(
            self.session.scalar(
                select(func.count(ProcessingJobModel.id)).where(
                    ProcessingJobModel.tenant_id == tenant_id,
                    ProcessingJobModel.job_type.in_(
                        ("rrugc_candidate_analyze", "rrugc_source_plan_analyze")
                    ),
                    ProcessingJobModel.status.in_(
                        (JobStatus.PENDING.value, JobStatus.RETRY.value)
                    ),
                    ProcessingJobModel.cancellation_requested.is_(False),
                    ProcessingJobModel.attempt_count
                    < ProcessingJobModel.max_attempts,
                    or_(
                        ProcessingJobModel.next_attempt_at.is_(None),
                        ProcessingJobModel.next_attempt_at <= now,
                    ),
                )
            )
            or 0
        )

    def _rrugc_drain_mode(
        self, job: ProcessingJobModel, now: datetime
    ) -> bool:
        if (
            not self.settings.RRUGC_GEMINI_DRAIN_MODE_ENABLED
            or job.job_type not in (
                "rrugc_candidate_analyze", "rrugc_source_plan_analyze"
            )
        ):
            return False
        if (
            self._rrugc_active_credential_count(job.tenant_id)
            < self.settings.RRUGC_GEMINI_DRAIN_MIN_CREDENTIALS
        ):
            return False
        return (
            self._rrugc_due_analysis_backlog(job.tenant_id, now)
            >= self.settings.RRUGC_GEMINI_DRAIN_BACKLOG_THRESHOLD
        )

    def _rrugc_lane_profile(
        self, job: ProcessingJobModel, now: datetime
    ) -> tuple[float, int, bool]:
        drain_mode = self._rrugc_drain_mode(job, now)
        if drain_mode:
            return (
                self.settings.RRUGC_GEMINI_DRAIN_MIN_INTERVAL_SECONDS,
                self.settings.RRUGC_GEMINI_DRAIN_MAX_CONCURRENCY,
                True,
            )
        return (
            self.settings.RRUGC_GEMINI_MIN_INTERVAL_SECONDS,
            self.settings.RRUGC_GEMINI_MAX_CONCURRENCY,
            False,
        )

    def _reserve(self, job: ProcessingJobModel, now: datetime) -> bool:
        category = self._category(job.job_type)
        conditions = [
            TenantProcessingPolicyModel.tenant_id == job.tenant_id,
            TenantProcessingPolicyModel.pipeline_enabled.is_(True),
            TenantProcessingPolicyModel.processing_paused.is_(False),
            TenantProcessingPolicyModel.total_active_jobs < TenantProcessingPolicyModel.total_active_jobs_limit,
        ]
        values = {
            "total_active_jobs": TenantProcessingPolicyModel.total_active_jobs + 1,
            "updated_at": datetime.now(timezone.utc),
        }
        if category:
            active = getattr(TenantProcessingPolicyModel, f"{category}_active_jobs")
            limit = getattr(TenantProcessingPolicyModel, f"{category}_active_jobs_limit")
            conditions.append(active < limit)
            values[f"{category}_active_jobs"] = active + 1
        tenant_reserved = self.session.scalar(
            update(TenantProcessingPolicyModel)
            .where(*conditions)
            .values(**values)
            .returning(TenantProcessingPolicyModel.tenant_id)
            .execution_options(synchronize_session=False)
        )
        if tenant_reserved is None:
            return False

        if job.job_type == "rrugc_keyword_image_generate":
            # Accept arbitrary batch queue sizes, but allow only one active
            # Stage 1 Codex generation per tenant. The atomic tenant policy
            # UPDATE above serializes concurrent worker claims.
            active_stage1 = int(
                self.session.scalar(
                    select(func.count(ProcessingJobModel.id)).where(
                        ProcessingJobModel.tenant_id == job.tenant_id,
                        ProcessingJobModel.id != job.id,
                        ProcessingJobModel.job_type == "rrugc_keyword_image_generate",
                        ProcessingJobModel.status == JobStatus.PROCESSING.value,
                        ProcessingJobModel.concurrency_accounted.is_(True),
                    )
                )
                or 0
            )
            if active_stage1 >= 1:
                self._release_tenant_reservation(job)
                return False

        if job.job_type == "etsy_tiktok_listing_generate" and job.provider_key == "codex":
            # Limit this manual listing workload to one active Codex process
            # per tenant before it reaches the CLI's host-global file lock.
            # The tenant policy UPDATE above serializes claims across workers.
            active_listing = int(self.session.scalar(
                select(func.count(ProcessingJobModel.id)).where(
                    ProcessingJobModel.tenant_id == job.tenant_id,
                    ProcessingJobModel.id != job.id,
                    ProcessingJobModel.job_type == "etsy_tiktok_listing_generate",
                    ProcessingJobModel.provider_key == "codex",
                    ProcessingJobModel.status == JobStatus.PROCESSING.value,
                    ProcessingJobModel.concurrency_accounted.is_(True),
                )
            ) or 0)
            if active_listing >= 1:
                self._release_tenant_reservation(job)
                return False

        if job.job_type in RRUGC_GEMINI_ANALYZE_JOB_TYPES:
            _interval_seconds, rrugc_concurrency_limit, _drain_mode = (
                self._rrugc_lane_profile(job, now)
            )
            active_rrugc = int(
                self.session.scalar(
                    select(func.count(ProcessingJobModel.id)).where(
                        ProcessingJobModel.tenant_id == job.tenant_id,
                        ProcessingJobModel.id != job.id,
                        ProcessingJobModel.job_type.in_(
                            RRUGC_GEMINI_ANALYZE_JOB_TYPES
                        ),
                        ProcessingJobModel.status == JobStatus.PROCESSING.value,
                        ProcessingJobModel.concurrency_accounted.is_(True),
                    )
                )
                or 0
            )
            if active_rrugc >= rrugc_concurrency_limit:
                self._release_tenant_reservation(job)
                return False

        if job.provider_key and job.provider_scope:
            provider = self.session.scalar(select(TenantProviderPolicyModel).where(
                TenantProviderPolicyModel.tenant_id == job.tenant_id,
                TenantProviderPolicyModel.provider_key == job.provider_key,
                TenantProviderPolicyModel.provider_scope == job.provider_scope,
            ))
            if provider is not None:
                reserved = self.session.scalar(
                    update(TenantProviderPolicyModel)
                    .where(
                        TenantProviderPolicyModel.id == provider.id,
                        TenantProviderPolicyModel.processing_enabled.is_(True),
                        TenantProviderPolicyModel.processing_paused.is_(False),
                        TenantProviderPolicyModel.active_jobs < TenantProviderPolicyModel.active_jobs_limit,
                        *self._provider_reserve_conditions(job),
                    )
                    .values(**self._provider_reserve_values(job))
                    .returning(TenantProviderPolicyModel.id)
                    .execution_options(synchronize_session=False)
                )
                if reserved is None:
                    job.concurrency_accounted = True
                    self.release(job)
                    return False
        job.concurrency_accounted = True
        self.session.flush()
        return True

    def _eligibility(
        self, now: datetime, allowed_job_types: tuple[str, ...],
        *,
        excluded_ai_scopes: set[tuple[str, str | None]] | None = None,
        excluded_rrugc_scopes: set[tuple[str, str | None]] | None = None,
        worker_role: str = "all",
    ):
        policy_conditions = [
            TenantProcessingPolicyModel.pipeline_enabled.is_(True),
            TenantProcessingPolicyModel.processing_paused.is_(False),
            or_(
                ProcessingJobModel.concurrency_accounted.is_(True),
                TenantProcessingPolicyModel.total_active_jobs < TenantProcessingPolicyModel.total_active_jobs_limit,
            ),
            self._stage_enabled(),
            self._category_limit_available(),
        ]
        provider_blocked = or_(
                TenantProviderPolicyModel.processing_enabled.is_(False),
                TenantProviderPolicyModel.processing_paused.is_(True),
                TenantProviderPolicyModel.emergency_stop.is_(True),
                and_(ProcessingJobModel.job_type == "asset_analyze", TenantProviderPolicyModel.single_enabled.is_(False)),
                and_(ProcessingJobModel.job_type.like("ai_batch_%"), TenantProviderPolicyModel.batch_enabled.is_(False)),
                and_(ProcessingJobModel.concurrency_accounted.is_(False), ProcessingJobModel.job_type == "asset_analyze", TenantProviderPolicyModel.single_active_jobs >= TenantProviderPolicyModel.single_active_jobs_limit),
                and_(ProcessingJobModel.concurrency_accounted.is_(False), ProcessingJobModel.job_type == "ai_batch_submit", TenantProviderPolicyModel.batch_active_jobs >= TenantProviderPolicyModel.batch_active_jobs_limit),
                and_(
                    ProcessingJobModel.concurrency_accounted.is_(False),
                    TenantProviderPolicyModel.active_jobs >= TenantProviderPolicyModel.active_jobs_limit,
                ),
        )
        excluded_ai_scopes = excluded_ai_scopes or set()
        excluded_rrugc_scopes = excluded_rrugc_scopes or set()
        scope_available = and_(
            true(),
            *[
                ~and_(
                    ProcessingJobModel.job_type.in_(MODEL_GATED_AI_JOB_TYPES),
                    ProcessingJobModel.tenant_id == tenant_id,
                    ProcessingJobModel.provider_key == provider_key,
                )
                for tenant_id, provider_key in excluded_ai_scopes
            ],
            *[
                ~and_(
                    ProcessingJobModel.job_type.in_(RRUGC_GEMINI_ANALYZE_JOB_TYPES),
                    ProcessingJobModel.tenant_id == tenant_id,
                    ProcessingJobModel.provider_key == provider_key,
                )
                for tenant_id, provider_key in excluded_rrugc_scopes
            ],
        )
        active_stage1 = aliased(ProcessingJobModel)
        another_active_stage1 = exists(select(active_stage1.id).where(
            active_stage1.tenant_id == ProcessingJobModel.tenant_id,
            active_stage1.id != ProcessingJobModel.id,
            active_stage1.job_type == "rrugc_keyword_image_generate",
            active_stage1.status == JobStatus.PROCESSING.value,
            active_stage1.concurrency_accounted.is_(True),
        )).correlate(ProcessingJobModel)
        return and_(
            self._base_eligibility(now),
            scope_available,
            or_(
                ProcessingJobModel.job_type != "rrugc_keyword_image_generate",
                ~another_active_stage1,
            ),
            ProcessingJobModel.job_type.in_(allowed_job_types),
            self._worker_role_available(worker_role),
            self._image_borrow_prefilter(worker_role, allowed_job_types),
            self._runtime_control_available(),
            self._stage4_available(),
            # The capacity predicate is always true for non-asset_store jobs.
            # Omit its correlated storage scans only when the actual allowlist
            # excludes asset_store (including any borrowed job types).
            self._managed_storage_capacity_available()
            if "asset_store" in allowed_job_types else true(),
            *policy_conditions,
            # A missing provider policy remains permissive, exactly as NOT
            # EXISTS did before. Null provider keys/scopes also yield no match.
            or_(TenantProviderPolicyModel.id.is_(None), ~provider_blocked),
        )

    def _image_borrow_prefilter(self, worker_role: str, allowed_job_types: tuple[str, ...]):
        """Narrow the PostgreSQL job-type index scan when borrowing is impossible.

        This is a redundant, same-statement necessary condition only. The
        authoritative tenant-specific role, quota and claim checks still run.
        A possible borrower in any tenant keeps the original complete allowlist.
        """
        if worker_role.strip().casefold() != "image":
            return true()
        normal = tuple(kind for kind in allowed_job_types if kind in IMAGE_WORKER_JOB_TYPES)
        if not normal or normal == allowed_job_types:
            return true()
        if self.session.get_bind().dialect.name != "postgresql":
            return true()
        tenant = aliased(TenantProcessingPolicyModel, name="borrow_tenant")
        video = aliased(TenantProviderPolicyModel, name="borrow_video")
        blocked = and_(
            video.id.is_not(None),
            or_(video.processing_enabled.is_(False),
                video.processing_paused.is_(True),
                video.emergency_stop.is_(True)),
        )
        possible = (
            select(tenant.tenant_id)
            .select_from(tenant)
            .outerjoin(video, and_(
                video.tenant_id == tenant.tenant_id,
                video.provider_key == "gemini",
                video.provider_scope == "video",
            ))
            .where(tenant.ai_analysis_enabled.is_not(True), ~blocked)
            .correlate(None)
        )
        return ProcessingJobModel.job_type == any_(case(
            (exists(possible), array(allowed_job_types, type_=String(64))),
            else_=array(normal, type_=String(64)),
        ))

    @staticmethod
    def _worker_role_available(worker_role: str):
        role = worker_role.strip().casefold()
        if role == "all":
            return true()
        # Tenant policy is already inner-joined by the candidate SELECT.
        image_enabled = TenantProcessingPolicyModel.ai_analysis_enabled.is_(True)
        # Reuse one joined video policy row instead of repeating a per-job
        # correlated provider policy scan during candidate selection.
        video_paused = and_(
            VIDEO_PROVIDER_POLICY.id.is_not(None),
            or_(
                VIDEO_PROVIDER_POLICY.processing_enabled.is_(False),
                VIDEO_PROVIDER_POLICY.processing_paused.is_(True),
                VIDEO_PROVIDER_POLICY.emergency_stop.is_(True),
            ),
        )
        if role == "image":
            return or_(
                ProcessingJobModel.job_type.in_(IMAGE_WORKER_JOB_TYPES),
                and_(
                    ProcessingJobModel.job_type.in_(VIDEO_AI_JOB_TYPES),
                    ~image_enabled,
                    ~video_paused,
                ),
            )
        if role == "video":
            return or_(
                ProcessingJobModel.job_type.in_(VIDEO_WORKER_JOB_TYPES),
                and_(
                    ProcessingJobModel.job_type.in_(IMAGE_AI_JOB_TYPES),
                    image_enabled,
                    video_paused,
                ),
            )
        if role == "video-heavy":
            return ProcessingJobModel.job_type.in_(VIDEO_HEAVY_JOB_TYPES)
        if role == "video-delivery":
            return ProcessingJobModel.job_type.in_(VIDEO_DELIVERY_JOB_TYPES)
        if role == "visual":
            return ProcessingJobModel.job_type.in_(VISUAL_WORKER_JOB_TYPES)
        return false()

    @staticmethod
    def _base_eligibility(now: datetime):
        return and_(
            ProcessingJobModel.cancellation_requested.is_(False),
            ProcessingJobModel.attempt_count < ProcessingJobModel.max_attempts,
            or_(
                and_(
                    ProcessingJobModel.status.in_(
                        (JobStatus.PENDING.value, JobStatus.RETRY.value)
                    ),
                    or_(
                        ProcessingJobModel.next_attempt_at.is_(None),
                        ProcessingJobModel.next_attempt_at <= now,
                    ),
                ),
                and_(ProcessingJobModel.status == JobStatus.PROCESSING.value, ProcessingJobModel.lease_expires_at <= now),
            ),
        )

    @staticmethod
    def _stage_enabled():
        clauses = []
        for job_type, field in STAGE_POLICY.items():
            clauses.append(and_(
                ProcessingJobModel.job_type == job_type,
                getattr(TenantProcessingPolicyModel, field).is_(True),
            ))
        return or_(*clauses)

    @staticmethod
    def _category_limit_available():
        return or_(
            ProcessingJobModel.concurrency_accounted.is_(True),
            and_(ProcessingJobModel.job_type.in_(AI_JOB_TYPES), TenantProcessingPolicyModel.ai_active_jobs < TenantProcessingPolicyModel.ai_active_jobs_limit),
            and_(ProcessingJobModel.job_type.in_(SOURCE_JOB_TYPES), TenantProcessingPolicyModel.source_active_jobs < TenantProcessingPolicyModel.source_active_jobs_limit),
            and_(ProcessingJobModel.job_type.in_(STORAGE_JOB_TYPES), TenantProcessingPolicyModel.storage_active_jobs < TenantProcessingPolicyModel.storage_active_jobs_limit),
            ~ProcessingJobModel.job_type.in_(AI_JOB_TYPES + SOURCE_JOB_TYPES + STORAGE_JOB_TYPES),
        )

    @staticmethod
    def _category(job_type: str) -> str | None:
        if job_type in AI_JOB_TYPES:
            return "ai"
        if job_type in SOURCE_JOB_TYPES:
            return "source"
        if job_type in STORAGE_JOB_TYPES:
            return "storage"
        return None

    @staticmethod
    def _provider_reserve_conditions(job):
        if job.provider_scope != "ai":
            return []
        if job.job_type == "asset_analyze":
            return [
                TenantProviderPolicyModel.single_enabled.is_(True),
                TenantProviderPolicyModel.emergency_stop.is_(False),
                TenantProviderPolicyModel.single_active_jobs < TenantProviderPolicyModel.single_active_jobs_limit,
            ]
        if job.job_type == "ai_batch_submit":
            return [TenantProviderPolicyModel.batch_enabled.is_(True), TenantProviderPolicyModel.emergency_stop.is_(False), TenantProviderPolicyModel.batch_active_jobs < TenantProviderPolicyModel.batch_active_jobs_limit]
        if job.job_type.startswith("ai_batch_"):
            return [TenantProviderPolicyModel.batch_enabled.is_(True), TenantProviderPolicyModel.emergency_stop.is_(False)]
        return [TenantProviderPolicyModel.emergency_stop.is_(False)]

    @staticmethod
    def _provider_reserve_values(job):
        values = {"active_jobs": TenantProviderPolicyModel.active_jobs + 1}
        if job.provider_scope == "ai" and job.job_type == "asset_analyze":
            values["single_active_jobs"] = TenantProviderPolicyModel.single_active_jobs + 1
        elif job.provider_scope == "ai" and job.job_type == "ai_batch_submit":
            values["batch_active_jobs"] = TenantProviderPolicyModel.batch_active_jobs + 1
        return values

    @staticmethod
    def _provider_release_values(job):
        active = TenantProviderPolicyModel.active_jobs
        values = {"active_jobs": case((active > 0, active - 1), else_=0)}
        if job.provider_scope == "ai" and job.job_type == "asset_analyze":
            single = TenantProviderPolicyModel.single_active_jobs
            values["single_active_jobs"] = case((single > 0, single - 1), else_=0)
        elif job.provider_scope == "ai" and job.job_type == "ai_batch_submit":
            batch = TenantProviderPolicyModel.batch_active_jobs
            values["batch_active_jobs"] = case((batch > 0, batch - 1), else_=0)
        return values

    def _managed_storage_capacity_available(self):
        """Apply backpressure before managed staging reaches its hard ceiling.

        New asset_store jobs pause at the configured critical watermark, while
        jobs that already own a staging reservation may finish. This preserves
        the hard capacity invariant without burning workers on futile retries.
        """
        maximum = int(self.settings.MANAGED_STORAGE_STAGING_MAX_BYTES)
        folder = str(self.settings.GOOGLE_MANAGED_STORAGE_ROOT_FOLDER_ID or "").strip()
        if maximum <= 0 or not folder:
            return true()

        critical_percent = int(
            self.settings.MANAGED_STORAGE_CLEANUP_CRITICAL_PERCENT
        )
        critical_bytes = max(1, maximum * critical_percent // 100)
        used_bytes = (
            select(func.coalesce(func.sum(AssetModel.size_bytes), 0))
            .select_from(AssetStorageObjectModel)
            .join(
                AssetModel,
                and_(
                    AssetModel.tenant_id == AssetStorageObjectModel.tenant_id,
                    AssetModel.id == AssetStorageObjectModel.asset_id,
                ),
            )
            .where(
                AssetStorageObjectModel.remote_folder_id == folder,
                AssetStorageObjectModel.storage_class == "staging",
                AssetStorageObjectModel.status.in_(("stored", "uploading", "retry")),
            )
            .scalar_subquery()
        )
        # Both pipeline/job key columns are NOT NULL. A set membership
        # predicate preserves the correlated EXISTS semantics while letting
        # PostgreSQL build the reservation set once instead of probing per job.
        reservation_keys = (
            select(AssetPipelineModel.tenant_id, AssetPipelineModel.id)
            .select_from(AssetStorageObjectModel)
            .join(
                AssetPipelineModel,
                and_(
                    AssetPipelineModel.tenant_id
                    == AssetStorageObjectModel.tenant_id,
                    AssetPipelineModel.asset_id
                    == AssetStorageObjectModel.asset_id,
                ),
            )
            .where(
                AssetStorageObjectModel.remote_folder_id == folder,
                AssetStorageObjectModel.storage_class == "staging",
                AssetStorageObjectModel.status.in_(("stored", "uploading", "retry")),
            )
            .correlate(None)
        )
        already_reserved = tuple_(
            ProcessingJobModel.tenant_id, ProcessingJobModel.entity_id,
        ).in_(reservation_keys)
        return or_(
            ProcessingJobModel.job_type != "asset_store",
            ProcessingJobModel.concurrency_accounted.is_(True),
            already_reserved,
            used_bytes < critical_bytes,
        )

    @staticmethod
    def _stage4_available():
        paused = exists(select(RrugcStage4QueueControlModel.tenant_id).where(
            RrugcStage4QueueControlModel.tenant_id == ProcessingJobModel.tenant_id,
            RrugcStage4QueueControlModel.paused.is_(True),
        ))
        return or_(ProcessingJobModel.job_type != "rrugc_stage2_generate", ~paused)

    @staticmethod
    def _runtime_control_available():
        stopped = exists(select(AiRuntimeControlModel.control_key).where(
            AiRuntimeControlModel.stopped.is_(True),
            or_(
                AiRuntimeControlModel.control_key == "global",
                AiRuntimeControlModel.control_key == ProcessingJobModel.provider_key,
            ),
        ))
        return or_(~ProcessingJobModel.job_type.in_(AI_JOB_TYPES), ~stopped)

    def _reserve_model_slot(
        self, job: ProcessingJobModel, now: datetime
    ) -> dict[str, object] | object | None:
        if job.job_type == "asset_analyze":
            return self._reserve_analysis_model(job, now)
        if job.job_type in RRUGC_GEMINI_ANALYZE_JOB_TYPES:
            return self._reserve_rrugc_model(job, now)
        return None

    def _reserve_rrugc_model(
        self, job: ProcessingJobModel, now: datetime
    ) -> dict[str, object] | object | None:
        provider = (job.provider_key or "").strip() or "gemini"
        if provider != "gemini":
            return _ANALYSIS_MODEL_GATE_UNRESOLVABLE

        limiter = AiModelRateLimitRepository(self.session)
        (
            rrugc_min_interval_seconds,
            _rrugc_concurrency_limit,
            rrugc_drain_mode,
        ) = self._rrugc_lane_profile(job, now)
        # Check without reserving first. Previously the shared lane was
        # consumed even when every model/key gate was blocked, creating idle
        # gaps with ready jobs in the queue. Never bypass either gate.
        lane = limiter.next_start(
            tenant_id=job.tenant_id,
            provider=RRUGC_GEMINI_LANE_PROVIDER,
            model=RRUGC_GEMINI_LANE_MODEL,
            rpm=60,
            minimum_interval_seconds=rrugc_min_interval_seconds,
            now=now,
        )
        if not lane.allowed:
            return _RRUGC_GEMINI_LANE_UNAVAILABLE

        model_rates = configured_model_rates(self.settings, provider, None)
        if not model_rates:
            return _ANALYSIS_MODEL_GATE_UNRESOLVABLE

        # RRUGC shares the same real Gemini credential/project quota as Image
        # Analysis, but keeps a separate scheduler pacing row. This prevents the
        # conservative 120s image-analysis start interval from throttling RRUGC
        # to one candidate every two minutes. The provider-level quota
        # coordinator still atomically enforces the shared project RPD while the
        # hard RRUGC concurrency cap and this lane bound RRUGC to a low RPM.
        for model, rpm in model_rates:
            credential_provider = rate_limit_provider_key(
                self.session,
                self.settings,
                job.tenant_id,
                provider,
                model=model,
                rpm=rpm,
                minimum_interval_seconds=rrugc_min_interval_seconds,
                now=now,
                state_provider_prefix=RRUGC_GEMINI_MODEL_GATE_PREFIX,
            )
            rrugc_model_gate_provider = (
                RRUGC_GEMINI_MODEL_GATE_PREFIX + credential_provider
            )
            model_slot = limiter.next_start(
                tenant_id=job.tenant_id,
                provider=rrugc_model_gate_provider,
                model=model,
                rpm=rpm,
                minimum_interval_seconds=rrugc_min_interval_seconds,
                now=now,
            )
            if not model_slot.allowed:
                continue
            # Reserve the shared lane only after a candidate model is ready.
            # The DB limiter still provides atomic cross-worker protection.
            lane_reservation = limiter.reserve_start(
                tenant_id=job.tenant_id,
                provider=RRUGC_GEMINI_LANE_PROVIDER,
                model=RRUGC_GEMINI_LANE_MODEL,
                rpm=60,
                minimum_interval_seconds=rrugc_min_interval_seconds,
                now=now,
            )
            if not lane_reservation.allowed:
                return _RRUGC_GEMINI_LANE_UNAVAILABLE
            decision = limiter.reserve_start(
                tenant_id=job.tenant_id,
                provider=rrugc_model_gate_provider,
                model=model,
                rpm=rpm,
                minimum_interval_seconds=rrugc_min_interval_seconds,
                now=now,
            )
            if decision.allowed:
                return {
                    "provider": provider,
                    "credential_provider": credential_provider,
                    "model": model,
                    "next_eligible_at": decision.next_eligible_at,
                    "rrugc_drain_mode": rrugc_drain_mode,
                    "rrugc_min_interval_seconds": rrugc_min_interval_seconds,
                    "rrugc_concurrency_limit": _rrugc_concurrency_limit,
                }
        return None

    def _reserve_analysis_model(
        self, job: ProcessingJobModel, now: datetime
    ) -> dict[str, object] | object | None:
        analysis_id = self._analysis_id_for_model_gate(job)
        if analysis_id is None:
            return _ANALYSIS_MODEL_GATE_UNRESOLVABLE
        analysis = self.session.scalar(
            select(AssetAiAnalysisModel).where(
                AssetAiAnalysisModel.id == analysis_id,
                AssetAiAnalysisModel.tenant_id == job.tenant_id,
            )
        )
        if analysis is None:
            return _ANALYSIS_MODEL_GATE_UNRESOLVABLE
        provider = (
            analysis.ai_provider.strip()
            if isinstance(analysis.ai_provider, str)
            else ""
        )
        if not provider:
            return _ANALYSIS_MODEL_GATE_UNRESOLVABLE
        # Reused completed analyses do not start a provider request.
        if analysis.status == "completed":
            model = analysis.ai_model.strip() if isinstance(analysis.ai_model, str) else ""
            if not model:
                return _ANALYSIS_MODEL_GATE_UNRESOLVABLE
            return {"provider": provider, "model": model, "next_eligible_at": now}
        model_rates = configured_model_rates(
            self.settings, provider, analysis.ai_model
        )
        if not model_rates:
            model = (
                analysis.ai_model.strip()
                if isinstance(analysis.ai_model, str)
                else ""
            )
            if not model:
                return _ANALYSIS_MODEL_GATE_UNRESOLVABLE
            return {
                "provider": provider,
                "model": model,
                "next_eligible_at": now,
            }
        limiter = AiModelRateLimitRepository(self.session)

        # Preserve the logical Gemini provider in the job marker, but reserve
        # its local start slot against the active credential's quota bucket.
        # Without this distinction, failover selected at request time still
        # waits behind the primary key's exhausted local schedule.
        for model, rpm in model_rates:
            limiter_provider = rate_limit_provider_key(
                self.session, self.settings, job.tenant_id, provider,
                model=model, rpm=rpm,
                minimum_interval_seconds=self.settings.AI_JOB_MIN_INTERVAL_SECONDS,
                now=now,
                require_available=(provider == "gemini"),
            )
            if limiter_provider is None:
                # All known credential/model slots are unavailable. Do not
                # claim a job just to download/decode and immediately defer.
                continue
            decision = limiter.reserve_start(
                tenant_id=job.tenant_id,
                provider=limiter_provider,
                model=model,
                rpm=rpm,
                minimum_interval_seconds=self.settings.AI_JOB_MIN_INTERVAL_SECONDS,
                now=now,
            )
            if decision.allowed:
                return {
                    "provider": provider,
                    "credential_provider": limiter_provider,
                    "model": model,
                    "next_eligible_at": decision.next_eligible_at,
                }
        return None

    @staticmethod
    def _analysis_id_for_model_gate(job: ProcessingJobModel) -> str | None:
        payload_analysis_id = (job.payload_json or {}).get("analysis_id")
        if isinstance(payload_analysis_id, str) and payload_analysis_id.strip():
            return payload_analysis_id.strip()
        if job.entity_type in {"asset_ai_analysis", "ai_analysis"}:
            entity_id = job.entity_id
            if isinstance(entity_id, str) and entity_id.strip():
                return entity_id.strip()
        return None

    def _terminalize_unresolvable_analysis(
        self, job: ProcessingJobModel, now: datetime
    ) -> None:
        job.status = JobStatus.FAILED.value
        job.claimed_by = None
        job.claimed_at = None
        job.lease_expires_at = None
        job.next_attempt_at = now
        job.completed_at = now
        job.last_error_code = AI_ANALYSIS_MODEL_GATE_UNRESOLVABLE
        job.last_error_message = (
            "AI analysis reference could not be resolved for this tenant."
        )
        job.updated_at = now
        self.session.flush()
