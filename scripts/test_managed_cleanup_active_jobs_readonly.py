"""Database-free guards for staging cleanup's active-job protection."""
from datetime import datetime, timezone
from types import SimpleNamespace
import unittest
from unittest.mock import Mock

from sqlalchemy.dialects import postgresql

from app.modules.processing.model import ProcessingJobModel  # noqa: F401
from app.modules.storage.managed_cleanup import ManagedStorageCleanupService


def sql(statement):
    return str(statement.compile(dialect=postgresql.dialect(), compile_kwargs={"literal_binds": True}))


class ActiveJobProtectionTest(unittest.TestCase):
    record = SimpleNamespace(tenant_id="tenant-a", asset_id="asset-a")

    def test_incomplete_pipeline_protected_by_any_active_job(self):
        session = Mock()
        session.scalars.return_value = ("pipeline-a",)
        session.scalar.return_value = "active-job"
        self.assertTrue(ManagedStorageCleanupService._has_active_jobs(session, self.record, ("analysis-a",)))
        query = sql(session.scalar.call_args.args[0])
        for expected in ("SELECT processing_jobs.id", "'tenant-a'", "'asset-a'", "'pipeline-a'", "'analysis-a'", "'pending'", "'processing'", "'retry'", "LIMIT 1"):
            self.assertIn(expected, query)
        self.assertNotIn("payload_json", query)
        session.execute.assert_not_called()

    def test_incomplete_pipeline_without_active_job(self):
        session = Mock()
        session.scalars.return_value = ("pipeline-a",)
        session.scalar.return_value = None
        self.assertFalse(ManagedStorageCleanupService._has_active_jobs(session, self.record, ()))
        session.execute.assert_not_called()

    def test_no_incomplete_pipeline_no_jobs(self):
        session = Mock()
        session.scalars.return_value = ()
        session.execute.return_value = ()
        self.assertFalse(ManagedStorageCleanupService._has_active_jobs(session, self.record, ()))
        session.scalar.assert_not_called()

    def test_completed_pipeline_exception_and_protection_matrix(self):
        cutoff = datetime(2098, 12, 31, tzinfo=timezone.utc)
        cases = [
            ("visual_index_sync", "pending", "asset-a", "asset", None, "completed", False),
            ("search_index_sync", "pending", "asset-a", "asset", cutoff, "completed", False),
            ("search_index_sync", "pending", "asset-a", "asset", datetime(2098, 12, 30, tzinfo=timezone.utc), "completed", True),
            ("search_index_sync", "retry", "asset-a", "asset", cutoff, "completed", True),
            ("search_index_sync", "pending", "asset-a", "asset", None, "completed", True),
            ("visual_index_sync", "pending", "analysis-a", "analysis", None, "completed", True),
            ("asset_analyze", "pending", "asset-a", "asset", None, "completed", True),
            ("visual_index_sync", "pending", "asset-a", "asset", None, None, True),
        ]
        for job_type, status, entity_id, entity_type, next_attempt_at, completion, expected in cases:
            with self.subTest(job_type=job_type, status=status, entity_id=entity_id, next_attempt_at=next_attempt_at, completion=completion):
                session = Mock()
                session.scalars.return_value = ()
                session.scalar.return_value = completion
                session.execute.return_value = (SimpleNamespace(entity_id=entity_id, entity_type=entity_type, job_type=job_type, status=status, next_attempt_at=next_attempt_at),)
                self.assertEqual(ManagedStorageCleanupService._has_active_jobs(session, self.record, ("analysis-a",)), expected)
                query = sql(session.execute.call_args.args[0])
                self.assertNotIn("payload_json", query)
                self.assertIn("processing_jobs.next_attempt_at", query)
                self.assertIn("processing_jobs.tenant_id = 'tenant-a'", query)


