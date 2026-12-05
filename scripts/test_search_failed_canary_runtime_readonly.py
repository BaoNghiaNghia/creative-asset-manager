"""Mock-only checks of repository orchestration using CAM's existing runtime.

Run with the reviewed production interpreter and offline configuration.
No real SessionLocal, database connection, or HTTP request.
"""
import unittest
from datetime import datetime, timezone
from types import SimpleNamespace as NS
from unittest.mock import Mock, patch

from app.modules.processing.model import ProcessingJobModel  # import order
from app.modules.pipeline.search_failed_canary import MARKER, queue_reviewed_canary
from app.modules.pipeline.state import PipelineState

P="00000000-0000-4000-8000-000000000001"
J="00000000-0000-4000-8000-000000000002"
A="00000000-0000-4000-8000-000000000003"


class CanaryRepositoryTest(unittest.TestCase):
    def setUp(self):
        self.settings=NS(PROCESSING_JOBS_ENABLED=True,SEARCH_V3_ENABLED=True,
            DETERMINISTIC_ACTIVE_ANALYSIS_ENABLED=False,DRIVE_METADATA_SIDECAR_ENABLED=False)
        self.p=NS(id=P,tenant_id="tenant",asset_id=A,analysis_id="analysis",
            content_hash="content",projection_checksum="checksum",projection_version="v3",
            indexed_projection_checksum=None,indexed_projection_version=None,
            source_asset_id="source",origin_id="source",correlation_id="correlation",
            state="search_failed",last_error_code="ElasticsearchV3RequestError",failure_retryable=True)
        self.a=NS(id="analysis",tenant_id="tenant",asset_id=A,content_hash="content",
            status="completed",completed_at=datetime.now(timezone.utc),validation_errors_json=[],
            search_projection={"search_text":"abc"},projection_checksum="checksum",
            search_projection_version="v3")
        self.prior=NS(id=J,tenant_id="tenant",entity_id=P,entity_type="asset_pipeline",
            job_type="asset_index",status="failed",attempt_count=1,max_attempts=1,
            last_error_code="ElasticsearchV3RequestError",
            last_error_message="bulk indexing failed for 1 item(s)",
            completed_at=datetime.now(timezone.utc),claimed_by=None,claimed_at=None,
            lease_expires_at=None,concurrency_accounted=False,cancellation_requested=False,
            payload_json={"recovery":"search-failed-v1","pipeline_id":P,"analysis_id":"analysis"})
        self.session=Mock()
        self.policy=NS(pipeline_enabled=True,processing_paused=False,search_v2_enabled=True)
        self.pipelines=Mock()
        self.pipelines.get.return_value=self.p
        self.jobs=Mock()
        self.jobs.create_job_once.return_value=(NS(id="new-job"),True)
        self.source=Mock()
        from dataclasses import make_dataclass
        self.source.for_asset.return_value=make_dataclass("Source",[("parent_id",str)])("folder")
        self.doc={"tenant_id":"tenant","asset_id":A,"parent_id":"folder","ancestor_ids":[A],"search_text":"fixed"}
        self.hit={"found":True,"_id":A,"_index":"v3","_seq_no":3,"_primary_term":1,
                  "_source":{**self.doc,"parent_id":""}}
        self.reader=Mock(return_value=self.hit)

    def invoke(self,apply=False,token=None,scalars=None,keys=None):
        self.session.get.side_effect=[self.policy,self.a]
        self.session.scalar.side_effect=scalars if scalars is not None else [None,None,J,None,None]
        self.jobs.get_job_by_key.side_effect=keys if keys is not None else [None,self.prior]
        with patch("app.modules.pipeline.repository.AssetPipelineRepository",return_value=self.pipelines), \
             patch("app.modules.processing.repository.ProcessingRepository",return_value=self.jobs), \
             patch("app.modules.search.source_index.SearchSourceIndexResolver",return_value=self.source), \
             patch("app.modules.search.index_types.build_search_index_document",return_value=NS(to_document=lambda:self.doc)):
            return queue_reviewed_canary(self.session,self.settings,tenant_id="tenant",
                pipeline_id=P,prior_id=J,release="a"*40,read_index_document=self.reader,
                review_token=token,apply=apply)

    def test_preview_does_not_mutate(self):
        r=self.invoke()
        self.assertEqual(r.outcome,"eligible")
        self.assertEqual(len(r.review_token),64)
        self.pipelines.get.assert_called_once_with("tenant",P,for_update=False)
        self.jobs.create_job_once.assert_not_called()
        self.pipelines.transition.assert_not_called()
        self.session.commit.assert_not_called()

    def test_apply_one_idempotent_worker_job(self):
        token=self.invoke().review_token
        r=self.invoke(True,token)
        self.assertEqual((r.outcome,r.job_id),("queued","new-job"))
        self.assertEqual(self.pipelines.get.call_args.kwargs,{"for_update":True})
        args=self.jobs.create_job_once.call_args.kwargs
        self.assertEqual(args["idempotency_key"],f"pipeline:{P}:asset_index:{MARKER}")
        self.assertEqual(args["max_attempts"],1)
        self.assertEqual(args["entity_id"],P)
        self.assertEqual(args["payload"]["prior_job_id"],J)
        self.pipelines.transition.assert_called_once_with(self.p,PipelineState.SEARCH_PENDING)
        self.session.commit.assert_not_called()

    def test_stale_token_no_write(self):
        token=self.invoke().review_token
        self.hit["_seq_no"]+=1
        self.assertEqual(self.invoke(True,token).outcome,"review_changed")
        self.jobs.create_job_once.assert_not_called()

    def test_existing_canary_no_write(self):
        self.assertEqual(self.invoke(True,"a"*64,keys=[NS(id="old")]).outcome,"canary_already_attempted")
        self.jobs.create_job_once.assert_not_called()
        self.reader.assert_not_called()

    def test_prior_and_related_guards(self):
        for scalars,reason in (
                ([None,"unfinished"],"previous_canary_not_completed"),
                ([None,None,"newer-job"],"prior_not_latest"),
                ([None,None,J,"newer-analysis"],"newer_analysis_present"),
                ([None,None,J,None,"active"],"active_related_job")):
            with self.subTest(reason=reason):
                self.assertEqual(self.invoke(True,"a"*64,scalars=scalars).outcome,reason)
        self.jobs.create_job_once.assert_not_called()
        self.reader.assert_not_called()

    def test_invalid_projection_no_write(self):
        self.a.projection_checksum="different"
        self.assertEqual(self.invoke(True,"a"*64).outcome,"projection_not_verified")
        self.jobs.create_job_once.assert_not_called()

    def test_provider_disabled_no_write(self):
        blocked=NS(processing_enabled=True,processing_paused=False,emergency_stop=True)
        self.assertEqual(self.invoke(True,"a"*64,scalars=[blocked]).outcome,"provider_disabled")
        self.jobs.create_job_once.assert_not_called()

    def test_conflict_no_pipeline_transition(self):
        token=self.invoke().review_token
        self.jobs.create_job_once.return_value=(NS(id="duplicate"),False)
        self.assertEqual(self.invoke(True,token).outcome,"canary_already_attempted")
        self.pipelines.transition.assert_not_called()


if __name__=="__main__":
    unittest.main()
