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


if __name__ == "__main__":
    unittest.main()