class AnalysisProjectionTest(unittest.TestCase):
    def test_four_field_projection_preserves_cleanup_decisions(self):
        now = datetime(2026, 12, 4, tzinfo=timezone.utc)
        stored = datetime(2026, 12, 1, tzinfo=timezone.utc)
        record = SimpleNamespace(tenant_id="tenant-a", asset_id="asset-a", content_hash="content-a", stored_at=stored)
        service = ManagedStorageCleanupService(None, SimpleNamespace(
            MANAGED_STORAGE_COMPLETED_RETENTION_HOURS=24,
            MANAGED_STORAGE_FAILED_RETENTION_HOURS=24,
        ), None)
        service._has_active_jobs = Mock(return_value=False)
        service._has_active_batch = Mock(return_value=False)
        cases = (
            ("pending", False, None, "skipped_active"),
            ("failed", True, stored, "skipped_active"),
            ("completed", False, stored, "eligible_completed"),
            ("failed", False, stored, "eligible_failed"),
            ("completed", False, now, "skipped_not_ready"),
        )
        for status, retryable, completed_at, expected in cases:
            with self.subTest(status=status, retryable=retryable, completed_at=completed_at):
                session = Mock()
                pipeline_state = Mock()
                pipeline_state.one.return_value = (True, False)
                session.execute.side_effect = ((SimpleNamespace(id="analysis-a", status=status, failure_retryable=retryable, completed_at=completed_at),), pipeline_state)
                self.assertEqual(service._eligibility(session, record, now), expected)
                statement = session.execute.call_args_list[0].args[0]
                self.assertEqual([col.key for col in statement.selected_columns], ["id", "status", "failure_retryable", "completed_at"])
                query = sql(statement)
                self.assertIn("'tenant-a'", query)
                self.assertIn("'asset-a'", query)
                self.assertIn("'content-a'", query)
        session = Mock()
        pipeline_state = Mock()
        pipeline_state.one.return_value = (False, False)
        session.execute.side_effect = ((), pipeline_state)
        self.assertEqual(service._eligibility(session, record, now), "skipped_not_ready")

    def test_old_completion_requires_completed_and_no_incomplete_pipeline(self):
        now = datetime(2026, 12, 4, tzinfo=timezone.utc)
        record = SimpleNamespace(tenant_id="tenant-a", asset_id="asset-a", content_hash="content-a", stored_at=now)
        service = ManagedStorageCleanupService(None, SimpleNamespace(
            MANAGED_STORAGE_COMPLETED_RETENTION_HOURS=24,
            MANAGED_STORAGE_FAILED_RETENTION_HOURS=24,
        ), None)
        service._has_active_jobs = Mock(return_value=False)
        service._has_active_batch = Mock(return_value=False)
        older = datetime(2026, 12, 1, tzinfo=timezone.utc)
        for complete, incomplete in ((True, False), (True, True), (False, True), (False, False)):
            with self.subTest(complete=complete, incomplete=incomplete):
                session = Mock()
                state = Mock()
                state.one.return_value = (complete, incomplete)
                session.execute.side_effect = ((SimpleNamespace(id="analysis-a", status="completed", failure_retryable=False, completed_at=older),), state)
                expected = "eligible_completed" if complete and not incomplete else "skipped_not_ready"
                self.assertEqual(service._eligibility(session, record, now, force_completed_cleanup=True), expected)
                self.assertEqual(session.execute.call_count, 2)
                session.scalar.assert_not_called()
                query = sql(session.execute.call_args.args[0])
                self.assertEqual(query.count("EXISTS"), 2)
                self.assertIn("asset_pipelines.tenant_id = 'tenant-a'", query)
                self.assertIn("asset_pipelines.asset_id = 'asset-a'", query)


class SchedulerPressureTest(unittest.TestCase):
    def test_pressure_skips_only_unneeded_backlog_lookup(self):
        from unittest.mock import patch
        from app.modules.storage.managed_cleanup_scheduler import (
            ManagedStorageCleanupScheduler, ManagedStorageCleanupPolicy,
        )
        from datetime import datetime
        settings = SimpleNamespace(
            MANAGED_STORAGE_CLEANUP_PEAK_START_HOUR=8,
            MANAGED_STORAGE_CLEANUP_PEAK_END_HOUR=20,
            MANAGED_STORAGE_STAGING_MAX_BYTES=1000,
            GOOGLE_MANAGED_STORAGE_ROOT_FOLDER_ID="folder-a",
            MANAGED_STORAGE_CLEANUP_PRESSURE_PERCENT=80,
            MANAGED_STORAGE_CLEANUP_CRITICAL_PERCENT=90,
            MANAGED_STORAGE_CLEANUP_OFFPEAK_BATCH_SIZE=500,
            MANAGED_STORAGE_CLEANUP_PEAK_BATCH_SIZE=50,
            MANAGED_STORAGE_CLEANUP_INTERVAL_SECONDS=3600,
            MANAGED_STORAGE_CLEANUP_PEAK_INTERVAL_SECONDS=300,
        )
        scheduler = ManagedStorageCleanupScheduler(None, settings)
        for used, backlog, hour, priority, interval, batch, reason in (
            (900, True, 12, 95, 60, 500, "critical_capacity"),
            (800, False, 12, 80, 60, 500, "capacity_pressure"),
            (799, True, 12, 10, 300, 50, "peak_with_image_backlog"),
            (799, False, 12, 30, 300, 50, "peak_idle"),
            (799, True, 0, 50, 3600, 500, "offpeak_with_image_backlog"),
            (799, False, 0, 80, 3600, 500, "offpeak_idle"),
        ):
            with self.subTest(used=used, backlog=backlog, hour=hour):
                session = Mock()
                session.scalar.return_value = "job" if backlog else None
                now = datetime(2026, 12, 4, hour).astimezone()
                with patch("app.modules.storage.managed_cleanup_scheduler.ManagedStorageRepository") as repository:
                    repository.return_value.staging_bytes_used.return_value = used
                    actual = scheduler._policy(session, "tenant-a", now)
                    self.assertEqual(actual, ManagedStorageCleanupPolicy(priority, interval, batch, reason))
                    repository.return_value.staging_bytes_used.assert_called_once_with(remote_folder_id="folder-a")
                if used >= 800:
                    session.scalar.assert_not_called()
                else:
                    session.scalar.assert_called_once()
                    self.assertIn("tenant-a", sql(session.scalar.call_args.args[0]))


if __name__ == "__main__":
    unittest.main()
