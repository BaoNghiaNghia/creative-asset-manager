"""Database-free contract for the conservative staging cleanup prefilter."""
import asyncio
import os
from datetime import datetime, timedelta, timezone
from itertools import product
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, MagicMock, Mock, patch

if os.environ.get("DATABASE_URL") != "postgresql+psycopg://offline@127.0.0.1:1/offline_no_database":
    raise RuntimeError("Standalone contract requires the explicitly offline DATABASE_URL")

from sqlalchemy.engine import Engine
from sqlalchemy.dialects import postgresql, sqlite
with patch.object(Engine, "connect", side_effect=AssertionError("DB I/O forbidden")), \
     patch.object(Engine, "raw_connection", side_effect=AssertionError("DB I/O forbidden")):
    from app.modules.processing.model import ProcessingJobModel  # noqa: F401
    from app.modules.storage.repository import ManagedStorageRepository
    from app.modules.storage.managed_cleanup import ManagedStorageCleanupService, _CleanupItemResult
    from app.domain.providers.contracts import StorageProviderError

NOW = datetime(2026, 12, 4, tzinfo=timezone.utc)
STORED = NOW - timedelta(days=2)


def sql(stmt, dialect=None):
    return " ".join(str(stmt.compile(
        dialect=dialect or postgresql.dialect(),
        compile_kwargs={"literal_binds": True},
    )).split())


def settings():
    return SimpleNamespace(
        MANAGED_STORAGE_CLEANUP_BATCH_SIZE=100,
        MANAGED_STORAGE_CLEANUP_MAX_ITEMS_PER_RUN=500,
        GOOGLE_MANAGED_STORAGE_ROOT_FOLDER_ID="folder-a",
        MANAGED_STORAGE_STAGING_MAX_BYTES=1000,
        MANAGED_STORAGE_CLEANUP_CRITICAL_PERCENT=90,
        MANAGED_STORAGE_COMPLETED_RETENTION_HOURS=24,
        MANAGED_STORAGE_FAILED_RETENTION_HOURS=24,
    )


