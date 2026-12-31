"""All observations and tickets here are offline synthetic fixtures."""
from dataclasses import replace
import random
import unittest

from governor.resource import (
    MAX_DISPATCHES, MAX_QUEUE, AccountedTicket, GovernorState, HostObservation,
    Limits, ResumeRequest, UnstartedReceipt, plan_resumes, release_unstarted,
)

HOST, EPOCH = "fixture-host", "fixture-epoch"


def state(**limits):
    return GovernorState(HOST, EPOCH, Limits(**limits))


def host(now, free=16384, active=0, resident=0, starting=0, accounted=(), **kwargs):
    return HostObservation(HOST, EPOCH, now, 24576, free, active, resident, starting,
                           tuple(accounted), **kwargs)


def request(rid, queued=0, memory=1536, processes=1, interactive=False):
    return ResumeRequest(rid, queued, memory, processes, interactive)


def accounted(t):
    return AccountedTicket(t.ticket_id, t.reserved_memory_mib, t.reserved_processes, True)


def reason(plan, rid):
    return next(d.reason for d in plan.deferred if d.request_id == rid)


def burst_fixture():
    """78 requests as motivated by Orca #73080, not measured Orca execution."""
    s = state()
    qs = [request(f"r{i:02}", interactive=(i >= 74)) for i in range(78)]
    low = plan_resumes(s, host(0, free=1024), qs, now_ms=0)
    assert not low.tickets and low.hold_reason == "memory_pressure_latched"
    s = low.state
    running = []
    granted = []
    peak_active = peak_resident = peak_starting = 0
    min_effective_free = 24576
    final_time = 0
    for now in range(5000, 900_000, 5000):
        running = [t for t in running if now - t.issued_ms < 15_000]
        starting = [t for t in running if now - t.issued_ms < 3000]
        settled = [t for t in running if t not in starting]
        # Complete synthetic accounting: peak reservations are included in the
        # same aggregate memory/process sample, with no real host IO.
        sample = host(now, free=18_432 - sum(t.reserved_memory_mib for t in running),
                      active=len(running), resident=sum(t.reserved_processes for t in running),
                      starting=len(starting), accounted=map(accounted, settled))
        p = plan_resumes(s, sample, qs, now_ms=now)
        s = p.state
        running.extend(p.tickets)
        granted.extend(t.request_id for t in p.tickets)
        peak_active = max(peak_active, p.effective_active_agents)
        peak_resident = max(peak_resident, p.effective_resident_processes)
        peak_starting = max(peak_starting, p.effective_starting_agents)
        min_effective_free = min(min_effective_free, p.effective_available_mib)
        final_time = now
        if len(granted) == len(qs) and not running:
            break
    return dict(granted=granted, peak_active=peak_active, peak_resident=peak_resident,
                peak_starting=peak_starting, min_effective_free=min_effective_free,
                final_ms=final_time, remaining=len(running), initial_holds=len(low.deferred))


