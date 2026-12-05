from __future__ import annotations

import hashlib
from datetime import datetime, timezone

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.modules.ai_governance.gemini_quota import GeminiProjectQuotaRepository
from app.modules.ai_governance.model import AiModelRateLimitStateModel
from app.modules.ai_operations.credentials import CreativeAiCredentialRepository
from app.modules.processing.model import ProcessingJobModel

DEFERRED_CODES = (
    "video_gemini_quota_deferred", "video_gemini_rate_limited",
    "gemini_quota_deferred", "gemini_image_quota_deferred",
    "gemini_model_pool_temporarily_unavailable",
    "ai_model_rate_limited", "ai_provider_rate_limited",
)


def backup_is_active(session: Session, settings: Settings, tenant_id: str, now: datetime | None = None) -> bool:
    now = now or datetime.now(timezone.utc)
    threshold = max(1, int(getattr(settings, "GEMINI_FAILOVER_DEFERRED_THRESHOLD", 100)))
    count = session.scalar(select(func.count()).select_from(ProcessingJobModel).where(
        ProcessingJobModel.tenant_id == tenant_id,
        ProcessingJobModel.status.in_(("pending", "retry")),
        ProcessingJobModel.last_error_code.in_(DEFERRED_CODES),
    )) or 0
    return int(count) >= threshold


def _backup_is_configured(session: Session, tenant_id: str) -> bool:
    repo = CreativeAiCredentialRepository(session, None)
    return bool(repo.list_active_backup_providers(tenant_id))


def _credential_fingerprints(
    repository: CreativeAiCredentialRepository,
    settings: Settings,
    tenant_id: str,
    candidates: tuple[str, ...],
) -> dict[str, str]:
    fingerprints: dict[str, str] = {}
    primary = repository.get_metadata(tenant_id, provider="gemini")
    if primary is not None and primary.status == "active":
        fingerprints["gemini"] = primary.secret_fingerprint
    else:
        fallback = (settings.GEMINI_API_KEY or "").strip()
        if fallback:
            fingerprints["gemini"] = hashlib.sha256(fallback.encode()).hexdigest()

    active_backups = {
        item.provider: item
        for item in repository.list_backup_metadata(tenant_id)
        if item.status == "active"
    }
    for candidate in candidates:
        metadata = active_backups.get(candidate)
        if metadata is not None:
            fingerprints[candidate] = metadata.secret_fingerprint
    return fingerprints


def rate_limit_provider_key(
    session: Session, settings: Settings, tenant_id: str, provider: str, *,
    model: str | None = None, rpm: int | None = None,
    minimum_interval_seconds: float | None = None, now: datetime | None = None,
    state_provider_prefix: str = "",
    require_available: bool = False,
) -> str | None:
    """Select a credential; strict claims never choose a known blocked slot."""
    if provider != "gemini":
        return provider
    repository = CreativeAiCredentialRepository(session, None)
    backups = repository.list_active_backup_providers(tenant_id)
    if not backups and not require_available:
        return provider
    if not model or not rpm or not minimum_interval_seconds:
        if require_available:
            raise ValueError("Strict Gemini selection requires model and RPM")
        return backups[0] if backups and backup_is_active(session, settings, tenant_id, now) else provider
    from app.modules.ai_governance.rate_limit import AiModelRateLimitRepository
    limiter = AiModelRateLimitRepository(session)
    all_candidates = ("gemini",) + backups
    fingerprints = _credential_fingerprints(
        repository, settings, tenant_id, all_candidates,
    )
    # One underlying secret is one quota pool regardless of the number of
    # credential slots it was entered into. Prevent duplicate secret aliases
    # from being treated as independent healthy providers.
    known_fingerprints: set[str] = set()
    unique: list[str] = []
    for candidate in all_candidates:
        fingerprint = fingerprints.get(candidate)
        if fingerprint is not None and fingerprint in known_fingerprints:
            continue
        if fingerprint:
            known_fingerprints.add(fingerprint)
        unique.append(candidate)
    candidates = tuple(unique)
    def state_provider(candidate: str) -> str:
        return state_provider_prefix + candidate

    last_starts = {}
    if require_available:
        # One advisory snapshot replaces N individual start-gate queries
        # and the later ranking query. The claimant still reserves atomically.
        readings = limiter.next_start_many(
            tenant_id=tenant_id,
            providers=tuple(state_provider(candidate) for candidate in candidates),
            model=model,
            rpm=rpm,
            minimum_interval_seconds=minimum_interval_seconds,
            now=now,
        )
        decisions = {
            candidate: readings[state_provider(candidate)][0]
            for candidate in candidates
        }
        last_starts = {
            candidate: readings[state_provider(candidate)][1]
            for candidate in candidates
        }
        candidates = tuple(candidate for candidate in candidates if decisions[candidate].allowed)
        if not candidates:
            return None
    else:
        decisions = {
            candidate: limiter.next_start(
                tenant_id=tenant_id,
                provider=state_provider(candidate),
                model=model,
                rpm=rpm,
                minimum_interval_seconds=minimum_interval_seconds,
                now=now,
            )
            for candidate in candidates
        }
    model_limit = settings.gemini_model_limits.get(model)
    quota_repository = GeminiProjectQuotaRepository(session)
    quota_decisions = {}
    if model_limit is not None:
        scopes = {
            candidate: f"{settings.GEMINI_PROJECT_QUOTA_SCOPE}:{tenant_id}:{fingerprints[candidate]}"
            for candidate in candidates if fingerprints.get(candidate)
        }
        if require_available and scopes:
            snapshot = quota_repository.check_request_availability_many(
                quota_scopes=tuple(scopes.values()),
                model=model,
                rpd=model_limit.rpd,
                project_rpd=settings.gemini_project_daily_request_limit,
                now=now,
            )
            quota_decisions = {
                candidate: snapshot[scope] for candidate, scope in scopes.items()
            }
        elif not require_available:
            for candidate, scope in scopes.items():
                quota_decisions[candidate] = quota_repository.check_request_availability(
                    quota_scope=scope,
                    model=model,
                    rpd=model_limit.rpd,
                    project_rpd=settings.gemini_project_daily_request_limit,
                    now=now,
                )
    if require_available:
        candidates = tuple(
            candidate for candidate in candidates
            if candidate not in quota_decisions or quota_decisions[candidate].allowed
        )
        if not candidates:
            return None
    if not require_available:
        state_providers = tuple(state_provider(candidate) for candidate in candidates)
        states = {
            state.provider: state
            for state in session.scalars(
                select(AiModelRateLimitStateModel).where(
                    AiModelRateLimitStateModel.tenant_id == tenant_id,
                    AiModelRateLimitStateModel.model == model,
                    AiModelRateLimitStateModel.provider.in_(state_providers),
                )
            )
        }
        last_starts = {
            candidate: states[state_provider(candidate)].last_started_at
            if state_provider(candidate) in states else None
            for candidate in candidates
        }

    def rank(candidate: str) -> tuple[bool, bool, datetime, bool]:
        last_started = last_starts.get(candidate) or datetime.min.replace(tzinfo=timezone.utc)
        if last_started.tzinfo is None or last_started.utcoffset() is None:
            last_started = last_started.replace(tzinfo=timezone.utc)
        quota_decision = quota_decisions.get(candidate)
        # Never prefer a credential whose durable Gemini project/model quota
        # is already exhausted. Among credentials with capacity, retain the
        # existing start-gate and least-recently-used ordering.
        return (
            quota_decision is not None and not quota_decision.allowed,
            not decisions[candidate].allowed,
            last_started,
            candidate != "gemini",
        )

    return min(candidates, key=rank)