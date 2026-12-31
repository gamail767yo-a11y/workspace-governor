from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from governor import Governor, Host, Session
from governor.continuity import ContinuityLedger, FixtureIdCodec
from governor.resource import AccountedTicket, HostObservation
from governor.resources import Owner, Resource, ResourceGovernor
from governor.telemetry import Architecture, FamilyObservation, HostIdentity, Lifecycle, ManagedFamilyBinding, OSName, ResourceSample
from governor.review_demo import FixtureReview, demo, record_context


class ReviewDemoTests(unittest.TestCase):
    def setUp(self):
        tmp=TemporaryDirectory(); self.addCleanup(tmp.cleanup)
        self.g=Governor.create(Path(tmp.name)/"fixture.db"); self.addCleanup(self.g.close)
        self.g.register_host(Host("a",2048,4,2)); self.g.register_host(Host("b",2048,4,2))
        self.row=self.g.enqueue(Session("a","repo","w","s","fixture","r",512,"interactive"))
        self.ledger=ContinuityLedger(); self.codec=FixtureIdCodec(b"fixture-test-key"+b"x"*16); self.resources=ResourceGovernor()
        self.review=FixtureReview(self.g,self.ledger,self.codec,self.resources)
        self.h=HostIdentity("a","epoch-"+"c"*32,OSName.LINUX,Architecture.X86_64,8192)
        self.owner=Owner("a","repo","common","w","s","fixture",1)
        self.refs=dict(worktree_ref="explicit-tree",run_ref="explicit-run",revision_ref="revision")
        self.receipt=record_context(self.ledger,self.codec,self.row,**self.refs,now_s=10)
        self.resources.observe_owner(self.owner,sequence=1,status="active",observed_at=10,ttl=200,now=10)
        self.resources.observe_occupancy(self.owner,Resource.workspace(),sequence=1,status="free",observed_at=10,ttl=200,now=10)
        self.sample=ResourceSample(self.h,1,10_000_000_000,4096,())
        self.obs=HostObservation("a",self.h.clock_epoch,10_000,8192,4096,0,0,0)

    def run_review(self,**kwargs):
        args=dict(host=self.h,sample=self.sample,registry=(),observation=self.obs,owner=self.owner,
            request_id="r",**self.refs,receipt_sha256=self.receipt,resources=(),now_ns=10_000_000_000,
            event_id="review-0",expected_processes=1)
        args.update(kwargs)
        return self.review.review(**args)

    def stopped_before_core(self,reason,**kwargs):
        old=self.g.snapshot()
        with patch.object(self.g,"admit",wraps=self.g.admit) as spy:
            got=self.run_review(**kwargs)
            spy.assert_not_called()
        self.assertEqual(got.status,"hold");self.assertEqual(got.reason,reason)
        self.assertFalse(got.core_invoked);self.assertFalse(got.authorized);self.assertEqual(self.g.snapshot(),old)

    def test_combined_78_pressure_storm_independent_host(self):
        s=demo();self.assertFalse(s["authorized"]);self.assertFalse(s["live_ready"])
        self.assertEqual(s["results"][0]["reason"],"pressure_memory_pressure_latched")
        self.assertFalse(s["results"][0]["core_invoked"])
        self.assertEqual(s["results"][1]["status"],"fixture_reserved")
        primary=[r for r in s["status"]["sessions"] if r["host_id"]=="primary"]
        self.assertEqual(len(primary),78); self.assertTrue(all(r["state"]=="pending" and r["reservation_id"] is None for r in primary))
        self.assertEqual(s["status"]["hosts"][0]["reserved_slots"],0)
        self.assertEqual(s["status"]["hosts"][1]["reserved_slots"],1)

    def test_unknown_advances_cursor_and_older_healthy_replay_never_admits(self):
        self.stopped_before_core("sensor_metrics_unknown",sample=replace(self.sample,sequence=2,observed_monotonic_ns=self.sample.observed_monotonic_ns+1,available_mib=None),now_ns=10_000_000_001)
        self.stopped_before_core("sensor_replay",event_id="review-retry",now_ns=10_000_000_002)

    def test_stale_sensor_never_invokes_core(self):
        self.stopped_before_core("sensor_stale",now_ns=41_000_000_000)

    def test_exact_scope_and_independent_counts(self):
        self.stopped_before_core("core_selected_identity_mismatch",owner=replace(self.owner,repo_id="foreign"))
        self.stopped_before_core("core_selected_identity_mismatch",request_id="unknown")
        self.stopped_before_core("host_wide_observation_missing_or_incoherent",observation=replace(self.obs,resident_processes=None))

    def test_stale_continuity_hash_or_revision(self):
        self.stopped_before_core("continuity_stale_or_mismatched_fixture",receipt_sha256="0"*64)
        fresh=replace(self.sample,sequence=2,observed_monotonic_ns=11_000_000_000)
        self.stopped_before_core("continuity_stale_or_mismatched_fixture",sample=fresh,observation=replace(self.obs,observed_ms=11000),now_ns=11_000_000_000,revision_ref="not-selected")

    def test_lease_collision_holds_before_core_invocation(self):
        another=Owner("a","repo","common","other-ws","other-s","fixture",1)
        port=Resource.port("tcp",8888)
        self.resources.observe_owner(another,sequence=1,status="active",observed_at=10,ttl=200,now=10)
        self.resources.observe_occupancy(another,Resource.workspace(),sequence=1,status="free",observed_at=10,ttl=200,now=10)
        self.resources.observe_occupancy(another,port,sequence=1,status="free",observed_at=10,ttl=200,now=10)
        result=self.resources.claim(another,(port,),request_id="other",ttl=120,now=10)
        self.assertEqual(result.status,"proposed")
        self.resources.observe_occupancy(self.owner,port,sequence=2,status="free",observed_at=10,ttl=200,now=10)
        self.stopped_before_core("resource_unresolved_resource_collision",resources=(port,))

    def test_selected_head_does_not_skip_to_pressure_fitting_request(self):
        # Make interactive streak hit bound with background aged and too large for
        # available pressure headroom; younger interactive must not be substituted.
        self.g.enqueue(Session("a","repo","big-w","big-s","fixture","big",2048))
        self.g.enqueue(Session("a","repo","other-w","other-s","fixture","new-interactive",32,"interactive"))
        for i in range(2): self.g.enqueue(Session("a","repo",f"fw-{i}",f"fs-{i}","fixture",f"fg-{i}",32,"interactive"))
        for i in range(3):
            d=self.g.admit("a",f"setup-{i}");self.g.start(d.request_id,d.reservation_id,f"start-{i}");self.g.settle(d.request_id,d.reservation_id,f"done-{i}",receipt="fixture_completed")
        self.stopped_before_core("core_selected_identity_mismatch",request_id="fg-1",owner=Owner("a","repo","common","fw-1","fs-1","fixture",1))
        row=next(r for r in self.g.snapshot()["sessions"] if r["request_id"]=="big")
        refs=dict(worktree_ref="big-tree",run_ref="big-run",revision_ref="big-rev")
        digest=record_context(self.ledger,self.codec,row,**refs,now_s=10)
        self.stopped_before_core("pressure_memory_reservation_cap",request_id="big",owner=Owner("a","repo","common","big-w","big-s","fixture",1),**refs,
            receipt_sha256=digest,sample=replace(self.sample,available_mib=3000),observation=replace(self.obs,available_memory_mib=3000))

    def second_request_fixture(self,*,first_started=False):
        first=self.run_review()
        self.assertEqual(first.status,"fixture_reserved")
        if first_started:
            self.g.start("r",first.reservation_id,"synthetic-ready")
        row=self.g.enqueue(Session("a","repo","w2","s2","fixture","r2",256,"background"))
        owner=Owner("a","repo","common","w2","s2","fixture",1)
        refs=dict(worktree_ref="w2-explicit",run_ref="r2-explicit",revision_ref="r2-revision")
        digest=record_context(self.ledger,self.codec,row,**refs,now_s=11)
        self.resources.observe_owner(owner,sequence=1,status="active",observed_at=11,ttl=200,now=11)
        self.resources.observe_occupancy(owner,Resource.workspace(),sequence=1,status="free",observed_at=11,ttl=200,now=11)
        b=ManagedFamilyBinding("a","repo","w","s","fixture","r",first.reservation_id,"family-"+"1"*32)
        return dict(owner=owner,request_id="r2",**refs,receipt_sha256=digest,registry=(b,),event_id="review-2"),b

    def test_unbound_pressure_ack_never_releases_starting_reservation(self):
        args,b=self.second_request_fixture()
        sample=ResourceSample(self.h,2,11_000_000_000,4096,(FamilyObservation(b,Lifecycle.STARTING,512,None),))
        obs=HostObservation("a",self.h.clock_epoch,11000,8192,4096,2,2,1)
        self.stopped_before_core("pressure_inflight_cap",**args,sample=sample,observation=obs,now_ns=11_000_000_000)
        ack=AccountedTicket(self.h.clock_epoch+":1",512,1,True)
        sample=replace(sample,sequence=3,observed_monotonic_ns=12_000_000_000)
        obs=replace(obs,observed_ms=12000,accounted_tickets=(ack,))
        self.stopped_before_core("unbound_pressure_accounting",**args,sample=sample,observation=obs,now_ns=12_000_000_000)
        sample=replace(sample,sequence=4,observed_monotonic_ns=13_000_000_000)
        obs=replace(obs,observed_ms=13000,accounted_tickets=())
        self.stopped_before_core("pressure_inflight_cap",**args,sample=sample,observation=obs,now_ns=13_000_000_000)
        self.assertEqual(self.g.snapshot()["hosts"][0]["starting_slots"],1)

    def test_core_reserved_cannot_be_observed_as_idle(self):
        args,b=self.second_request_fixture()
        sample=ResourceSample(self.h,2,11_000_000_000,4096,(FamilyObservation(b,Lifecycle.IDLE,512,None),))
        obs=HostObservation("a",self.h.clock_epoch,11000,8192,4096,1,1,0)
        self.stopped_before_core("managed_lifecycle_mismatch",**args,sample=sample,observation=obs,now_ns=11_000_000_000)

    def test_core_running_cannot_be_observed_as_starting(self):
        args,b=self.second_request_fixture(first_started=True)
        sample=ResourceSample(self.h,2,11_000_000_000,4096,(FamilyObservation(b,Lifecycle.STARTING,512,None),))
        obs=HostObservation("a",self.h.clock_epoch,11000,8192,4096,1,1,1)
        self.stopped_before_core("managed_lifecycle_mismatch",**args,sample=sample,observation=obs,now_ns=11_000_000_000)

    def test_common_fixture_timeline_rollback_holds_without_core_call(self):
        self.stopped_before_core("sensor_metrics_unknown",sample=replace(self.sample,available_mib=None))
        # Different physical host clock epochs need a future separate translator.
        # The single fixture owner uses one virtual supervisor timeline only.
        self.stopped_before_core("common_fixture_timeline_rollback",host=replace(self.h,host_id="b"),now_ns=1_000_000_000)

    def test_success_is_single_accounting_record_and_event_replay_held(self):
        with patch.object(self.g,"admit",wraps=self.g.admit) as spy:
            r=self.run_review();spy.assert_called_once_with("a","review-0")
            self.assertEqual(r.status,"fixture_reserved");self.assertFalse(r.authorized);self.assertFalse(r.live_ready)
            replay=self.run_review();self.assertEqual(replay.reason,"invalid_or_replayed_fixture_input")
            self.assertEqual(spy.call_count,1)
        ss=self.g.snapshot();self.assertEqual(ss["hosts"][0]["reserved_slots"],1);self.assertEqual(ss["sessions"][0]["reservation_id"],r.reservation_id)


if __name__=="__main__": unittest.main()
