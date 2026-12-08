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
