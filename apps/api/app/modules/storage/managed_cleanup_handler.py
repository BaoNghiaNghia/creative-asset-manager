from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta, timezone

from app.core.config import Settings
from app.domain.processing.handlers import DeferredJobOutcome, JobHandlerContext, JobHandlerResult
from app.modules.storage.managed_cleanup import ManagedStorageCleanupResult, ManagedStorageCleanupService
from app.modules.storage.managed_cleanup_scheduler import ManagedStorageCleanupScheduler
from app.modules.storage.provider_factory import build_managed_storage_provider
from app.providers.google.storage import GoogleDriveAssetStorage
from app.providers.storage.unconfigured import UnconfiguredAssetStorageProvider


_CREDENTIAL_BACKOFF = timedelta(minutes=15)


def _provider_unavailable(provider: object) -> bool:
    return (
        provider is None
        or isinstance(provider, UnconfiguredAssetStorageProvider)
        or (isinstance(provider, GoogleDriveAssetStorage) and provider.credentials_invalid)
    )


def _defer_credentials() -> DeferredJobOutcome:
    return DeferredJobOutcome(
        reason_code="managed_storage_reconnect_required",
        reason_message="Managed storage is unavailable; reconnect credentials before cleanup.",
        retry_at=datetime.now(timezone.utc) + _CREDENTIAL_BACKOFF,
    )


def _log_cleanup_counts(context: JobHandlerContext, event: str, result: ManagedStorageCleanupResult, *, warning: bool = False) -> None:
    # Python 3.12 LoggerAdapter replaces per-call extra with adapter.extra.
    # Merge only this handler's fixed, integer-only result document with the
    # existing job context. Do not change logging behavior for other jobs.
    logger = context.logger
    extra = {"tenant_id": context.job.tenant_id, "counts": result.document()}
    if isinstance(logger, logging.LoggerAdapter):
        extra = {**(logger.extra or {}), **extra}
        logger = logger.logger
    if warning:
        logger.warning(event, extra=extra)
    else:
        logger.info(event, extra=extra)


class ManagedStorageCleanupJobHandler:
    def __init__(self, settings: Settings):
        self.settings = settings

    def __call__(self, context: JobHandlerContext) -> JobHandlerResult | DeferredJobOutcome:
        if not self.settings.MANAGED_STORAGE_AUTO_CLEANUP_ENABLED:
            return JobHandlerResult.non_retryable(
                "managed_storage_cleanup_disabled", "Managed storage cleanup is disabled."
            )
        provider = context.dependencies.storage_provider
        try:
            if _provider_unavailable(provider):
                # Worker dependencies were built at startup. Re-resolve only this
                # cleanup invocation through the existing credential factory.
                # Never reset a rejected provider or mutate shared dependencies.
                provider = build_managed_storage_provider(self.settings)
                if _provider_unavailable(provider):
                    return _defer_credentials()
                context.logger.info("managed_storage_cleanup_provider_reloaded")
            result = asyncio.run(ManagedStorageCleanupService(
                context.dependencies.session_factory,
                self.settings,
                provider,
            ).execute(
                tenant_id=context.job.tenant_id,
                limit=min(
                    self.settings.MANAGED_STORAGE_CLEANUP_MAX_ITEMS_PER_RUN,
                    max(1, int(context.job.payload.get(
                        "limit", self.settings.MANAGED_STORAGE_CLEANUP_MAX_ITEMS_PER_RUN
                    ))),
                ),
            ))
            # A refresh rejection during this sweep is permanent for this provider
            # instance. Preserve the job and its attempt budget rather than
            # manufacturing a completed job and scheduling another sweep.
            if _provider_unavailable(provider):
                _log_cleanup_counts(
                    context, "managed_storage_cleanup_deferred_credentials", result, warning=True,
                )
                return _defer_credentials()
            _log_cleanup_counts(context, "managed_storage_cleanup_completed", result)
            interval_seconds = max(
                60,
                int(context.job.payload.get(
                    "interval_seconds", self.settings.MANAGED_STORAGE_CLEANUP_INTERVAL_SECONDS
                )),
            )
            next_at = datetime.now(timezone.utc) + timedelta(seconds=interval_seconds)
            ManagedStorageCleanupScheduler(
                context.dependencies.session_factory, self.settings
            ).schedule_tenant(
                context.job.tenant_id, next_attempt_at=next_at, excluding_job_id=context.job.id
            )
            return JobHandlerResult.completed()
        except Exception as exc:
            return JobHandlerResult.retryable(
                type(exc).__name__, "Managed storage cleanup failed; sensitive values were not logged."
            )
