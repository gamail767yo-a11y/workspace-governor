"""Synthetic selected exports only, no provider/host discovery."""
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from hashlib import sha256
import json
import unittest
from unittest.mock import patch

from governor.continuity import (ContinuityLedger, ContinuityError, FixtureIdCodec,
                                 fixture_id, make_receipt, TARGET_FIELDS,
                                 _json)


def target(seed=1, *, provider="fixture", host=None, request=None, run=None, revision=None):
    ids = {field: fixture_id(field, seed) for field in TARGET_FIELDS if field != "provider"}
    for field, n in (("host_id", host), ("request_id", request), ("run_id", run), ("revision_id", revision)):
        if n is not None:
            ids[field] = fixture_id(field, n)
    ids["provider"] = provider
    return ids


def source(seed=1, seq=1, *, epoch=None, kind="selected_export", export=None):
    return {"source_type": kind, "source_session_id": fixture_id("source_session_id", seed),
            "source_epoch_id": fixture_id("source_epoch_id", seed if epoch is None else epoch),
            "export_id": fixture_id("export_id", seed if export is None else export),
            "source_seq": seq}


def start(seed=1, *, t=None, state="pending", observed_at=100):
    return make_receipt(target=target(seed) if t is None else t, source=source(seed),
                        seq=1, previous_sha256=None, observed_at=observed_at, kind="session_open",
                        state=state, location_id=fixture_id("location_id", seed))


def next_event(previous, *, kind="heartbeat", state=None, t=None, src=None, loc=None,
               change=None, age=1, seq=None, previous_hash=None):
    next_source = deepcopy(previous["source"])
    next_source["source_seq"] += 1
    return make_receipt(target=previous["target"] if t is None else t,
                        source=next_source if src is None else src,
                        seq=previous["seq"]+1 if seq is None else seq,
                        previous_sha256=previous["receipt_sha256"] if previous_hash is None else previous_hash,
                        observed_at=previous["observed_at"]+age, kind=kind,
                        state=previous["state"] if state is None else state,
                        location_id=previous["location_id"] if loc is None else loc,
                        change=change)


def reseal_export(doc):
    payload = {k: v for k, v in doc.items() if k != "inventory_sha256"}
    return _json({**payload, "inventory_sha256": sha256(_json(payload)).hexdigest()})


