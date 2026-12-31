"""Independent fixture regressions for deterministic host admission."""
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Barrier
import unittest

from governor import Governor, GovernorError, Host, Session
from governor.__main__ import demo


class CoreTests(unittest.TestCase):
    def setUp(self):
        self.temp=TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.path=Path(self.temp.name)/"fixture.sqlite3"
        self.g=Governor.create(self.path)
        self.addCleanup(self.g.close)
        self.g.register_host(Host("a",1024,4,2))
        self.g.register_host(Host("b",768,2,1))

    def session(self,i,*,host="a",workspace=None,session=None,memory=256,priority="background",repo="demo",provider="fixture",request=None):
        return Session(host,repo,workspace or f"ws-{i}",session or f"session-{i}",provider,request or f"req-{i}",memory,priority)

    def add(self,i,**kw):
        return self.g.enqueue(self.session(i,**kw))

    def launch(self,host,event):
        d=self.g.admit(host,event)
        self.assertEqual(d.decision,"reserved")
        self.assertFalse(d.authorized)
        return d

    def done(self,d,event):
        self.g.start(d.request_id,d.reservation_id,"start-"+event)
        return self.g.settle(d.request_id,d.reservation_id,"finish-"+event,receipt="fixture_completed")

    def host(self,host="a"):
        return next(h for h in self.g.snapshot()["hosts"] if h["host_id"]==host)

    def test_demo_contract(self):
        s=demo()
        self.assertEqual(s["schema"],"workspace-governor.status.v1")
        self.assertEqual((s["mode"],s["live_ready"],s["authorized"]),("offline_fixture",False,False))
        self.assertEqual(sum(r["request_id"].startswith("resume-") for r in s["sessions"]),78)
        self.assertEqual(Counter(r["state"] for r in s["sessions"]),{"pending":78,"running":3,"reserved":2})
        self.assertEqual([r["request_id"] for r in s["sessions"] if r["state"]=="reserved"],["resume-00","independent"])
        self.assertEqual(s,demo()) # deterministic bytes/identity across fresh fixture stores

    def test_78_resume_storm_is_bounded_and_drains_exactly_once(self):
        for i in range(78): self.add(i)
        reserved=[]
        while True:
            d=self.g.admit("a",f"admit-{len(reserved)}")
            if d.decision=="wait": break
            reserved.append(d)
        self.assertEqual(len(reserved),2)
        self.assertEqual(d.reason,"startup_wait")
        # No more than two startups and four total slots; no provider executed.
        for i,r in enumerate(reserved): self.g.start(r.request_id,r.reservation_id,f"start-{i}")
        for i in range(2): reserved.append(self.launch("a",f"more-{i}"))
        self.assertEqual(self.g.admit("a","wait-capacity").reason,"capacity_wait")
        self.assertEqual((self.host()["reserved_mib"],self.host()["reserved_slots"],self.host()["starting_slots"]),(1024,4,2))
        for i,r in enumerate(reserved):
            if i>=2: self.g.start(r.request_id,r.reservation_id,f"start-other-{i}")
            self.g.settle(r.request_id,r.reservation_id,f"settle-{i}",receipt="fixture_completed")
        for i in range(4,78):
            r=self.launch("a",f"drain-{i}"); reserved.append(r); self.done(r,f"drain-{i}")
        self.assertEqual([r.request_id for r in reserved],[f"req-{i}" for i in range(78)])
        self.assertEqual(len({r.reservation_id for r in reserved}),78)
        self.assertEqual(self.g.admit("a","empty").decision,"empty")
        self.assertEqual(Counter(r["state"] for r in self.g.snapshot()["sessions"]),{"completed":78})
        self.assertEqual(self.host()["reserved_mib"],0)

    def test_interactive_priority_with_bounded_background_wait(self):
        for i in range(5): self.add(i)
        for i in range(5,12): self.add(i,priority="interactive")
        seen=[]
        for i in range(12):
            d=self.launch("a",f"pick-{i}"); seen.append(d.request_id); self.done(d,f"pick-{i}")
        self.assertEqual(seen,["req-5","req-6","req-7","req-0","req-8","req-9","req-10","req-1","req-11","req-2","req-3","req-4"])
        self.assertLessEqual(self.host()["interactive_streak"],3)

    def test_fairness_barrier_allows_large_background_to_fit(self):
        self.add("big",memory=768)
        for i in range(4): self.add(i,memory=256,priority="interactive")
        a=self.launch("a","a0"); b=self.launch("a","a1")
        self.g.start(a.request_id,a.reservation_id,"sa"); self.g.start(b.request_id,b.reservation_id,"sb")
        c=self.launch("a","a2"); self.g.start(c.request_id,c.reservation_id,"sc")
        w=self.g.admit("a","no-bypass")
        self.assertEqual((w.decision,w.reason,w.request_id),("wait","fairness_wait","req-big"))
        # Another host not blocked by a's aged large head.
        self.add("other",host="b")
        self.assertEqual(self.launch("b","other").request_id,"req-other")
        self.g.settle(a.request_id,a.reservation_id,"fa",receipt="fixture_completed")
        self.assertEqual(self.g.admit("a","still-wait").reason,"fairness_wait")
        self.g.settle(b.request_id,b.reservation_id,"fb",receipt="fixture_completed")
        self.assertEqual(self.launch("a","now-big").request_id,"req-big")
        self.assertEqual(self.host()["reserved_mib"],1024)

    def test_streak_caps_with_interactive_only(self):
        for i in range(8):
            self.add(i,priority="interactive"); self.done(self.launch("a",f"a-{i}"),f"e-{i}")
        self.assertEqual(self.host()["interactive_streak"],3)
        self.add("bg"); self.add("fg",priority="interactive")
        self.assertEqual(self.launch("a","aged-first").request_id,"req-bg")

    def test_slot_limit_independent_of_memory(self):
        for i in range(5): self.add(i,memory=1)
        for i in range(4):
            r=self.launch("a",f"admit-{i}"); self.g.start(r.request_id,r.reservation_id,f"start-{i}")
        self.assertEqual(self.g.admit("a","slot-wait").reason,"slot_wait")
        self.assertEqual(self.host()["reserved_mib"],4)

    def test_impossible_demand_blocked_without_stopping_other_requests(self):
        self.assertEqual(self.add("impossible",memory=1025)["state"],"blocked")
        self.add("feasible",memory=1024)
        self.assertEqual(self.launch("a","ok").request_id,"req-feasible")
        self.assertEqual(self.host()["reserved_mib"],1024)

    def test_exact_request_replay_conflict_and_scope_binding(self):
        one=self.session("one",workspace="w",session="id")
        self.assertEqual(self.g.enqueue(one),self.g.enqueue(one))
        seq=self.g.snapshot()["sequence"]
        with self.assertRaises(GovernorError): self.g.enqueue(self.session("one",workspace="w",session="id",memory=257))
        with self.assertRaises(GovernorError): self.g.enqueue(self.session("two",workspace="w",session="id"))
        with self.assertRaises(GovernorError): self.g.enqueue(self.session("two",workspace="w",session="id",provider="foreign"))
        self.assertEqual(self.g.snapshot()["sequence"],seq)
        r=self.launch("a","first"); self.done(r,"first")
        with self.assertRaises(GovernorError): self.g.enqueue(self.session("two",workspace="w",session="id",repo="other"))
        fresh=self.g.enqueue(self.session("two",workspace="w",session="id"))
        self.assertEqual(fresh["state"],"pending")
        # Same textual IDs on a different host remain independent.
        self.add("other",host="b",workspace="w",session="id",repo="other",provider="foreign")
        self.assertEqual(self.launch("b","other-host").request_id,"req-other")

    def test_event_replay_does_not_reauthorize_or_allocate(self):
        self.add(0); self.add(1)
        r=self.launch("a","admit")
        start=self.g.start(r.request_id,r.reservation_id,"start")
        end=self.g.settle(r.request_id,r.reservation_id,"settle",receipt="fixture_completed")
        seq=self.g.snapshot()["sequence"]
        self.assertEqual(self.g.admit("a","admit"),r)
        self.assertEqual(self.g.start(r.request_id,r.reservation_id,"start"),start)
        self.assertEqual(self.g.settle(r.request_id,r.reservation_id,"settle",receipt="fixture_completed"),end)
        self.assertEqual(self.host()["reserved_slots"],0)
        self.assertEqual(self.g.snapshot()["sequence"],seq)
        with self.assertRaises(GovernorError): self.g.admit("b","admit")
        with self.assertRaises(GovernorError): self.g.settle(r.request_id,r.reservation_id,"settle",receipt="fixture_stopped")
        with self.assertRaises(GovernorError): self.g.start(r.request_id,r.reservation_id,"new-event")
        self.assertEqual(self.launch("a","fresh-admit").request_id,"req-1")

    def test_wait_replay_is_historical_after_capacity_frees(self):
        for i in range(3): self.add(i,memory=1024)
        first=self.launch("a","first"); wait=self.g.admit("a","blocked")
        self.assertEqual(wait.decision,"wait")
        self.g.settle(first.request_id,first.reservation_id,"stop-before-start",receipt="fixture_never_started")
        self.assertEqual(self.g.admit("a","blocked"),wait)
        self.assertEqual(self.launch("a","next").request_id,"req-1")

    def test_uncertainty_survives_reopen_and_keeps_capacity_held(self):
        self.add(0,memory=1024); self.add(1)
        r=self.launch("a","reserve")
        self.g.hold(r.request_id,r.reservation_id,"hold")
        with self.assertRaises(GovernorError): self.g.start(r.request_id,r.reservation_id,"stale-start")
        self.g.close(); self.g=Governor(self.path); self.addCleanup(self.g.close)
        self.assertEqual(self.host()["reserved_mib"],1024)
        self.assertEqual(self.g.admit("a","after-reopen").reason,"capacity_wait")
        with self.assertRaises(GovernorError): self.g.settle(r.request_id,r.reservation_id,"guess",receipt="unknown")
        with self.assertRaises(GovernorError): self.g.settle(r.request_id,"other","wrong",receipt="fixture_stopped")
        self.g.settle(r.request_id,r.reservation_id,"proof",receipt="fixture_never_started")
        self.assertEqual(self.launch("a","new").request_id,"req-1")

    def test_running_uncertainty_cannot_use_never_started_receipt(self):
        self.add(0); r=self.launch("a","r")
        self.g.start(r.request_id,r.reservation_id,"s")
        self.g.hold(r.request_id,r.reservation_id,"h")
        self.assertEqual(self.host()["reserved_slots"],1)
        with self.assertRaises(GovernorError): self.g.settle(r.request_id,r.reservation_id,"bad",receipt="fixture_never_started")
        self.g.settle(r.request_id,r.reservation_id,"stop",receipt="fixture_stopped")
        self.assertEqual(self.host()["reserved_slots"],0)

    def test_concurrent_claims_do_not_oversubscribe(self):
        for i in range(12): self.add(i)
        barrier=Barrier(8)
        def worker(i):
            with Governor(self.path) as g:
                barrier.wait(timeout=10)
                return g.admit("a",f"concurrent-{i}")
        with ThreadPoolExecutor(max_workers=8) as pool:
            results=list(pool.map(worker,range(8)))
        won=[r for r in results if r.decision=="reserved"]
        self.assertEqual({r.request_id for r in won},{"req-0","req-1"})
        self.assertEqual(len(won),2)
        self.assertEqual(self.host()["starting_slots"],2)
        self.assertEqual(self.host()["reserved_mib"],512)

    def test_concurrent_same_event_returns_same_historical_reservation(self):
        self.add(0); self.add(1)
        barrier=Barrier(2)
        def worker(_):
            with Governor(self.path) as g:
                barrier.wait(timeout=10); return g.admit("a","identical-event")
        with ThreadPoolExecutor(max_workers=2) as pool:
            one,two=pool.map(worker,range(2))
        self.assertEqual(one,two)
        self.assertEqual(self.host()["reserved_slots"],1)

    def test_immutable_host_config_and_no_unknown_host(self):
        self.assertEqual(self.g.register_host(Host("a",1024,4,2)),self.g.register_host(Host("a",1024,4,2)))
        with self.assertRaises(GovernorError): self.g.register_host(Host("a",2048,4,2))
        with self.assertRaises(GovernorError): self.add(0,host="missing")
        with self.assertRaises(GovernorError): self.g.admit("missing","missing")
        self.assertEqual(len(self.g.snapshot()["sessions"]),0)

    def test_bounds_and_identifiers(self):
        for args in [("host",True,1,1),("host",1,1,2),("/private/path",1,1,1),("x"*97,1,1,1)]:
            with self.subTest(args=args),self.assertRaises(GovernorError): Host(*args)
        for kw in ({"memory":True},{"memory":0},{"priority":"urgent"},{"workspace":"a/b"},{"request":"\n"}):
            with self.subTest(kw=kw),self.assertRaises(GovernorError): self.add(0,**kw)

    def test_read_only_status_does_not_mutate(self):
        self.add(0); self.launch("a","reserve")
        self.g.close()
        before=hashlib.sha256(self.path.read_bytes()).hexdigest()
        with Governor(self.path,read_only=True) as g:
            self.assertEqual(g.snapshot()["hosts"][0]["starting_slots"],1)
            with self.assertRaises(GovernorError): g.admit("a","not-allowed")
        self.assertEqual(hashlib.sha256(self.path.read_bytes()).hexdigest(),before)
        self.assertFalse(self.path.with_suffix(".sqlite3-journal").exists())

    def test_missing_truncated_and_schema_modified_stores_fail_closed(self):
        absent=self.path.parent/"missing.sqlite3"
        with self.assertRaises(GovernorError): Governor(absent)
        self.assertFalse(absent.exists())
        with self.assertRaises(GovernorError): Governor.create(self.path)
        self.g.close()
        with sqlite3.connect(self.path) as db:
            db.execute("DROP INDEX active_scope")
            db.execute("CREATE INDEX active_scope ON requests(host_id)")
        with self.assertRaises(GovernorError): Governor(self.path)
        self.path.write_bytes(b"")
        with self.assertRaises(GovernorError): Governor(self.path)
        self.assertEqual(self.path.stat().st_size,0)

    def test_invalid_persisted_event_cannot_return_live_grant(self):
        self.add(0); r=self.launch("a","r")
        self.g.close()
        with sqlite3.connect(self.path) as db:
            data=json.loads(db.execute("SELECT result FROM events WHERE event_id='r'").fetchone()[0]); data["authorized"]=True
            db.execute("UPDATE events SET result=? WHERE event_id='r'",(json.dumps(data),))
        with Governor(self.path) as g:
            with self.assertRaises(GovernorError): g.admit("a","r")
            self.assertEqual(g.snapshot()["sessions"][0]["reservation_id"],r.reservation_id)

    def test_cross_receipt_replay_binds_exact_admission_event(self):
        self.add(0); self.add(1)
        first=self.launch("a","r1"); second=self.launch("a","r2")
        self.g.close()
        with sqlite3.connect(self.path) as db:
            old=json.loads(db.execute("SELECT result FROM events WHERE event_id='r1'").fetchone()[0])
            replacement=json.loads(db.execute("SELECT result FROM events WHERE event_id='r2'").fetchone()[0]); replacement["sequence"]=old["sequence"]
            db.execute("UPDATE events SET result=? WHERE event_id='r1'",(json.dumps(replacement),))
        with Governor(self.path) as g:
            with self.assertRaises(GovernorError): g.admit("a","r1")
            self.assertEqual(g.admit("a","r2"),second)
            self.assertEqual({x["reservation_id"] for x in g.snapshot()["sessions"]},{first.reservation_id,second.reservation_id})

    def test_settlement_replay_never_confuses_completed_and_released(self):
        self.add(0); r=self.launch("a","r")
        self.g.settle(r.request_id,r.reservation_id,"release",receipt="fixture_never_started")
        self.g.close()
        with sqlite3.connect(self.path) as db:
            data=json.loads(db.execute("SELECT result FROM events WHERE event_id='release'").fetchone()[0]); data["state"]="completed"
            db.execute("UPDATE events SET result=? WHERE event_id='release'",(json.dumps(data),))
        with Governor(self.path) as g:
            with self.assertRaises(GovernorError): g.settle(r.request_id,r.reservation_id,"release",receipt="fixture_never_started")
            self.assertEqual(g.snapshot()["sessions"][0]["state"],"released")

    def test_cli_demo_and_status(self):
        command=[sys.executable,"-B","-m","governor"]
        result=subprocess.run(command+["demo"],capture_output=True,text=True,check=True,timeout=10)
        self.assertEqual(json.loads(result.stdout),demo())
        result=subprocess.run(command+["status",str(self.path)],capture_output=True,text=True,check=True,timeout=10)
        self.assertEqual(json.loads(result.stdout),self.g.snapshot())
        absent=self.path.parent/"nonexistent"
        result=subprocess.run(command+["status",str(absent)],capture_output=True,text=True,timeout=10)
        self.assertEqual(result.returncode,2); self.assertFalse(absent.exists())


if __name__=="__main__": unittest.main()
