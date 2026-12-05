"""Database/network-free regression contract for cleanup credential backoff.

Use an existing Python runtime with application dependencies. Never create a
database or start a worker. All cleanup, scheduling and provider I/O are mocked.
"""
import logging
import os
import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

# Require an explicitly isolated, unreachable URL before importing application code.
if os.environ.get("DATABASE_URL") != "postgresql+psycopg://offline@127.0.0.1:1/offline_no_database":
    raise unittest.SkipTest("Standalone contract requires the explicitly offline DATABASE_URL")
from sqlalchemy.engine import Engine

with patch.object(Engine, "connect", side_effect=AssertionError("DB I/O forbidden")), \
     patch.object(Engine, "raw_connection", side_effect=AssertionError("DB I/O forbidden")):
    from app.domain.processing.handlers import DeferredJobOutcome, JobOutcome
    from app.modules.storage import managed_cleanup_handler as handler
    from app.providers.google.storage import GoogleDriveAssetStorage
    from app.providers.storage.unconfigured import UnconfiguredAssetStorageProvider


class CleanupCredentialBackoffTest(unittest.TestCase):
    def setUp(self):
        self.settings = SimpleNamespace(
            MANAGED_STORAGE_AUTO_CLEANUP_ENABLED=True,
            MANAGED_STORAGE_CLEANUP_MAX_ITEMS_PER_RUN=100,
            MANAGED_STORAGE_CLEANUP_INTERVAL_SECONDS=60,
        )
        self.context = SimpleNamespace(
            job=SimpleNamespace(id="job-1", tenant_id="tenant-a", payload={"limit": 25, "interval_seconds": 60}),
            dependencies=SimpleNamespace(session_factory=Mock(), storage_provider=None),
            logger=Mock(),
        )
        self.factory = self.enterContext(patch.object(handler, "build_managed_storage_provider"))
        self.factory.return_value = UnconfiguredAssetStorageProvider()
        self.service = self.enterContext(patch.object(handler, "ManagedStorageCleanupService"))
        self.scheduler = self.enterContext(patch.object(handler, "ManagedStorageCleanupScheduler"))
        self.execute = AsyncMock(return_value=SimpleNamespace(document=lambda: {"selected": 25}))
        self.service.return_value.execute = self.execute
        self.connect = self.enterContext(patch.object(Engine, "connect", side_effect=AssertionError("DB I/O forbidden")))
        self.raw_connection = self.enterContext(patch.object(Engine, "raw_connection", side_effect=AssertionError("DB I/O forbidden")))

    def tearDown(self):
        self.context.dependencies.session_factory.assert_not_called()
        self.connect.assert_not_called()
        self.raw_connection.assert_not_called()

    def google(self):
        return GoogleDriveAssetStorage("synthetic-token", root_folder_id="synthetic-folder")

    def invoke(self, provider):
        self.context.dependencies.storage_provider = provider
        return handler.ManagedStorageCleanupJobHandler(self.settings)(self.context)

    def assert_deferred(self, result, before):
        self.assertIsInstance(result, DeferredJobOutcome)
        self.assertEqual(result.reason_code, "managed_storage_reconnect_required")
        self.assertGreaterEqual(result.retry_at, before + timedelta(minutes=15))
        self.assertLessEqual(result.retry_at, datetime.now(timezone.utc) + timedelta(minutes=15))
        self.scheduler.assert_not_called()

    def test_unavailable_skips_all_cleanup_io(self):
        rejected = self.google()
        rejected._credentials_invalid = True
        for provider in (None, UnconfiguredAssetStorageProvider(), rejected):
            with self.subTest(provider=type(provider).__name__):
                before = datetime.now(timezone.utc)
                self.assert_deferred(self.invoke(provider), before)
        self.service.assert_not_called()
        self.execute.assert_not_awaited()
        self.assertEqual(self.factory.call_count, 3)

    def test_disabled_preserves_existing_semantics(self):
        self.settings.MANAGED_STORAGE_AUTO_CLEANUP_ENABLED = False
        result = self.invoke(None)
        self.assertEqual(result.outcome, JobOutcome.NON_RETRYABLE_FAILURE)
        self.assertEqual(result.error_code, "managed_storage_cleanup_disabled")
        self.service.assert_not_called()
        self.scheduler.assert_not_called()
        self.factory.assert_not_called()

    def test_healthy_preserves_cleanup_limits_and_scheduling(self):
        provider = self.google()
        self.assertFalse(provider.credentials_invalid)
        result = self.invoke(provider)
        self.assertEqual(result.outcome, JobOutcome.COMPLETED)
        self.service.assert_called_once_with(self.context.dependencies.session_factory, self.settings, provider)
        self.execute.assert_awaited_once_with(tenant_id="tenant-a", limit=25)
        self.scheduler.return_value.schedule_tenant.assert_called_once()
        args, kwargs = self.scheduler.return_value.schedule_tenant.call_args
        self.assertEqual(args, ("tenant-a",))
        self.assertEqual(kwargs["excluding_job_id"], "job-1")
        self.factory.assert_not_called()

    def test_rejected_mid_sweep_defers_without_followup(self):
        provider = self.google()
        async def reject(**kwargs):
            provider._credentials_invalid = True
            return SimpleNamespace(document=lambda: {"failed": 25})
        self.execute.side_effect = reject
        before = datetime.now(timezone.utc)
        self.assert_deferred(self.invoke(provider), before)
        self.execute.assert_awaited_once()
        self.context.logger.warning.assert_called_once()
        self.context.logger.info.assert_not_called()

    def test_reconnect_rebuilds_provider_without_mutating_shared_dependencies(self):
        rejected = self.google()
        rejected._credentials_invalid = True
        fresh = self.google()
        self.factory.return_value = fresh
        result = self.invoke(rejected)
        self.assertEqual(result.outcome, JobOutcome.COMPLETED)
        self.factory.assert_called_once_with(self.settings)
        self.service.assert_called_once_with(self.context.dependencies.session_factory, self.settings, fresh)
        self.execute.assert_awaited_once_with(tenant_id="tenant-a", limit=25)
        self.scheduler.return_value.schedule_tenant.assert_called_once()
        self.assertIs(self.context.dependencies.storage_provider, rejected)
        self.assertTrue(rejected.credentials_invalid)

    def test_unconfigured_provider_can_recover_after_reconnect(self):
        original = UnconfiguredAssetStorageProvider()
        fresh = self.google()
        self.factory.return_value = fresh
        result = self.invoke(original)
        self.assertEqual(result.outcome, JobOutcome.COMPLETED)
        self.factory.assert_called_once_with(self.settings)
        self.service.assert_called_once_with(self.context.dependencies.session_factory, self.settings, fresh)
        self.assertIs(self.context.dependencies.storage_provider, original)

    def test_factory_failure_stays_retryable_without_cleanup(self):
        self.factory.side_effect = ValueError("synthetic credential lookup failure")
        result = self.invoke(None)
        self.assertEqual(result.outcome, JobOutcome.RETRYABLE_FAILURE)
        self.assertEqual(result.error_code, "ValueError")
        self.assertNotIn("synthetic", result.error_message)
        self.service.assert_not_called()
        self.scheduler.assert_not_called()

    def test_other_provider_not_blocked(self):
        result = self.invoke(object())
        self.assertEqual(result.outcome, JobOutcome.COMPLETED)
        self.execute.assert_awaited_once()

    def test_cleanup_counts_survive_python_logger_adapter(self):
        logger = logging.getLogger("cam.test.cleanup_counts")
        self.context.logger = logging.LoggerAdapter(
            logger, {"job_id": "job-1", "worker_id": "worker-a", "tenant_id": "tenant-a"}
        )
        counts = {"selected": 25, "deleted": 20, "already_missing": 2,
                  "skipped_active": 1, "skipped_not_ready": 1, "failed": 1}
        self.execute.return_value = SimpleNamespace(document=lambda: counts)
        with self.assertLogs(logger, level="INFO") as captured:
            result = self.invoke(self.google())
        self.assertEqual(result.outcome, JobOutcome.COMPLETED)
        record, = captured.records
        self.assertEqual(record.getMessage(), "managed_storage_cleanup_completed")
        self.assertEqual(record.counts, counts)
        self.assertEqual((record.job_id, record.worker_id, record.tenant_id),
                         ("job-1", "worker-a", "tenant-a"))

    def test_deferred_cleanup_counts_survive_python_logger_adapter(self):
        logger = logging.getLogger("cam.test.cleanup_counts")
        self.context.logger = logging.LoggerAdapter(
            logger, {"job_id": "job-1", "tenant_id": "tenant-a"}
        )
        provider = self.google()
        counts = {"selected": 25, "deleted": 4, "failed": 21}

        async def reject(**kwargs):
            provider._credentials_invalid = True
            return SimpleNamespace(document=lambda: counts)

        self.execute.side_effect = reject
        before = datetime.now(timezone.utc)
        with self.assertLogs(logger, level="WARNING") as captured:
            self.assert_deferred(self.invoke(provider), before)
        record, = captured.records
        self.assertEqual(record.getMessage(), "managed_storage_cleanup_deferred_credentials")
        self.assertEqual(record.counts, counts)
        self.assertEqual(record.job_id, "job-1")

    def test_other_error_preserves_retryable_outcome(self):
        self.execute.side_effect = ValueError("synthetic failure")
        result = self.invoke(self.google())
        self.assertEqual(result.outcome, JobOutcome.RETRYABLE_FAILURE)
        self.assertEqual(result.error_code, "ValueError")
        self.assertNotIn("synthetic", result.error_message)
        self.scheduler.assert_not_called()


if __name__ == "__main__":
    unittest.main()