class ContinuityTests(unittest.TestCase):
    def setUp(self):
        self.l = ContinuityLedger()

    def code(self, code, fn):
        with self.assertRaises(ContinuityError) as caught:
            fn()
        self.assertEqual(caught.exception.code, code)
        self.assertEqual(str(caught.exception), code)

    def test_core_fixture_codec_domain_separation_and_no_raw_identifiers(self):
        idc = FixtureIdCodec(b"k"*32)
        core = {"host_id":"atlas-a","repo_id":"demo-repo","workspace_id":"work-00",
                "session_id":"tokenLike:fakeSecret_1234","request_id":"resume-00","provider":"fixture"}
        t = idc.core_target(core,worktree_ref="worktree-explicit",run_ref="run-explicit",revision_ref="rev-explicit")
        same = idc.core_target(core,worktree_ref="worktree-explicit",run_ref="run-explicit",revision_ref="rev-explicit")
        self.assertEqual(t,same)
        self.assertNotEqual(idc.reference("host_id","same"),idc.reference("session_id","same"))
        self.assertNotEqual(idc.reference("host_id","same"),FixtureIdCodec(b"x"*32).reference("host_id","same"))
        self.l.append(start(t=t))
        data, _ = self.l.export()
        for raw in (core["host_id"],core["repo_id"],core["workspace_id"],core["session_id"],core["request_id"],
                    "worktree-explicit","run-explicit","rev-explicit"):
            self.assertNotIn(raw.encode(),data)
        self.code("invalid_canonical_reference",lambda:idc.reference("location_id","/Users/example/private/file"))
        self.code("unknown_identity",lambda:idc.core_target({**core,"user_text":"never echo"},
                         worktree_ref="a",run_ref="b",revision_ref="c"))
        self.code("unknown_identity",lambda:idc.core_target({**core,"provider":"unknownVendorToken"},
                         worktree_ref="a",run_ref="b",revision_ref="c"))

    def test_duplicate_workspace_and_session_basenames_across_hosts_are_distinct(self):
        # Same canonical selected labels outside host identity, no paths read.
        idc=FixtureIdCodec(b"a"*32)
        fields={"repo_id":"same-repo","workspace_id":"same-basename","session_id":"same-session",
                "request_id":"same-request","provider":"fixture"}
        first=idc.core_target({**fields,"host_id":"host-one"},worktree_ref="same-name",run_ref="run",revision_ref="rev")
        second=idc.core_target({**fields,"host_id":"host-two"},worktree_ref="same-name",run_ref="run",revision_ref="rev")
        self.l.append(start(t=first))
        self.l.append(start(t=second))
        self.assertEqual(self.l.snapshot(now=100)["session_count"],2)
        one=self.l.check_target(first); two=self.l.check_target(second)
        self.assertEqual(one["status"],"known_current_fixture")
        self.assertNotEqual(one["receipt_sha256"],two["receipt_sha256"])
        self.assertFalse(one["merge_allowed"])

    def test_exact_replay_idempotent_and_conflicting_same_seq_rejected(self):
        first=start()
        self.assertEqual(self.l.append(first).status,"appended")
        self.assertEqual(self.l.append(deepcopy(first)).status,"duplicate")
        conflict=start(observed_at=101)
        self.code("conflicting_replay",lambda:self.l.append(conflict))
        self.assertEqual(self.l.snapshot(now=100)["receipt_count"],1)

    def test_out_of_order_gap_fork_corruption_and_stale_time(self):
        first=start()
        r2=next_event(first,kind="state",state="running")
        r3=next_event(r2)
        self.code("sequence_gap",lambda:self.l.append(r2))
        self.l.append(first)
        self.code("sequence_gap",lambda:self.l.append(r3))
        wrong_link=next_event(first,previous_hash="f"*64)
        self.code("chain_fork",lambda:self.l.append(wrong_link))
        wrong_src=next_event(first,src=source(seq=3))
        self.code("source_sequence_gap",lambda:self.l.append(wrong_src))
        old=next_event(first,age=-1)
        self.code("stale_observation",lambda:self.l.append(old))
        damaged=deepcopy(r2); damaged["state"]="blocked"
        self.code("corrupt_receipt",lambda:self.l.append(damaged))
        self.assertEqual(self.l.snapshot(now=101)["receipt_count"],1)
        self.l.append(r2); self.l.append(r3)
        self.assertEqual(self.l.snapshot(now=103)["receipt_count"],3)

    def test_unknown_identity_no_merge_and_untrusted_values_not_echoed(self):
        t=target(); t["repo_id"]="/Users/example/private/file"
        self.code("unknown_identity",lambda:start(t=t))
        self.assertEqual(self.l.check_target(t)["status"],"unknown_identity")
        self.assertFalse(self.l.check_target(t)["merge_allowed"])
        self.assertFalse(self.l.check_target({})["merge_allowed"])
        unknown=target(provider="unknown")
        self.l.append(start(t=unknown,state="running"))
        self.assertEqual(self.l.snapshot(now=101)["sessions"][0]["liveness"],"unknown_identity")
        self.assertEqual(self.l.check_target(unknown)["status"],"unknown_identity")
        self.assertEqual(self.l.snapshot(now=101)["real_tasks_verified"],0)

    def test_location_remap_explicit_old_location_and_operator_source(self):
        r=start(); self.l.append(r)
        newloc=fixture_id("location_id",2)
        self.code("unapproved_location_change",lambda:self.l.append(next_event(r,loc=newloc)))
        change={"prior_location_id":r["location_id"]}
        self.code("invalid_path_remap",lambda:self.l.append(next_event(r,kind="path_remap",loc=newloc,change=change)))
        src=source(seq=2,kind="operator_fixture")
        wrong={"prior_location_id":fixture_id("location_id",3)}
        self.code("invalid_path_remap",lambda:self.l.append(next_event(r,kind="path_remap",loc=newloc,src=src,change=wrong)))
        mapped=next_event(r,kind="path_remap",loc=newloc,src=src,change=change)
        self.l.append(mapped)
        row=self.l.snapshot(now=102)["sessions"][0]
        self.assertEqual(row["target"],r["target"])
        self.assertEqual(row["location_id"],newloc)
        self.assertEqual(row["user_receipts"],0)
        self.code("unapproved_location_change",lambda:self.l.append(next_event(mapped,loc=r["location_id"])))

    def test_revision_update_invalidates_prior_target_and_rejects_unannounced_revision(self):
        r=start(state="running"); self.l.append(r)
        new=target(revision=2)
        self.code("stale_target",lambda:self.l.append(next_event(r,t=new)))
        prev={"prior_revision_id":r["target"]["revision_id"]}
        revised=next_event(r,t=new,kind="revision",change=prev)
        self.l.append(revised)
        self.assertEqual(self.l.check_target(r["target"])["status"],"stale_or_mismatched_target")
        self.assertEqual(self.l.check_target(new)["status"],"known_current_fixture")
        self.assertFalse(self.l.check_target(new)["merge_allowed"])
        self.code("stale_target",lambda:self.l.append(next_event(revised,t=r["target"])))

    def test_wrong_repo_worktree_provider_and_source_session_cannot_rebind(self):
        r=start(); self.l.append(r)
        for key,value in (("repo_id",fixture_id("repo_id",2)),("worktree_id",fixture_id("worktree_id",2)),
                          ("provider","opencode")):
            with self.subTest(key=key):
                changed={**r["target"],key:value}
                self.code("identity_mismatch",lambda:self.l.append(next_event(r,t=changed)))
        changed=source(seq=2)
        changed["source_session_id"]=fixture_id("source_session_id",2)
        self.code("identity_mismatch",lambda:self.l.append(next_event(r,src=changed)))
        self.assertEqual(self.l.snapshot(now=101)["receipt_count"],1)

    def test_explicit_source_epoch_handoff_and_old_epoch_rejected(self):
        r=start(); self.l.append(r)
        self.code("source_epoch_conflict",lambda:self.l.append(next_event(r,src=source(seq=2,epoch=2))))
        change={"prior_source_epoch_id":r["source"]["source_epoch_id"]}
        e=next_event(r,kind="source_handoff",src=source(seq=1,epoch=2,kind="operator_fixture"),change=change)
        self.l.append(e)
        self.assertEqual(self.l.append(r).status,"duplicate")
        self.code("source_epoch_conflict",lambda:self.l.append(next_event(e,src=source(seq=2))))
        prior={"prior_source_epoch_id":e["source"]["source_epoch_id"]}
        self.code("source_epoch_conflict",lambda:self.l.append(next_event(e,kind="source_handoff",
                   src=source(seq=1,kind="operator_fixture"),change=prior)))
        h=next_event(e,src=source(seq=2,epoch=2))
        self.l.append(h)
        self.assertEqual(self.l.snapshot(now=103)["sessions"][0]["source"]["source_epoch_id"],e["source"]["source_epoch_id"])

    def test_maintenance_does_not_fake_user_liveness_or_completion(self):
        first=start(state="running"); self.l.append(first)
        self.assertEqual(self.l.snapshot(now=101)["sessions"][0]["liveness"],"unknown_user_receipt")
        h=next_event(first); self.l.append(h)
        self.assertEqual(self.l.snapshot(now=102,stale_after=30)["sessions"][0]["liveness"],"recent_user_receipt")
        m=next_event(h,kind="maintenance",age=100); self.l.append(m)
        snap=self.l.snapshot(now=201,stale_after=30); row=snap["sessions"][0]
        self.assertEqual(row["liveness"],"stale_user_receipt")
        self.assertEqual(row["last_user_receipt_at"],h["observed_at"])
        self.assertEqual(snap["user_receipts"],1)
        self.assertEqual(snap["maintenance_receipts"],1)
        self.assertEqual(snap["completed_fixture_runs"],0)
        self.code("invalid_state_transition",lambda:self.l.append(next_event(m,kind="maintenance",state="completed")))
        self.assertEqual(self.l.snapshot(now=100)["sessions"][0]["liveness"],"clock_before_receipt")

    def test_interruption_resume_explicit_new_run_old_target_blocked(self):
        r=start(state="running"); self.l.append(r)
        interrupted=next_event(r,kind="state",state="interrupted")
        self.l.append(interrupted)
        self.assertEqual(self.l.snapshot(now=102)["sessions"][0]["liveness"],"interrupted_fixture")
        self.code("terminal_state",lambda:self.l.append(next_event(interrupted)))
        new=target(request=2,run=2,revision=2)
        change={"prior_run_id":r["target"]["run_id"],"prior_request_id":r["target"]["request_id"],
                "prior_revision_id":r["target"]["revision_id"]}
        resumed=next_event(interrupted,kind="next_run",state="pending",t=new,change=change)
        self.l.append(resumed)
        self.assertEqual(self.l.check_target(r["target"])["status"],"stale_or_mismatched_target")
        self.assertEqual(self.l.snapshot(now=103)["sessions"][0]["last_user_receipt_at"],None)
        self.assertFalse(self.l.check_target(new)["merge_allowed"])
        self.code("stale_target",lambda:self.l.append(next_event(resumed,t=r["target"])))
        running=next_event(resumed,kind="state",state="running"); self.l.append(running)
        complete=next_event(running,kind="state",state="completed"); self.l.append(complete)
        self.assertEqual(self.l.snapshot(now=105)["completed_fixture_runs"],1)
        self.assertEqual(self.l.snapshot(now=105)["real_tasks_verified"],0)

    def test_completed_baseline_not_a_work_receipt_and_immutable_input(self):
        r=start(state="completed"); target_before=deepcopy(r["target"])
        self.l.append(r)
        r["target"]["request_id"]=fixture_id("request_id",2)
        snap=self.l.snapshot(now=100)
        self.assertEqual(snap["completed_fixture_runs"],0)
        self.assertEqual(snap["sessions"][0]["target"],target_before)
        snap["sessions"][0]["target"]["provider"]="opencode"
        self.assertEqual(self.l.snapshot(now=100)["sessions"][0]["target"],target_before)

    def test_roundtrip_complete_truncated_and_reordered_exports(self):
        r=start(state="running"); h=next_event(r); self.l.append(r); self.l.append(h)
        encoded,digest=self.l.export()
        restored=ContinuityLedger.from_export(encoded,expected_inventory_sha256=digest)
        self.assertEqual(restored.snapshot(now=102),self.l.snapshot(now=102))
        self.assertEqual(restored.export(),(encoded,digest))
        doc=json.loads(encoded)
        truncated=deepcopy(doc); truncated["receipts"].pop()
        self.code("inventory_mismatch",lambda:ContinuityLedger.from_export(_json(truncated)))
        # An attacker can rehash their own shortened document; only an
        # independent expected digest detects its complete replacement.
        resealed=reseal_export(truncated)
        self.assertEqual(ContinuityLedger.from_export(resealed).snapshot(now=102)["receipt_count"],1)
        self.code("inventory_mismatch",lambda:ContinuityLedger.from_export(resealed,expected_inventory_sha256=digest))
        dup=deepcopy(doc); dup["receipts"].append(deepcopy(h))
        self.code("duplicate_export_receipt",lambda:ContinuityLedger.from_export(reseal_export(dup)))
        reordered=deepcopy(doc); reordered["receipts"].reverse()
        self.code("sequence_gap",lambda:ContinuityLedger.from_export(reseal_export(reordered)))
        bad=b'{"schema":1,"schema":1}'
        self.code("duplicate_json_key",lambda:ContinuityLedger.from_export(bad))

    def test_nonfixture_and_unstructured_payloads_rejected_without_leak(self):
        r=start(); r["simulated"]=False
        self.code("fixture_only",lambda:self.l.append(r))
        r=start(); r["raw_provider_prompt"]="SECRET_PATH"
        self.code("invalid_receipt_shape",lambda:self.l.append(r))
        self.code("invalid_export",lambda:ContinuityLedger.from_export("untrusted"))
        self.code("invalid_export",lambda:ContinuityLedger.from_export(b"x"* (32*1024*1024+1)))
        self.assertEqual(self.l.snapshot(now=101)["receipt_count"],0)

    def test_250_sessions_snapshot_and_exact_replay(self):
        for i in range(250):
            r=start(seed=i,state="running"); self.l.append(r)
            h=next_event(r); self.l.append(h)
            self.assertEqual(self.l.append(h).status,"duplicate")
        snap=self.l.snapshot(now=102)
        self.assertEqual(snap["session_count"],250)
        self.assertEqual(snap["receipt_count"],500)
        self.assertEqual(snap["user_receipts"],250)
        self.assertEqual(sum(row["liveness"]=="recent_user_receipt" for row in snap["sessions"]),250)
        data,digest=self.l.export()
        restored=ContinuityLedger.from_export(data,expected_inventory_sha256=digest)
        self.assertEqual(restored.snapshot(now=102),snap)

    def test_target_returning_to_old_revision_needs_new_receipt_and_fresh_liveness(self):
        first=start(state="running"); self.l.append(first)
        heartbeat=next_event(first); self.l.append(heartbeat)
        self.assertEqual(self.l.snapshot(now=102)["sessions"][0]["liveness"],"recent_user_receipt")
        new=target(revision=2)
        revised=next_event(heartbeat,t=new,kind="revision",
                           change={"prior_revision_id":first["target"]["revision_id"]})
        self.l.append(revised)
        row=self.l.snapshot(now=103)["sessions"][0]
        self.assertEqual(row["liveness"],"unknown_user_receipt")
        self.assertIsNone(row["last_user_receipt_sha256"])
        back=next_event(revised,t=first["target"],kind="revision",
                        change={"prior_revision_id":new["revision_id"]})
        self.l.append(back)
        result=self.l.check_target(first["target"],expected_receipt_sha256=heartbeat["receipt_sha256"])
        self.assertEqual(result["status"],"stale_receipt"); self.assertFalse(result["merge_allowed"])
        result=self.l.check_target(first["target"],expected_receipt_sha256=back["receipt_sha256"])
        self.assertTrue(result["exact_receipt_matched"]); self.assertFalse(result["merge_allowed"])
        hb=next_event(back); self.l.append(hb)
        row=self.l.snapshot(now=105)["sessions"][0]
        self.assertEqual(row["last_user_receipt_sha256"],hb["receipt_sha256"])
        self.assertEqual(row["last_user_source"],hb["source"])

    def test_capacities_fail_closed_and_no_hidden_partial_contents(self):
        with patch("governor.continuity.MAX_SESSIONS",1):
            self.l.append(start())
            self.code("session_capacity",lambda:self.l.append(start(seed=2)))
        with patch("governor.continuity.MAX_RECEIPTS",1):
            self.code("receipt_capacity",lambda:self.l.append(next_event(start())))
            self.assertEqual(self.l.append(start()).status,"duplicate")
        self.assertEqual(self.l.snapshot(now=101)["receipt_count"],1)
        with patch("governor.continuity.MAX_EXPORT_BYTES",2):
            self.code("export_capacity",self.l.export)

    def test_concurrent_same_receipt_exactly_once(self):
        r=start()
        with ThreadPoolExecutor(max_workers=8) as pool:
            results=list(pool.map(lambda _:self.l.append(r),range(16)))
        self.assertEqual(sum(r.status=="appended" for r in results),1)
        self.assertEqual(sum(r.status=="duplicate" for r in results),15)
        self.assertEqual(self.l.snapshot(now=100)["receipt_count"],1)


if __name__ == "__main__":
    unittest.main()