class StagingPrefilterContractTest(unittest.TestCase):
    def setUp(self):
        self.connect = self.enterContext(patch.object(
            Engine, "connect", side_effect=AssertionError("DB I/O forbidden")
        ))
        self.raw_connection = self.enterContext(patch.object(
            Engine, "raw_connection", side_effect=AssertionError("DB I/O forbidden")
        ))

    def tearDown(self):
        self.connect.assert_not_called()
        self.raw_connection.assert_not_called()

    def selection(self, dialect, flag, tenant="tenant-a"):
        session = Mock()
        session.get_bind.return_value.dialect = dialect
        session.scalars.return_value = ()
        ManagedStorageRepository(session).list_cleanup_candidate_ids(
            tenant_id=tenant, remote_folder_id="folder-a", limit=500,
            prefilter_terminal_analysis=flag,
        )
        return sql(session.scalars.call_args.args[0], dialect)

    def test_correlated_necessary_condition_and_order(self):
        q = self.selection(postgresql.dialect(), True)
        for required in (
            "asset_storage_objects.status = 'stored'",
            "asset_storage_objects.storage_class = 'staging'",
            "asset_storage_objects.remote_file_id IS NOT NULL",
            "asset_storage_objects.remote_folder_id = 'folder-a'",
            "asset_storage_objects.tenant_id = 'tenant-a'",
            "asset_storage_objects.stored_at IS NOT NULL",
            "asset_ai_analyses.tenant_id = asset_storage_objects.tenant_id",
            "asset_ai_analyses.asset_id = asset_storage_objects.asset_id",
            "asset_ai_analyses.content_hash = asset_storage_objects.content_hash",
            "asset_ai_analyses.completed_at IS NOT NULL",
            "asset_ai_analyses.status = 'completed'",
            "asset_ai_analyses.status = 'failed'",
            "asset_ai_analyses.failure_retryable IS NOT true",
            "asset_ai_analyses.completed_at >= asset_storage_objects.stored_at",
            "asset_pipelines.tenant_id = asset_storage_objects.tenant_id",
            "asset_pipelines.asset_id = asset_storage_objects.asset_id",
            "asset_pipelines.state = 'completed'",
            "asset_pipelines.state != 'completed'",
            "ORDER BY asset_storage_objects.updated_at, asset_storage_objects.stored_at, asset_storage_objects.id",
            "LIMIT 500",
        ):
            self.assertIn(required, q)
        self.assertEqual(q.count("EXISTS"), 3)
        self.assertNotIn("FROM asset_ai_analyses, asset_storage_objects", q)
        self.assertNotIn("FROM asset_pipelines, asset_storage_objects", q)
        self.assertNotIn("FOR UPDATE", q)

    def test_unscoped_selection_keeps_inner_tenant_correlations(self):
        q = self.selection(postgresql.dialect(), True, tenant=None)
        self.assertNotIn("asset_storage_objects.tenant_id = 'tenant-a'", q)
        self.assertIn("asset_ai_analyses.tenant_id = asset_storage_objects.tenant_id", q)
        self.assertEqual(q.count("asset_pipelines.tenant_id = asset_storage_objects.tenant_id"), 2)

    def test_legacy_and_non_pg_unchanged(self):
        self.assertNotIn("asset_ai_analyses", self.selection(postgresql.dialect(), False))
        self.assertEqual(self.selection(sqlite.dialect(), True), self.selection(sqlite.dialect(), False))

    def test_locked_recheck_remains_skip_locked(self):
        session = Mock()
        session.get_bind.return_value.dialect = postgresql.dialect()
        ManagedStorageRepository(session).get_for_cleanup("storage-a")
        self.assertIn("FOR UPDATE SKIP LOCKED", sql(session.scalar.call_args.args[0]))

    def test_execute_bounds_batch_and_keeps_eligibility_path(self):
        cm = MagicMock()
        repository = Mock()
        repository.list_cleanup_candidate_ids.return_value = ("storage-a",)
        repository.staging_bytes_used.return_value = 950
        service = ManagedStorageCleanupService(lambda: cm, settings(), None)
        service._process_one = AsyncMock(return_value=_CleanupItemResult(outcome="skipped_active"))
        with patch.dict(service.execute.__func__.__globals__, {"ManagedStorageRepository": lambda s: repository}):
            result = asyncio.run(service.execute(tenant_id="tenant-a", limit=700, dry_run=True, now=NOW))
        repository.list_cleanup_candidate_ids.assert_called_once_with(
            tenant_id="tenant-a", remote_folder_id="folder-a", limit=500, prefilter_terminal_analysis=True)
        service._process_one.assert_awaited_once_with(
            "storage-a", dry_run=True, now=NOW, force_completed_cleanup=True)
        self.assertEqual((result.selected, result.skipped_active, result.deleted), (1, 1, 0))

    def test_eligibility_implies_necessary_condition(self):
        service = ManagedStorageCleanupService(None, settings(), None)
        service._has_active_jobs = lambda *a: False
        service._has_active_batch = lambda *a: False
        total = eligible = 0
        for status, retry, finished, stored, flags, force in product(
            ("completed", "failed", "pending", "running", "budget_blocked", "unknown"),
            (None, False, True),
            (None, STORED-timedelta(days=1), STORED, NOW-timedelta(hours=2)),
            (None, STORED),
            ((False, False), (True, False), (False, True), (True, True)),
            (False, True),
        ):
            row = SimpleNamespace(id="analysis-a", status=status, failure_retryable=retry, completed_at=finished)
            record = SimpleNamespace(tenant_id="tenant-a", asset_id="asset-a", content_hash="hash-a", stored_at=stored)
            results = iter(((row,), SimpleNamespace(one=lambda: (*flags, False))))
            session = SimpleNamespace(execute=lambda stmt: next(results))
            decision = service._eligibility(session, record, NOW, force_completed_cleanup=force)
            # Independent predicate equivalent to the compiled SQL's necessary
            # condition. It intentionally does not implement retention or locks.
            passes = (
                stored is not None and finished is not None
                and (status == "completed" or (status == "failed" and retry is not True))
                and (finished >= stored or flags == (True, False))
            )
            total += 1
            if decision in ("eligible_completed", "eligible_failed"):
                eligible += 1
                self.assertTrue(passes, (status, retry, finished, stored, flags, force))
        self.assertEqual(total, 1152)
        self.assertGreater(eligible, 0)
        print(f"necessary_condition_matrix={total} eligible_preserved={eligible}")

    def test_generation_output_is_protected_under_pressure_and_terminal_analysis(self):
        for analysis_status, force, dry_run in product(
            ("completed", "failed"), (False, True), (False, True),
        ):
            with self.subTest(status=analysis_status, force=force, dry_run=dry_run):
                cm = MagicMock()
                session = cm.__enter__.return_value
                provider = Mock()
                provider.delete_asset = AsyncMock()
                repository = Mock()
                record = SimpleNamespace(
                    tenant_id="tenant-a", asset_id="asset-a", content_hash="hash-a",
                    status="stored", remote_file_id="file-a", remote_folder_id="folder-a",
                    stored_at=STORED, updated_at=STORED,
                )
                repository.get_for_cleanup.return_value = record
                analysis = SimpleNamespace(
                    id="analysis-a", status=analysis_status, failure_retryable=False,
                    completed_at=STORED,
                )
                session.execute.side_effect = [
                    (analysis,), SimpleNamespace(one=lambda: (True, False, True)),
                ]
                service = ManagedStorageCleanupService(lambda: cm, settings(), provider)
                service._has_active_jobs = Mock(return_value=False)
                service._has_active_batch = Mock(return_value=False)
                with patch.dict(service._process_one.__func__.__globals__, {"ManagedStorageRepository": lambda s: repository}):
                    result = asyncio.run(service._process_one(
                        "storage-a", dry_run=dry_run, now=NOW,
                        force_completed_cleanup=force))
                self.assertEqual(result, _CleanupItemResult(outcome="skipped_not_ready"))
                self.assertEqual(session.execute.call_count, 2)
                statement = sql(session.execute.call_args.args[0])
                self.assertIn("image_generation_runs.tenant_id = 'tenant-a'", statement)
                self.assertIn("image_generation_runs.output_asset_id = 'asset-a'", statement)
                provider.delete_asset.assert_not_awaited()
                repository.delete_record.assert_not_called()
                if dry_run:
                    session.rollback.assert_called_once()
                    session.commit.assert_not_called()
                else:
                    session.commit.assert_called_once()

    def test_candidate_cannot_delete_when_locked_recheck_disagrees(self):
        cm = MagicMock()
        session = cm.__enter__.return_value
        provider = Mock()
        provider.delete_asset = AsyncMock()
        repository = Mock()
        repository.get_for_cleanup.return_value = SimpleNamespace(
            tenant_id="tenant-a", asset_id="asset-a", status="stored",
            remote_file_id="file-a", remote_folder_id="folder-a", updated_at=STORED,
        )
        service = ManagedStorageCleanupService(lambda: cm, settings(), provider)
        service._eligibility = Mock(return_value="skipped_active")
        with patch.dict(service._process_one.__func__.__globals__, {"ManagedStorageRepository": lambda s: repository}):
            result = asyncio.run(service._process_one(
                "storage-a", dry_run=False, now=NOW, force_completed_cleanup=True))
        self.assertEqual(result, _CleanupItemResult(outcome="skipped_active"))
        repository.get_for_cleanup.assert_called_once_with("storage-a")
        service._eligibility.assert_called_once()
        provider.delete_asset.assert_not_awaited()
        repository.delete_record.assert_not_called()
        session.commit.assert_called_once()


    def test_execution_counters_preserve_locked_eligibility(self):
        cases = (
            ("eligible_completed", None, False, "deleted"),
            ("eligible_failed", None, False, "deleted"),
            ("eligible_completed", StorageProviderError(
                "synthetic missing", retryable=False, status_code=404), False, "already_missing"),
            ("eligible_failed", StorageProviderError(
                "synthetic failure", retryable=True, status_code=503), False, "failed"),
            ("eligible_completed", None, True, None),
            ("eligible_failed", None, True, None),
            ("skipped_active", None, False, "skipped_active"),
            ("skipped_not_ready", None, True, "skipped_not_ready"),
        )
        for decision, error, dry_run, outcome in cases:
            with self.subTest(decision=decision, dry_run=dry_run, outcome=outcome):
                cm = MagicMock()
                session = cm.__enter__.return_value
                provider = Mock()
                provider.delete_asset = AsyncMock(side_effect=error)
                repository = Mock()
                repository.list_cleanup_candidate_ids.return_value = ("storage-a",)
                repository.staging_bytes_used.return_value = 1
                record = SimpleNamespace(
                    tenant_id="tenant-a", asset_id="asset-a", status="stored",
                    remote_file_id="file-a", remote_folder_id="folder-a",
                    storage_provider="synthetic", updated_at=STORED,
                )
                repository.get_for_cleanup.return_value = record
                service = ManagedStorageCleanupService(lambda: cm, settings(), provider)
                service._eligibility = Mock(return_value=decision)
                with patch.dict(service.execute.__func__.__globals__, {"ManagedStorageRepository": lambda s: repository}):
                    result = asyncio.run(service.execute(tenant_id="tenant-a", limit=1, dry_run=dry_run, now=NOW))
                eligible = decision.startswith("eligible_")
                expected = dict.fromkeys(result.document(), 0)
                expected["selected"] = 1
                if eligible:
                    expected["eligible"] = 1
                    expected[decision] = 1
                if outcome:
                    expected[outcome] = 1
                self.assertEqual(result.document(), expected)
                if eligible and not dry_run:
                    provider.delete_asset.assert_awaited_once()
                else:
                    provider.delete_asset.assert_not_awaited()
                if outcome in ("deleted", "already_missing"):
                    repository.delete_record.assert_called_once_with(record)
                    session.commit.assert_called_once()
                else:
                    repository.delete_record.assert_not_called()

    def test_failure_before_eligibility_does_not_inflate_counts(self):
        cm = MagicMock()
        repository = Mock()
        repository.list_cleanup_candidate_ids.return_value = ("storage-a",)
        repository.staging_bytes_used.return_value = 1
        repository.get_for_cleanup.side_effect = RuntimeError("synthetic lookup error")
        provider = Mock()
        provider.delete_asset = AsyncMock()
        service = ManagedStorageCleanupService(lambda: cm, settings(), provider)
        with patch.dict(service.execute.__func__.__globals__, {"ManagedStorageRepository": lambda s: repository}):
            result = asyncio.run(service.execute(tenant_id="tenant-a", limit=1, now=NOW))
        self.assertEqual((result.selected, result.eligible, result.failed), (1, 0, 1))
        provider.delete_asset.assert_not_awaited()
        repository.delete_record.assert_not_called()
        cm.__enter__.return_value.rollback.assert_called_once()


if __name__ == "__main__":
    unittest.main()