class ResourceTests(unittest.TestCase):
    def test_78_recovery_burst_no_loss_no_duplicate(self):
        m = burst_fixture()
        self.assertEqual(m["initial_holds"], 78)
        self.assertEqual(len(m["granted"]), 78)
        self.assertEqual(len(set(m["granted"])), 78)
        self.assertEqual(m["remaining"], 0)
        self.assertLessEqual(m["peak_active"], 4)
        self.assertLessEqual(m["peak_resident"], 6)
        self.assertLessEqual(m["peak_starting"], 2)
        self.assertGreaterEqual(m["min_effective_free"], 2048)
        self.assertEqual(m["granted"][:3], ["r74", "r75", "r00"])

    def test_pressure_hysteresis(self):
        p = plan_resumes(state(), host(0, free=2048), [request("a")], now_ms=0)
        self.assertTrue(p.state.pressure_latched)
        self.assertEqual(p.hold_reason, "memory_pressure_latched")
        p = plan_resumes(p.state, host(1, free=2559), [request("a", memory=1)], now_ms=1)
        self.assertTrue(p.state.pressure_latched)
        self.assertFalse(p.tickets)
        p = plan_resumes(p.state, host(2, free=2560), [request("a", memory=512)], now_ms=2)
        self.assertFalse(p.state.pressure_latched)
        self.assertEqual(p.effective_available_mib, 2048)
        self.assertEqual(len(p.tickets), 1)

    def test_same_sample_does_not_issue_duplicate_or_overreserve(self):
        s, sample = state(), host(0, free=4096)
        qs = [request("a"), request("b")]
        p = plan_resumes(s, sample, qs, now_ms=0)
        self.assertEqual([t.request_id for t in p.tickets], ["a"])
        self.assertEqual(reason(p, "b"), "memory_reservation_cap")
        p2 = plan_resumes(p.state, sample, qs, now_ms=0)
        self.assertFalse(p2.tickets)
        self.assertEqual(reason(p2, "a"), "already_dispatched")
        self.assertEqual(p2.effective_available_mib, 2560)
        self.assertEqual(plan_resumes(s, sample, qs, now_ms=0), p)  # pure preview
        self.assertEqual(p.mode, "fixture_preview_only")

    def test_ramp_is_rolling_and_receipt_does_not_refund_start(self):
        s = state(inflight_cap=4, max_starts_per_window=2)
        p = plan_resumes(s, host(0), [request("a"), request("b"),request("c")], now_ms=0)
        self.assertEqual(len(p.tickets), 2)
        self.assertEqual(reason(p, "c"), "start_ramp")
        for t in p.tickets:
            r = release_unstarted(p.state, UnstartedReceipt(HOST, EPOCH, t.ticket_id, t.request_id, 1, True), now_ms=1)
            self.assertTrue(r.released)
            p = replace(p, state=r.state)
        p2 = plan_resumes(p.state, host(4999), [request("c")], now_ms=4999)
        self.assertEqual(p2.hold_reason, "start_ramp")
        p3 = plan_resumes(p2.state, host(5000), [request("c")], now_ms=5000)
        self.assertEqual(len(p3.tickets), 1)

    def test_unmanaged_counts_respected(self):
        for active, resident, starting, expected in [(4, 4, 0, "active_cap"),
                (2, 6, 0, "resident_cap"), (3, 3, 2, "inflight_cap")]:
            with self.subTest(expected=expected):
                p = plan_resumes(state(), host(0, active=active, resident=resident, starting=starting),
                                 [request("a")], now_ms=0)
                self.assertFalse(p.tickets)
                self.assertEqual(reason(p, "a"), expected)
        p = plan_resumes(state(), host(0, active=1, resident=5),
                         [request("large", processes=2), request("small")], now_ms=0)
        self.assertEqual([t.request_id for t in p.tickets], ["small"])
        self.assertEqual(reason(p, "large"), "process_reservation_cap")

    def test_unknown_estimate_does_not_block_known_request(self):
        p = plan_resumes(state(), host(0), [request("a", memory=None), request("b", processes=None),
                                           request("c")], now_ms=0)
        self.assertEqual([t.request_id for t in p.tickets], ["c"])
        self.assertEqual(reason(p, "a"), "unknown_reservation")
        self.assertEqual(reason(p, "b"), "unknown_reservation")

    def test_unknown_sample_requires_newer_not_old_healthy(self):
        p = plan_resumes(state(), host(10), [], now_ms=10)
        u = replace(host(11), available_memory_mib=None)
        p = plan_resumes(p.state, u, [request("a")], now_ms=11)
        self.assertEqual(p.hold_reason, "telemetry_unknown_or_inconsistent")
        for old in (host(10), host(11)):
            p = plan_resumes(p.state, old, [request("a")], now_ms=12)
            self.assertFalse(p.tickets)
            self.assertEqual(p.hold_reason, "telemetry_requires_new_sample")
        p = plan_resumes(p.state, host(12), [request("a")], now_ms=12)
        self.assertEqual(len(p.tickets), 1)
        self.assertIsNone(p.state.telemetry_blocked_at_ms)

    def test_none_stale_future_clock_and_cross_epoch(self):
        s = state()
        for sample, now, expected in [(None, 0, "telemetry_unknown"),
                (host(1), 2502, "telemetry_stale_or_future"),
                (host(4000), 3000, "telemetry_stale_or_future"),
                (replace(host(3001), epoch_id="old-epoch"),3001,"telemetry_invalid_or_wrong_host"),
                (replace(host(3002), source_kind="live"),3002,"telemetry_invalid_or_wrong_host")]:
            p = plan_resumes(s, sample, [request("a")], now_ms=now)
            self.assertEqual(p.hold_reason, expected)
            self.assertFalse(p.tickets)
            s = p.state
        p = plan_resumes(s, host(3001), [request("a")], now_ms=3001)
        self.assertEqual(p.hold_reason, "clock_rollback_or_invalid")
        p = plan_resumes(s, host(3003), [request("a")], now_ms=3003)
        self.assertEqual(len(p.tickets), 1)

    def test_conflicting_same_time_sample_and_rollback(self):
        p = plan_resumes(state(), host(10), [], now_ms=10)
        same = plan_resumes(p.state, host(10, free=16000), [request("a")], now_ms=10)
        self.assertEqual(same.hold_reason, "telemetry_replay_or_conflict")
        replay = plan_resumes(same.state, host(10), [request("a")], now_ms=11)
        self.assertEqual(replay.hold_reason, "telemetry_requires_new_sample")
        self.assertFalse(replay.tickets)
        older = plan_resumes(p.state, host(9), [], now_ms=11)
        self.assertEqual(older.hold_reason, "telemetry_replay_or_conflict")

    def test_unknown_counts_and_inconsistent_sample(self):
        for sample in [replace(host(0), starting_agents=None), replace(host(0), active_agents=True),
                       host(0, starting=2, active=1, resident=1), host(0, active=2, resident=1),
                       host(0, free=24577), replace(host(0), available_memory_mib=float("nan"))]:
            p = plan_resumes(state(), sample, [request("a")], now_ms=0)
            self.assertFalse(p.tickets)
            self.assertTrue(p.hold_reason.startswith("telemetry_"))

    def test_exact_full_accounting_transfer_once(self):
        p = plan_resumes(state(), host(0), [request("a")], now_ms=0)
        t = p.tickets[0]
        sample = host(1, free=14848, active=1,resident=1,accounted=[accounted(t)])
        p2 = plan_resumes(p.state, sample, [request("a")], now_ms=1)
        self.assertFalse(p2.state.pending)
        self.assertEqual(p2.effective_available_mib, 14848)
        self.assertEqual(p2.effective_active_agents, 1)
        self.assertEqual(reason(p2, "a"), "already_dispatched")
        p3 = plan_resumes(p2.state, sample, [request("a")], now_ms=1)
        self.assertEqual(p3.state,p2.state)
        self.assertFalse(p3.tickets)

    def test_partial_or_forged_accounting_cannot_release_peak(self):
        p = plan_resumes(state(), host(0), [request("a", processes=2)], now_ms=0)
        t = p.tickets[0]
        bad = [host(1, active=1,resident=2,accounted=[replace(accounted(t), accounted_memory_mib=1)]),
               host(1, active=1,resident=2,accounted=[replace(accounted(t), accounted_processes=1)]),
               host(1, active=1,resident=2,accounted=[replace(accounted(t), startup_complete=False)]),
               host(1, active=1,resident=2,accounted=[replace(accounted(t), ticket_id=EPOCH+":2")]),
               host(0, active=1,resident=2,accounted=[accounted(t)]),
               host(1, active=0,resident=0,accounted=[accounted(t)]),
               host(1, active=1,resident=2,accounted=[accounted(t),accounted(t)]),
               host(1, free=24576,active=1,resident=2,accounted=[accounted(t)])]
        for sample in bad:
            with self.subTest(sample=sample):
                p2 = plan_resumes(p.state, sample, [request("b")], now_ms=1)
                self.assertFalse(p2.tickets)
                self.assertEqual(p2.state.pending,(t,))
                self.assertTrue(p2.hold_reason.startswith("telemetry_"))

    def test_unaccounted_pending_survives_time_and_double_count(self):
        p = plan_resumes(state(), host(0), [request("a")], now_ms=0)
        # A much later sample includes a starting/unmanaged agent, but no exact
        # completion proof: count both conservatively instead of assuming match.
        p2 = plan_resumes(p.state, host(100000, active=1,resident=1,starting=1), [request("b")], now_ms=100000)
        self.assertEqual(p2.state.pending,p.state.pending)
        self.assertEqual(p2.effective_starting_agents,2)
        self.assertFalse(p2.tickets)
        self.assertEqual(p2.hold_reason,"inflight_cap")

    def test_release_requires_exact_fresh_no_process_receipt(self):
        p = plan_resumes(state(), host(0), [request("a")], now_ms=0)
        t = p.tickets[0]
        r = UnstartedReceipt(HOST,EPOCH,t.ticket_id,t.request_id,1,True)
        for bad in [replace(r, no_process_created=False), replace(r, request_id="b"),
                    replace(r, epoch_id="other"), replace(r, ticket_id=EPOCH+":99"),
                    replace(r, source_kind="live"), replace(r, observed_ms=10000)]:
            rel = release_unstarted(p.state,bad,now_ms=1)
            self.assertFalse(rel.released)
            self.assertEqual(rel.state.pending,p.state.pending)
        stale = release_unstarted(p.state,r,now_ms=3000)
        self.assertFalse(stale.released)
        good = release_unstarted(p.state,r,now_ms=1)
        self.assertTrue(good.released)
        self.assertFalse(good.state.pending)
        self.assertFalse(release_unstarted(good.state,r,now_ms=1).released)
        replay = plan_resumes(good.state,host(0),[request("b")],now_ms=1)
        self.assertFalse(replay.tickets)
        self.assertEqual(replay.hold_reason,"telemetry_requires_new_sample")
        conflict = plan_resumes(good.state,host(2,active=1,resident=1,accounted=[accounted(t)]),[],now_ms=2)
        self.assertFalse(conflict.tickets)
        self.assertEqual(conflict.hold_reason,"telemetry_accounting_conflict")
        p2 = plan_resumes(good.state,host(2),[request("a"),request("b")],now_ms=2)
        self.assertEqual(reason(p2,"a"),"already_dispatched")
        self.assertEqual([x.request_id for x in p2.tickets],["b"])

    def test_interactive_fairness_across_calls(self):
        qs=[request("bg0"),request("bg1"),request("i0",interactive=True),
            request("i1",interactive=True),request("i2",interactive=True),request("i3",interactive=True)]
        s=state(inflight_cap=1, max_starts_per_window=1)
        sequence=[]
        prev=None
        for now in range(0,36000,6000):
            sample=host(now,active=int(prev is not None),resident=int(prev is not None),
                        accounted=[] if prev is None else [accounted(prev)])
            p=plan_resumes(s,sample,qs,now_ms=now)
            self.assertEqual(len(p.tickets),1)
            prev=p.tickets[0];s=p.state
            sequence.append(prev.request_id)
        self.assertEqual(sequence,["i0","i1","bg0","i2","i3","bg1"])

    def test_fifo_with_infeasible_head_bounded_skip(self):
        p=plan_resumes(state(),host(100,free=4096),
            [request("new",queued=90,memory=1),request("huge",memory=4096),request("old",queued=10,memory=1)],now_ms=100)
        self.assertEqual([t.request_id for t in p.tickets],["old","new"])
        self.assertEqual(reason(p,"huge"),"memory_reservation_cap")

    def test_pathological_batches_fail_closed_without_iteration(self):
        class Never:
            def __iter__(self):
                raise AssertionError("must not iterate")
        for qs in (Never(), [request("same")]* (MAX_QUEUE+1), [request("dup"), request("dup")],
                   [request("x", memory=True)], [request("x", queued=1)],
                   [request("x", memory=10**1000)], [request("x"*100000)],
                   [request("\u2603")], [replace(request("x"), interactive=1)]):
            p=plan_resumes(state(),host(0),qs,now_ms=0)
            self.assertFalse(p.tickets)
            self.assertTrue(p.hold_reason.startswith("queue_"))

    def test_bounded_history_and_config_change_fail_closed(self):
        s=replace(state(),issued_request_ids=frozenset(f"h{i}" for i in range(MAX_DISPATCHES)))
        p=plan_resumes(s,host(0),[request("new")],now_ms=0)
        self.assertEqual(p.hold_reason,"epoch_history_full")
        self.assertFalse(p.tickets)
        p=plan_resumes(state(),host(0),[request("a")],now_ms=0, limits=Limits(active_cap=8))
        self.assertEqual(p.hold_reason,"limits_changed_or_invalid")
        p=plan_resumes(replace(state(),pending=(object(),)),host(0),[request("a")],now_ms=0)
        self.assertEqual(p.hold_reason,"invalid_state")

    def test_bounded_max_queue_and_random_reservation_invariants(self):
        p=plan_resumes(state(),host(0),[request(f"r{i}",memory=24576) for i in range(MAX_QUEUE)],now_ms=0)
        self.assertEqual(len(p.deferred),MAX_QUEUE)
        self.assertFalse(p.tickets)
        rng=random.Random(73080)
        for _ in range(200):
            free=rng.randrange(0,24577);active=rng.randrange(0,4);resident=rng.randrange(active,7)
            starting=rng.randrange(0,active+1)
            qs=[request(f"a{i}",memory=rng.randrange(1,10000),processes=rng.randrange(1,4),
                        interactive=bool(rng.randrange(2))) for i in range(20)]
            p=plan_resumes(state(),host(0,free,active,resident,starting),qs,now_ms=0)
            if p.tickets:
                self.assertGreaterEqual(p.effective_available_mib,2048)
                self.assertLessEqual(p.effective_active_agents,4)
                self.assertLessEqual(p.effective_resident_processes,6)
                self.assertLessEqual(p.effective_starting_agents,2)
                self.assertLessEqual(len(p.tickets),2)
            self.assertEqual(len(p.tickets)+len(p.deferred),len(qs))


if __name__ == "__main__":
    unittest.main()
