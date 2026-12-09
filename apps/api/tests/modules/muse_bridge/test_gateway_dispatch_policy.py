"""Bounded dispatch selection; no real account or provider calls."""
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from app.modules.muse_bridge import command_queue as q, worker_accounts as a
from app.modules.render_resources import service as r

NOW=100000
ACCOUNTS=tuple(f"muse-{i:02d}" for i in range(1,5))
# Cross-suffix image bindings deliberately exercise explicit account identity.
WORKERS={(account, flow): (f"muse-image-{5-i:02d}" if flow=="image" else account)
         for i,account in enumerate(ACCOUNTS,1) for flow in ("image","video")}


class GatewayDispatchTests(TestCase):
    def setUp(self):
        self.blocked=set()
        self.inactive=set()
        def binding(env, tenant, worker, flow):
            assert tenant=="test"
            match=next((account for account in ACCOUNTS
                        if WORKERS[(account,flow)]==worker),None)
            return SimpleNamespace(account_id=match) if match and match not in self.inactive else None
        def gate(db, tenant, worker, flow, now, *, environ):
            assert tenant=="test" and now==NOW
            return "resource_busy" if (worker,flow) in self.blocked else None
        for mock in (patch.object(a,"gateway_claim_binding",side_effect=binding),
                     patch.object(r,"claim_block_reason",side_effect=gate)):
            mock.start()
            self.addCleanup(mock.stop)

    def offer(self, account, flow, job, age=0, priority=0, rerun=False):
        return q.DispatchOffer(account,WORKERS[(account,flow)],flow,job,NOW-age,priority,rerun)

    def plan(self, offers):
        return q.plan_gateway_dispatch(None,"test",offers,NOW,environ={})

    def test_all_four_flexible_accounts_can_fill_either_flow(self):
        for flow in ("image","video"):
            offers=[self.offer(account,flow,f"job-{i}",age=i)
                    for account in ACCOUNTS for i in range(5)]
            selected=self.plan(offers)
            self.assertEqual(len(selected),4)
            self.assertEqual({x.account_id for x in selected},set(ACCOUNTS))
            self.assertEqual({x.work_id for x in selected},{"job-1","job-2","job-3","job-4"})
            self.assertEqual({x.flow for x in selected},{flow})
            self.assertEqual(selected,self.plan(list(reversed(offers))))

    def test_constrained_work_gets_its_only_account_without_losing_rerun(self):
        offers=[self.offer(account,"image","rerun",rerun=True) for account in ACCOUNTS[:2]]
        offers += [self.offer(ACCOUNTS[0],"video","video-only"),
                   self.offer(ACCOUNTS[2],"video","video-2"),
                   self.offer(ACCOUNTS[3],"image","image-3")]
        selected=self.plan(offers)
        self.assertEqual(len(selected),4)
        self.assertEqual(selected[0].work_id,"rerun")
        self.assertEqual(selected[0].account_id,ACCOUNTS[1])
        self.assertEqual(len({x.key for x in selected}),4)

    def test_aging_prevents_new_reruns_from_starving_old_eligible_work(self):
        account=ACCOUNTS[0]
        old=self.offer(account,"video","old",age=3600)
        new=self.offer(account,"image","rerun",priority=2147483647,rerun=True)
        self.assertEqual(self.plan([new,old]),(old,))
        fresh=self.offer(account,"video","fresh",age=10,priority=100)
        self.assertEqual(self.plan([fresh,new]),(new,))

    def test_exact_binding_and_capacity_exclude_only_affected_accounts(self):
        self.inactive.add(ACCOUNTS[0])
        self.blocked.add((WORKERS[(ACCOUNTS[1],"image")],"image"))
        offers=[self.offer(a,"image",f"image-{a}") for a in ACCOUNTS]
        offers += [self.offer(ACCOUNTS[1],"video","video")]
        result=self.plan(offers)
        self.assertEqual({o.account_id for o in result},set(ACCOUNTS[1:]))
        self.assertEqual(next(o for o in result if o.account_id==ACCOUNTS[1]).flow,"video")
        forged=q.DispatchOffer(ACCOUNTS[0],WORKERS[(ACCOUNTS[3],"image")],
                               "image","wrong",NOW)
        self.assertEqual(self.plan([forged]),())

    def test_unresolved_and_missing_bindings_do_not_consume_capacity(self):
        self.blocked.update((WORKERS[(a,f)],f) for a in ACCOUNTS[:3] for f in ("image","video"))
        offers=[self.offer(a,"image","shared") for a in ACCOUNTS]
        self.assertEqual(self.plan(offers),(offers[-1],))
        self.inactive.add(ACCOUNTS[-1])
        self.assertEqual(self.plan(offers),())

    def test_bad_offers_fail_closed(self):
        one=self.offer(ACCOUNTS[0],"image","job")
        for offers in ([one,one],
                       [one,self.offer(ACCOUNTS[1],"image","job",age=5)],
                       [self.offer(ACCOUNTS[0],"video","job",rerun=True)],
                       [self.offer(ACCOUNTS[0],"image","job",age=-1)],
                       [one]*161):
            with self.subTest(offers=len(offers)), self.assertRaises(ValueError):
                self.plan(offers)


    def test_normalized_existing_poll_results_match_without_duplicate_jobs(self):
        from datetime import datetime,timezone
        import uuid
        command=str(uuid.uuid4())
        from app.modules.muse_bridge.story_lite import LITE_POLICY,LITE_OUTPUT,LITE_SOURCE
        from app.modules.muse_bridge.story_prompts import STORY_VERSION
        item={"commandId":command,"listingId":"123456789","artworkSha256":"a"*64,
              "attempts":0,"phase":"create_video","status":"pending",
              "createdAt":datetime.fromtimestamp(NOW-30,timezone.utc).isoformat(),
              "videoJobClaim":{"creativePolicy":LITE_POLICY,"body":{
                  "storyVersion":STORY_VERSION,"storyOutputContract":LITE_OUTPUT,
                  "storySourceContract":LITE_SOURCE}}}
        def poll(wire):
            return {"gatewayOfferProtocol":"CAM_MUSE_GATEWAY_OFFER_V1","gatewayOffers":wire}
        def video(a):
            return q.project_gateway_video_offers([item,{**item,"phase":"review_artwork"},
                   {**item,"status":"claimed"},{**item,"videoJobClaim":{"body":{
                       "storyOutputContract":"CAM_STORY_12S_TWO_TAKE_V1"}}}],
                   SimpleNamespace(account_id=a,
                   video_worker_id=WORKERS[(a,"video")]),NOW)
        def image(a):
            return [{"accountId":a,"workerId":WORKERS[(a,"image")],"flow":"image",
                     "workId":"rerun-image-test","readySince":NOW,"priority":100,"rerun":True}]
        payloads=[poll(video(a)) for a in ACCOUNTS]+[poll(image(a)) for a in ACCOUNTS]
        self.assertTrue(all(len(p["gatewayOffers"])==1 for p in payloads))
        result=q.plan_gateway_dispatch_from_polls(None,"test",payloads,NOW,environ={})
        self.assertEqual(len(result),2)
        self.assertEqual({x.flow for x in result},{"image","video"})
        self.assertNotEqual(result[0].account_id,result[1].account_id)
        self.assertTrue(result[0].rerun)
        with self.assertRaises(ValueError):
            q.plan_gateway_dispatch_from_polls(None,"test",[payloads[0],payloads[0]],NOW,environ={})
        malformed={**video(ACCOUNTS[0])[0],"commandId":str(uuid.uuid4())}
        with self.assertRaises(ValueError):
            q.plan_gateway_dispatch_from_polls(None,"test",[poll([malformed])],NOW,environ={})

