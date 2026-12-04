"""Mock-only checks: never create or connect to any database."""
import unittest
from datetime import datetime, timezone
from types import SimpleNamespace as NS
from unittest.mock import Mock, patch

from app.modules.processing.model import ProcessingJobModel  # import order
from app.modules.pipeline.search_failed_recovery import queue_search_failed_recovery
from app.modules.pipeline.state import PipelineState


class SearchFailedRecoveryTest(unittest.TestCase):
    def setUp(self):
        self.settings = NS(PROCESSING_JOBS_ENABLED=True, SEARCH_V3_ENABLED=True,
                           DETERMINISTIC_ACTIVE_ANALYSIS_ENABLED=False,
                           DRIVE_METADATA_SIDECAR_ENABLED=False)
        self.p = NS(id="pipeline", tenant_id="tenant", asset_id="asset",
                    analysis_id="analysis", content_hash="content", projection_checksum="checksum",
                    projection_version="v3", indexed_projection_checksum=None,
                    indexed_projection_version=None, source_asset_id="source",
                    origin_id="source", correlation_id="correlation",
                    state="search_failed", last_error_code="ElasticsearchV3RequestError",
                    failure_retryable=True)
        self.a = NS(id="analysis", tenant_id="tenant", asset_id="asset", content_hash="content",
                    status="completed", completed_at=datetime.now(timezone.utc),
                    validation_errors_json=[], search_projection={"search_text": "abc"},
                    projection_checksum="checksum", search_projection_version="v3")
        self.policy = NS(pipeline_enabled=True, processing_paused=False, search_v2_enabled=True)
        self.previous = NS(id="old-job", status="failed", last_error_code="ElasticsearchV3RequestError",
                           payload_json={"pipeline_id": "pipeline"})
        self.session = Mock()
        self.session.get.side_effect = [self.policy, self.a]
        self.session.scalar.side_effect = [None, self.previous, None, None]
        self.pipelines = Mock()
        self.pipelines.get.return_value = self.p
        self.jobs = Mock()
        self.jobs.get_job_by_key.return_value = None
        self.jobs.create_job_once.return_value = (NS(id="new-job"), True)

    def run_recovery(self, apply=False, ids=("pipeline",)):
        with patch("app.modules.pipeline.search_failed_recovery.AssetPipelineRepository", return_value=self.pipelines), \
             patch("app.modules.pipeline.search_failed_recovery.ProcessingRepository", return_value=self.jobs):
            return queue_search_failed_recovery(self.session, self.settings,
                                                tenant_id="tenant", pipeline_ids=ids, apply=apply)

    def test_preview_is_read_only(self):
        result = self.run_recovery()
        self.assertEqual(result[0].outcome, "eligible")
        self.pipelines.get.assert_called_once_with("tenant", "pipeline", for_update=False)
        self.pipelines.transition.assert_not_called()
        self.jobs.create_job_once.assert_not_called()
        self.session.commit.assert_not_called()

    def test_apply_creates_one_idempotent_job_and_uses_state_machine(self):
        result = self.run_recovery(apply=True)
        self.assertEqual((result[0].outcome, result[0].job_id), ("queued", "new-job"))
        self.pipelines.get.assert_called_once_with("tenant", "pipeline", for_update=True)
        kwargs = self.jobs.create_job_once.call_args.kwargs
        self.assertEqual(kwargs["max_attempts"], 1)
        self.assertEqual(kwargs["job_type"], "asset_index")
        self.assertEqual(kwargs["entity_type"], "asset_pipeline")
        self.assertEqual(kwargs["entity_id"], "pipeline")
        self.assertEqual(kwargs["provider_key"], "elasticsearch")
        self.assertEqual(kwargs["payload"]["analysis_id"], "analysis")
        self.assertIn("search-failed-recovery-v1", kwargs["idempotency_key"])
        self.pipelines.transition.assert_called_once_with(self.p, PipelineState.SEARCH_PENDING)
        self.session.commit.assert_not_called()

    def test_already_attempted_is_not_requeued(self):
        self.jobs.get_job_by_key.return_value = NS(id="old-recovery")
        self.assertEqual(self.run_recovery(apply=True)[0].outcome, "already_attempted")
        self.jobs.create_job_once.assert_not_called()
        self.pipelines.transition.assert_not_called()

    def test_projection_mismatch_is_not_requeued(self):
        self.a.projection_checksum = "different"
        self.assertEqual(self.run_recovery(apply=True)[0].outcome, "projection_not_verified")
        self.jobs.create_job_once.assert_not_called()

    def test_newer_analysis_blocks(self):
        self.session.scalar.side_effect = [None, self.previous, "newer"]
        self.assertEqual(self.run_recovery(apply=True)[0].outcome, "newer_analysis_present")
        self.jobs.create_job_once.assert_not_called()

    def test_active_job_blocks(self):
        self.session.scalar.side_effect = [None, self.previous, None, "active"]
        self.assertEqual(self.run_recovery(apply=True)[0].outcome, "active_related_job")
        self.jobs.create_job_once.assert_not_called()

    def test_rejects_broad_and_duplicate_allowlists(self):
        for ids in ((), ("a","b","c"), ("a","a")):
            with self.subTest(ids=ids), self.assertRaises(ValueError):
                self.run_recovery(apply=True, ids=ids)
        self.session.get.assert_not_called()

    def test_governance_flag_blocks(self):
        self.settings.DETERMINISTIC_ACTIVE_ANALYSIS_ENABLED = True
        with self.assertRaises(RuntimeError):
            self.run_recovery(apply=True)
        self.session.get.assert_not_called()


