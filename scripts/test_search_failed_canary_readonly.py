"""Pure evidence/identity guards: no database, network, or third-party deps."""
import copy
import sys
from pathlib import Path
from types import SimpleNamespace as NS
import unittest
from datetime import datetime, timezone

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "apps/api"))
from app.modules.pipeline.search_failed_canary import (
    canonical_uuid, hierarchy_review, prior_matches, queue_reviewed_canary,
)

PIPELINE = "00000000-0000-4000-8000-000000000001"
PRIOR = "00000000-0000-4000-8000-000000000002"
ASSET = "00000000-0000-4000-8000-000000000003"


class EvidenceTest(unittest.TestCase):
    def setUp(self):
        self.expected = {"tenant_id":"t","asset_id":ASSET,"parent_id":"folder",
                         "ancestor_ids":["folder",ASSET],"search_text":"fixed"}
        self.hit = {"_id":ASSET,"_index":"v3","found":True,"_seq_no":3,
                    "_primary_term":1,"_source":{**self.expected,
                    "parent_id":"","ancestor_ids":[ASSET]}}
        self.kw = dict(tenant_id="t",asset_id=ASSET,pipeline_id=PIPELINE,
            prior_id=PRIOR,projection_checksum="checksum",release="a"*40,
            expected=self.expected,hit=self.hit)

    def review(self):
        return hierarchy_review(**self.kw)

    def test_stable_review_token(self):
        self.assertEqual(len(self.review()),64)
        self.assertEqual(self.review(),self.review())

    def test_identity_mismatch(self):
        for field, value in (("tenant_id","other"),("asset_id","other")):
            with self.subTest(field=field):
                self.hit["_source"] = {**self.expected, field:value,"parent_id":""}
                self.assertIsNone(self.review())

    def test_missing_document(self):
        self.hit["found"]=False
        self.assertIsNone(self.review())

    def test_exact_match_not_a_retry(self):
        self.hit["_source"]=copy.deepcopy(self.expected)
        self.assertIsNone(self.review())

    def test_non_hierarchy_difference(self):
        self.hit["_source"]["search_text"]="different"
        self.assertIsNone(self.review())

    def test_unexpected_extra_field(self):
        self.hit["_source"]["unknown"]="unexpected"
        self.assertIsNone(self.review())

    def test_bad_hierarchy_shape(self):
        self.expected["ancestor_ids"]="not a list"
        self.assertIsNone(self.review())

    def test_oversize_hierarchy_rejected(self):
        for parent, ancestors in (("x"*32767, [ASSET]), ("folder", [ASSET]*1025),
                                   ("folder", ["\u00e9"*16384])):
            self.expected["parent_id"]=parent
            self.expected["ancestor_ids"]=ancestors
            self.assertIsNone(self.review())

    def test_bad_index_revision(self):
        for field, value in (("_seq_no",True),("_seq_no",-1),("_primary_term",0),("_index","")):
            with self.subTest(field=field):
                old=self.hit[field]
                self.hit[field]=value
                self.assertIsNone(self.review())
                self.hit[field]=old

    def test_token_binds_index_revision(self):
        old=self.review()
        self.hit["_seq_no"]+=1
        self.assertNotEqual(old,self.review())

    def test_token_binds_release_projection_and_prior(self):
        for key in ("release","projection_checksum","prior_id"):
            with self.subTest(key=key):
                old=self.review()
                self.kw[key]+="x"
                self.assertNotEqual(old,self.review())


class PriorTest(unittest.TestCase):
    def setUp(self):
        self.p=NS(tenant_id="t",id=PIPELINE,analysis_id="analysis")
        self.j=NS(id=PRIOR,tenant_id="t",entity_id=PIPELINE,entity_type="asset_pipeline",
            job_type="asset_index",status="failed",attempt_count=1,max_attempts=1,
            last_error_code="ElasticsearchV3RequestError",
            last_error_message="bulk indexing failed for 1 item(s)",
            completed_at=datetime.now(timezone.utc),claimed_by=None,claimed_at=None,
            lease_expires_at=None,concurrency_accounted=False,cancellation_requested=False,
            payload_json={"recovery":"search-failed-v1","pipeline_id":PIPELINE,"analysis_id":"analysis"})

    def test_exact_released_prior(self):
        self.assertTrue(prior_matches(self.j,self.p,PRIOR))

    def test_absent_or_different_prior(self):
        self.assertFalse(prior_matches(None,self.p,PRIOR))
        self.assertFalse(prior_matches(self.j,self.p,PIPELINE))

    def test_reject_unsafe_prior(self):
        for attr,value in (("tenant_id","other"),("entity_id","other"),("job_type","asset_analyze"),
            ("entity_type","asset"),("status","retry"),("attempt_count",0),("max_attempts",2),
            ("last_error_code","lease_expired"),("last_error_message","another reason"),
            ("completed_at",None),("claimed_by","worker"),("claimed_at",self.j.completed_at),
            ("lease_expires_at",self.j.completed_at),("concurrency_accounted",True),
            ("cancellation_requested",True),("payload_json",{})):
            with self.subTest(attr=attr):
                old=getattr(self.j,attr)
                setattr(self.j,attr,value)
                self.assertFalse(prior_matches(self.j,self.p,PRIOR))
                setattr(self.j,attr,old)

    def test_reject_wrong_payload_identity(self):
        for field in ("recovery","pipeline_id","analysis_id"):
            with self.subTest(field=field):
                self.j.payload_json[field]="wrong"
                self.assertFalse(prior_matches(self.j,self.p,PRIOR))
                self.setUp()

    def test_canonical_uuid(self):
        self.assertTrue(canonical_uuid(PIPELINE))
        for val in (None,1,"", "not uuid","{"+PIPELINE+"}"):
            self.assertFalse(canonical_uuid(val))

    def test_early_reject_before_runtime_import(self):
        for kwargs in ({"pipeline_id":"bad"},{"prior_id":"bad"},{"release":"bad"},
                       {"apply":True},{"apply":True,"review_token":"bad"}):
            args=dict(tenant_id="t",pipeline_id=PIPELINE,prior_id=PRIOR,release="a"*40,
                      read_index_document=None)
            args.update(kwargs)
            with self.subTest(kwargs=kwargs),self.assertRaises(ValueError):
                queue_reviewed_canary(None,None,**args)



class CampaignScopeTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import importlib.util
        root = Path(__file__).resolve().parents[1]
        spec = importlib.util.spec_from_file_location(
            "cam_canary_cli_unit",
            root / "apps/api/app/operations/search_failed_canary_cli.py",
        )
        cls.cli = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.cli)

    def setUp(self):
        from unittest.mock import patch
        self.tenant = "test-tenant"
        self.pairs = (
            ("00000000-0000-4000-8000-000000000011",
             "00000000-0000-4000-8000-000000000012"),
            ("00000000-0000-4000-8000-000000000021",
             "00000000-0000-4000-8000-000000000022"),
        )
        self.actual_digests = self.cli.CAMPAIGN_DIGESTS
        patcher = patch.object(self.cli, "CAMPAIGN_DIGESTS", frozenset(
            self.cli.campaign_digest(self.tenant, p, j) for p, j in self.pairs))
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_exact_two_reviewed_pairs(self):
        self.assertIsInstance(self.actual_digests, frozenset)
        self.assertEqual(len(self.actual_digests), 2)
        for digest in self.actual_digests:
            self.assertRegex(digest, r"^[0-9a-f]{64}$")
        for pipeline_id, prior_id in self.pairs:
            self.cli.require_campaign_pair(self.tenant, pipeline_id, prior_id)

    def test_digest_binds_canonical_json_triple(self):
        import hashlib
        import json
        pipeline_id, prior_id = self.pairs[0]
        expected = hashlib.sha256(json.dumps(
            [self.tenant, pipeline_id, prior_id],
            separators=(",", ":"), ensure_ascii=True).encode("ascii")).hexdigest()
        self.assertEqual(self.cli.campaign_digest(self.tenant, pipeline_id, prior_id), expected)

    def test_wrong_tenant_rejected(self):
        pipeline_id, prior_id = self.pairs[0]
        with self.assertRaisesRegex(ValueError, "outside_reviewed_campaign"):
            self.cli.require_campaign_pair("other-tenant", pipeline_id, prior_id)

    def test_other_valid_uuid_rejected(self):
        _, prior_id = self.pairs[0]
        with self.assertRaisesRegex(ValueError, "outside_reviewed_campaign"):
            self.cli.require_campaign_pair(self.tenant, PIPELINE, prior_id)

    def test_swapped_prior_ids_rejected(self):
        for (pipeline_id, _), (_, wrong_prior) in (self.pairs, self.pairs[::-1]):
            with self.assertRaisesRegex(ValueError, "outside_reviewed_campaign"):
                self.cli.require_campaign_pair(self.tenant, pipeline_id, wrong_prior)

    def test_campaign_manifest_immutable(self):
        with self.assertRaises(AttributeError):
            self.actual_digests.add("0" * 64)

    def test_malformed_scope_rejected(self):
        p, j = self.pairs[0]
        for tenant, pipeline, prior in ((None,p,j), ("",p,j), ("x"*129,p,j),
                                      (self.tenant,"invalid",j),
                                      (self.tenant,p,None)):
            with self.subTest(tenant=tenant, pipeline=pipeline, prior=prior), self.assertRaisesRegex(
                    ValueError, "outside_reviewed_campaign"):
                self.cli.require_campaign_pair(tenant,pipeline,prior)

    def test_cli_rejects_outside_cohort_before_runtime_import(self):
        for apply, verify in ((False, False), (True, False), (False, True)):
            args = NS(tenant=self.tenant, pipeline_id=PIPELINE,
                       prior_job_id=PRIOR, apply=apply, verify=verify)
            with self.subTest(apply=apply, verify=verify), self.assertRaisesRegex(
                    ValueError, "outside_reviewed_campaign"):
                self.cli.run(args)


if __name__=="__main__":
    unittest.main()