class GatewayImageDiscoveryRaceTests(TestCase):
    """Mock-only race regressions; no database, renderer or account calls."""

    def test_fresh_candidate_ignores_only_exact_missing_picked_listing(self):
        from fastapi import HTTPException
        from app.modules.image_orchestrator import worker_driven as wd
        from unittest.mock import Mock
        db = Mock()
        who = SimpleNamespace(tenant="tenant-a", worker="muse-image-01")
        for status, detail in ((404, "image_candidate_not_found"),
                               (404, "different_missing_resource"),
                               (409, "source_revision_changed"),
                               (503, "storage_unavailable")):
            with self.subTest(status=status, detail=detail), patch.object(
                    wd.candidate_discovery, "inspect_worker_listing",
                    side_effect=HTTPException(status, detail)) as inspect:
                if detail == "image_candidate_not_found":
                    self.assertIsNone(wd.fresh_candidate(db, who, "1234567890"))
                else:
                    with self.assertRaises(HTTPException) as failure:
                        wd.fresh_candidate(db, who, "1234567890")
                    self.assertEqual((failure.exception.status_code,
                                      failure.exception.detail), (status, detail))
                inspect.assert_called_once_with(db, who.tenant, "1234567890")
        db.scalar.assert_not_called()

    def test_gateway_poll_skips_removed_picked_row_and_retains_other_offer(self):
        from datetime import datetime, timezone, timedelta
        from unittest.mock import Mock
        from app.modules.image_orchestrator import worker_driven as wd, slot_rerun as sr
        who = SimpleNamespace(tenant="tenant-a", worker="muse-image-01")
        now = datetime.fromtimestamp(NOW, timezone.utc)
        db = Mock()
        db.scalar.return_value = None
        missing, valid, later = "1234567890", "1234567891", "1234567892"
        item = {"artworkSha256": "a"*64, "sourceSha256": "b"*64,
                "sourceJobId": "job", "sourceAssetId": "asset"}
        db.get.side_effect = [None, SimpleNamespace(picked_at=now-timedelta(seconds=10))]
        with patch.object(wd, "gateway_offer_binding",
                          return_value=SimpleNamespace(account_id="muse-01")), \
             patch.object(sr, "ordered_pending", return_value=[]), \
             patch.object(wd, "retry_candidates", return_value=[]), \
             patch.object(wd, "GATEWAY_OFFER_SCAN_LIMIT", 2), \
             patch.object(wd, "candidate_keys", return_value=[missing, valid, later]), \
             patch.object(wd, "fresh_candidate",
                          return_value=(item, "title", "pack", None)):
            offers, cursor = wd.gateway_image_offers(db, who, now, set())
        self.assertEqual(cursor, valid)
        self.assertEqual(len(offers), 1)
        self.assertEqual(offers[0]["workId"], wd.new_offer_id(valid, item))
        self.assertEqual(offers[0]["readySince"], NOW-10)
        self.assertEqual(offers[0]["accountId"], "muse-01")
        self.assertEqual(offers[0]["workerId"], who.worker)
        db.commit.assert_not_called()
        db.add.assert_not_called()