class RecoveryCliTest(unittest.TestCase):
    def setUp(self):
        from app.modules.pipeline.search_failed_recovery import RecoveryReceipt
        self.receipt = RecoveryReceipt
        self.session = Mock()
        self.session.get_bind.return_value = NS(dialect=NS(name="postgresql"))
        self.session.scalar.return_value = True
        self.queue = Mock()
        self.preview = (self.receipt("a", "eligible"), self.receipt("b", "eligible"))
        self.queued = (self.receipt("a", "queued", "job-a"), self.receipt("b", "queued", "job-b"))

    def invoke(self, apply=False):
        from app.operations.search_failed_recovery_cli import run_recovery
        return run_recovery(self.session, NS(), tenant_id="tenant",
                            pipeline_ids=("a", "b"), apply=apply, queue=self.queue)

    def test_preview_uses_read_only_transaction_and_no_writes(self):
        self.queue.return_value = self.preview
        report, code = self.invoke()
        self.assertEqual((report["outcome"], code), ("preview", 0))
        self.assertEqual(str(self.session.execute.call_args_list[0].args[0]), "SET TRANSACTION READ ONLY")
        self.assertFalse(self.queue.call_args.kwargs["apply"])
        self.session.rollback.assert_called_once()
        self.session.commit.assert_not_called()

    def test_all_eligible_apply_commits_once(self):
        self.queue.side_effect = [self.preview, self.queued]
        report, code = self.invoke(True)
        self.assertEqual((report["outcome"], code), ("queued", 0))
        self.assertEqual([c.kwargs["apply"] for c in self.queue.call_args_list], [False, True])
        self.session.commit.assert_called_once()
        self.session.rollback.assert_not_called()

    def test_partial_apply_rolls_back_without_phantom_job_ids(self):
        self.queue.side_effect = [self.preview, (self.queued[0], self.receipt("b", "active_related_job"))]
        report, code = self.invoke(True)
        self.assertEqual((report["outcome"], code), ("rolled_back", 2))
        self.assertTrue(all("job_id" not in r for r in report["receipts"]))
        self.session.rollback.assert_called_once()
        self.session.commit.assert_not_called()

    def test_ineligible_batch_never_applies(self):
        self.queue.return_value = (self.preview[0], self.receipt("b", "already_attempted"))
        report, code = self.invoke(True)
        self.assertEqual((report["outcome"], code), ("blocked", 2))
        self.queue.assert_called_once()
        self.assertFalse(self.queue.call_args.kwargs["apply"])
        self.session.commit.assert_not_called()

    def test_parallel_operator_busy_never_calls_recovery(self):
        self.session.scalar.return_value = False
        report, code = self.invoke(True)
        self.assertEqual((report["outcome"], code), ("busy", 2))
        self.queue.assert_not_called()
        self.session.commit.assert_not_called()

    def test_other_dialect_rejected(self):
        self.session.get_bind.return_value = NS(dialect=NS(name="sqlite"))
        with self.assertRaises(RuntimeError):
            self.invoke(True)
        self.session.execute.assert_not_called()
        self.queue.assert_not_called()


if __name__ == "__main__":
    unittest.main()
