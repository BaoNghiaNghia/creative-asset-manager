"""DB-free contract for terminal invalid-image projection."""
from datetime import datetime, timedelta, timezone
import os
from types import SimpleNamespace
import unittest
from unittest.mock import MagicMock, Mock, patch

if os.environ.get("DATABASE_URL") != "postgresql+psycopg://offline@127.0.0.1:1/offline_no_database":
    raise RuntimeError("Standalone contract requires explicitly offline DATABASE_URL")

from sqlalchemy.engine import Engine

with patch.object(Engine, "connect", side_effect=AssertionError("DB I/O forbidden")), \
     patch.object(Engine, "raw_connection", side_effect=AssertionError("DB I/O forbidden")):
    from app.modules.pipeline.terminal_analysis import (
        reconcile_terminal_invalid_image_pipeline, reconcile_terminal_analysis_pipeline, TERMINAL_SOURCE_CODES,
    )
    from app.modules.processing.service import ProcessingJobService


class TerminalImageContract(unittest.TestCase):
    def setUp(self):
        self.connect = self.enterContext(patch.object(
            Engine, "connect", side_effect=AssertionError("DB I/O forbidden")
        ))
        self.raw_connection = self.enterContext(patch.object(
            Engine, "raw_connection", side_effect=AssertionError("DB I/O forbidden")
        ))
        self.repo = self.enterContext(patch(
            "app.modules.pipeline.terminal_analysis.AssetPipelineRepository"
        )).return_value
        self.now = datetime(2040, 1, 1, 12, tzinfo=timezone.utc)

    def tearDown(self):
        self.connect.assert_not_called()
        self.raw_connection.assert_not_called()

    def fixture(self):
        self.session = MagicMock()
        self.job = SimpleNamespace(
            id="job-a", tenant_id="tenant-a", entity_type="asset_pipeline",
            entity_id="pipeline-a", job_type="asset_analyze", status="failed",
            last_error_code="analysis_image_invalid", last_error_message="invalid image",
            cancellation_requested=False, concurrency_accounted=False,
            claimed_by=None, claimed_at=None, lease_expires_at=None,
            created_at=self.now - timedelta(seconds=30), completed_at=self.now,
            payload_json={"pipeline_id": "pipeline-a", "analysis_id": "analysis-a"},
        )
        self.pipeline = SimpleNamespace(
            id="pipeline-a", tenant_id="tenant-a", asset_id="asset-a",
            analysis_id="analysis-a", content_hash="a" * 64, state="analyzing",
            completed_at=None, last_error_code=None, failure_retryable=None,
        )
        self.analysis = SimpleNamespace(
            id="analysis-a", tenant_id="tenant-a", asset_id="asset-a",
            content_hash="a" * 64, status="failed", failure_retryable=False,
            last_error_code="analysis_image_invalid", last_error_message="invalid image",
            claimed_by=None, lease_expires_at=None,
            completed_at=self.now - timedelta(seconds=1),
            updated_at=self.now - timedelta(seconds=1),
        )
        self.session.scalar.side_effect = [self.pipeline, self.analysis, None]
        self.repo.reset_mock()

    def test_exact_terminal_failure_projects_only_pipeline(self):
        self.fixture()
        self.assertTrue(reconcile_terminal_invalid_image_pipeline(self.session, self.job))
        self.repo.record_failure.assert_called_once_with(
            self.pipeline, "analysis", error_code="analysis_image_invalid",
            error_message="invalid image", retryable=False,
        )
        statements = [c.args[0] for c in self.session.scalar.call_args_list]
        self.assertTrue(statements[0]._for_update_arg.skip_locked)
        self.assertTrue(statements[1]._for_update_arg.skip_locked)
        self.session.commit.assert_not_called()
        self.session.execute.assert_not_called()

    def test_preview_reads_without_locks_or_changes(self):
        self.fixture()
        self.assertTrue(reconcile_terminal_invalid_image_pipeline(
            self.session, self.job, apply=False
        ))
        self.assertTrue(all(
            c.args[0]._for_update_arg is None for c in self.session.scalar.call_args_list
        ))
        self.repo.record_failure.assert_not_called()
        self.session.commit.assert_not_called()

    def test_job_identity_and_release_guards(self):
        for field, value in (
            ("job_type", "asset_index"), ("entity_type", "asset_ai_analysis"),
            ("status", "retry"), ("last_error_code", "gemini_transport_error"),
            ("cancellation_requested", True), ("concurrency_accounted", True),
            ("claimed_by", "worker-a"), ("claimed_at", self.now),
            ("lease_expires_at", self.now), ("completed_at", None),
            ("payload_json", {"pipeline_id": "wrong", "analysis_id": "analysis-a"}),
            ("payload_json", {"pipeline_id": "pipeline-a"}),
        ):
            with self.subTest(field=field, value=value):
                self.fixture()
                setattr(self.job, field, value)
                self.assertFalse(reconcile_terminal_invalid_image_pipeline(self.session, self.job))
                self.session.scalar.assert_not_called()
                self.repo.record_failure.assert_not_called()

    def test_pipeline_identity_and_progress_guards(self):
        for field, value in (
            ("tenant_id", "other-tenant"), ("id", "other-pipeline"),
            ("analysis_id", "new-analysis"), ("asset_id", None),
            ("content_hash", None), ("state", "completed"),
            ("state", "analysis_failed"), ("state", "search_pending"),
            ("last_error_code", "other-error"), ("failure_retryable", True),
        ):
            with self.subTest(field=field, value=value):
                self.fixture()
                setattr(self.pipeline, field, value)
                self.assertFalse(reconcile_terminal_invalid_image_pipeline(self.session, self.job))
                self.session.scalar.assert_called_once()
                self.repo.record_failure.assert_not_called()

    def test_analysis_identity_and_terminal_guards(self):
        for field, value in (
            ("tenant_id", "other-tenant"), ("id", "other-analysis"),
            ("asset_id", "other-asset"), ("content_hash", "b" * 64),
            ("status", "completed"), ("status", "pending"),
            ("failure_retryable", True), ("failure_retryable", None),
            ("last_error_code", "other-error"), ("claimed_by", "other-worker"),
            ("lease_expires_at", self.now), ("completed_at", None),
            ("completed_at", self.now + timedelta(seconds=1)),
            ("updated_at", self.now + timedelta(seconds=1)),
        ):
            with self.subTest(field=field, value=value):
                self.fixture()
                setattr(self.analysis, field, value)
                self.assertFalse(reconcile_terminal_invalid_image_pipeline(self.session, self.job))
                self.assertEqual(self.session.scalar.call_count, 2)
                self.repo.record_failure.assert_not_called()

    def test_locked_or_missing_rows_are_skipped(self):
        self.fixture()
        self.session.scalar.side_effect = [None]
        self.assertFalse(reconcile_terminal_invalid_image_pipeline(self.session, self.job))
        self.fixture()
        self.session.scalar.side_effect = [self.pipeline, None]
        self.assertFalse(reconcile_terminal_invalid_image_pipeline(self.session, self.job))
        self.repo.record_failure.assert_not_called()

    def test_competing_or_newer_job_preserved(self):
        self.fixture()
        self.session.scalar.side_effect = [self.pipeline, self.analysis, "new-job"]
        self.assertFalse(reconcile_terminal_invalid_image_pipeline(self.session, self.job))
        self.repo.record_failure.assert_not_called()

    def test_source_terminal_codes_require_exact_matching_failure(self):
        for code in TERMINAL_SOURCE_CODES:
            with self.subTest(code=code):
                self.fixture()
                self.job.last_error_code = code
                self.assertFalse(reconcile_terminal_invalid_image_pipeline(self.session, self.job))
                self.session.scalar.assert_not_called()
                self.assertFalse(reconcile_terminal_analysis_pipeline(self.session, self.job))
                self.repo.record_failure.assert_not_called()
                self.fixture()
                self.job.last_error_code = code
                self.analysis.last_error_code = code
                self.assertTrue(reconcile_terminal_analysis_pipeline(self.session, self.job))
                self.repo.record_failure.assert_called_once_with(
                    self.pipeline, "analysis", error_code=code,
                    error_message="invalid image", retryable=False,
                )
                self.session.commit.assert_not_called()

    def test_transient_source_error_is_not_terminal_projection(self):
        self.fixture()
        self.job.last_error_code = "analysis_source_temporarily_unavailable"
        self.analysis.last_error_code = self.job.last_error_code
        self.assertFalse(reconcile_terminal_analysis_pipeline(self.session, self.job))
        self.session.scalar.assert_not_called()

    def test_service_projects_source_failure_before_commit(self):
        self.fixture()
        self.job.last_error_code = "analysis_source_identity_mismatch"
        repository = MagicMock()
        repository.fail_job_non_retryable.return_value = self.job
        trace = Mock()
        trace.attach_mock(repository.fail_job_non_retryable, "finalize")
        trace.attach_mock(repository.session.commit, "commit")
        with patch("app.modules.pipeline.terminal_analysis.reconcile_terminal_analysis_pipeline") as project:
            trace.attach_mock(project, "project")
            ProcessingJobService(repository).fail_non_retryable(
                job_id="job-a", worker_id="worker-a",
                error_code=self.job.last_error_code, error_message="safe failure",
            )
            self.assertEqual([c[0] for c in trace.mock_calls], ["finalize", "project", "commit"])

    def test_service_projects_before_commit_only_for_invalid_image(self):
        self.fixture()
        repository = MagicMock()
        repository.fail_job_non_retryable.return_value = self.job
        trace = Mock()
        trace.attach_mock(repository.fail_job_non_retryable, "finalize")
        trace.attach_mock(repository.session.commit, "commit")
        with patch(
            "app.modules.pipeline.terminal_analysis.reconcile_terminal_invalid_image_pipeline"
        ) as project:
            trace.attach_mock(project, "project")
            service = ProcessingJobService(repository)
            self.assertIs(service.fail_non_retryable(
                job_id="job-a", worker_id="worker-a",
                error_code="analysis_image_invalid", error_message="invalid image"
            ), self.job)
            self.assertEqual([c[0] for c in trace.mock_calls], ["finalize", "project", "commit"])
            project.assert_called_once_with(repository.session, self.job)
            project.reset_mock()
            self.job.last_error_code = "other-error"
            service.fail_non_retryable(
                job_id="job-a", worker_id="worker-a",
                error_code="other-error", error_message="other failure"
            )
            project.assert_not_called()


if __name__ == "__main__":
    unittest.main()