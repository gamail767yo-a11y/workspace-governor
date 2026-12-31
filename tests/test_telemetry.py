from dataclasses import replace
import unittest

from governor.telemetry import (
    Architecture, AssessmentStatus, FamilyObservation, HostIdentity, Lifecycle,
    ManagedFamilyBinding, OSName, ResourceSample, SampleCursor, SensorSource,
    assess_sample, synthetic_resume_storm,
)

NS = 1_000_000_000


class TelemetryTests(unittest.TestCase):
    def setUp(self):
        self.host = HostIdentity("host-a", "epoch-" + "ab" * 16, OSName.LINUX, Architecture.X86_64, 8192)
        self.bindings = tuple(
            ManagedFamilyBinding(
                "host-a", "repo-a", f"work-{n}", f"session-{n}", "fake",
                f"request-{n}", f"reserve-{n}", f"family-{n:032x}",
            )
            for n in range(3)
        )
        self.observations = tuple(
            FamilyObservation(b, state, rss, pss) for b, state, rss, pss in zip(
                self.bindings, (Lifecycle.ACTIVE, Lifecycle.IDLE, Lifecycle.STARTING),
                (500, 100, 250), (250, 50, None),
            )
        )
        self.sample = ResourceSample(self.host, 4, 10 * NS, 4096, self.observations)

    def assess(self, sample=None, *, cursor=None, now=11 * NS, expected_host=None,
               expected_families=None, max_age=30 * NS):
        return assess_sample(
            self.sample if sample is None else sample,
            expected_host=self.host if expected_host is None else expected_host,
            expected_families=self.bindings if expected_families is None else expected_families,
            previous_cursor=cursor, now_monotonic_ns=now, max_age_ns=max_age,
        )

    def assertRejected(self, result, status=AssessmentStatus.INVALID):
        self.assertIs(result.status, status)
        self.assertFalse(result.accepted)
        self.assertIsNone(result.summary)
        self.assertIsNone(result.new_cursor)

    def test_derived_counts_and_unknown_pss(self):
        result = self.assess()
        self.assertTrue(result.accepted)
        self.assertIs(result.status, AssessmentStatus.OBSERVED)
        s = result.summary
        self.assertEqual((s.family_count, s.active_count, s.idle_count, s.starting_count), (3, 1, 1, 1))
        self.assertEqual(s.resident_mib, 850)
        self.assertEqual(s.resident_unknown_count, 0)
        self.assertIsNone(s.pss_mib)
        self.assertEqual(s.pss_known_subtotal_mib, 300)
        self.assertEqual(s.pss_unknown_count, 1)
        self.assertEqual(s.advisory_available_mib, 4096)
        self.assertEqual(result.new_cursor.sequence, 4)

    def test_pss_known_linux(self):
        obs = self.observations[:2] + (replace(self.observations[2], pss_mib=125),)
        result = self.assess(replace(self.sample, families=obs))
        self.assertEqual(result.summary.pss_mib, 425)
        self.assertEqual(result.summary.pss_unknown_count, 0)

    def test_unknown_resident_no_false_zero_or_ceiling(self):
        obs = self.observations[:2] + (replace(self.observations[2], resident_mib=None),)
        result = self.assess(replace(self.sample, families=obs))
        self.assertTrue(result.accepted)
        self.assertIs(result.status, AssessmentStatus.METRICS_UNKNOWN)
        self.assertIsNone(result.summary.resident_mib)
        self.assertEqual(result.summary.resident_known_subtotal_mib, 600)
        self.assertEqual(result.summary.resident_unknown_count, 1)
        self.assertIsNone(result.summary.advisory_available_mib)
        self.assertIsNotNone(result.new_cursor)

    def test_unknown_host_available_consumes_fresh_sequence(self):
        result = self.assess(replace(self.sample, available_mib=None))
        self.assertIs(result.status, AssessmentStatus.METRICS_UNKNOWN)
        self.assertIsNone(result.summary.available_mib)
        self.assertIsNone(result.summary.advisory_available_mib)
        self.assertRejected(self.assess(cursor=result.new_cursor), AssessmentStatus.REPLAY)

    def test_measured_zero_is_not_unknown(self):
        result = self.assess(replace(self.sample, available_mib=0))
        self.assertIs(result.status, AssessmentStatus.OBSERVED)
        self.assertEqual(result.summary.advisory_available_mib, 0)

    def test_empty_exact_registry(self):
        result = self.assess(replace(self.sample, families=()), expected_families=())
        self.assertEqual(result.summary.family_count, 0)
        self.assertEqual(result.summary.resident_mib, 0)
        self.assertEqual(result.summary.pss_mib, 0)

    def test_replayed_and_out_of_order(self):
        cursor = self.assess().new_cursor
        cases = (
            self.sample,
            replace(self.sample, sequence=3, observed_monotonic_ns=11 * NS),
            replace(self.sample, sequence=5, observed_monotonic_ns=9 * NS),
            replace(self.sample, sequence=5, observed_monotonic_ns=10 * NS),
        )
        for sample in cases:
            with self.subTest(sample=sample.sequence):
                self.assertRejected(self.assess(sample, cursor=cursor), AssessmentStatus.REPLAY)

    def test_new_sequence_and_timestamp_accepted(self):
        cursor = self.assess().new_cursor
        result = self.assess(replace(self.sample, sequence=6, observed_monotonic_ns=11 * NS), cursor=cursor)
        self.assertTrue(result.accepted)
        self.assertEqual(result.new_cursor.sequence, 6)

    def test_stale_boundary(self):
        self.assertTrue(self.assess(now=40 * NS).accepted)
        self.assertRejected(self.assess(now=40 * NS + 1), AssessmentStatus.STALE)
        self.assertRejected(self.assess(now=10 * NS - 1))

    def test_bad_clock_types_and_limits(self):
        for s in (replace(self.sample, sequence=True), replace(self.sample, sequence=0),
                  replace(self.sample, observed_monotonic_ns=-1), replace(self.sample, sequence=1 << 63)):
            self.assertRejected(self.assess(s))
        self.assertRejected(self.assess(now=True))
        self.assertRejected(self.assess(max_age=0))
        self.assertRejected(self.assess(max_age=301 * NS))

    def test_host_epoch_os_arch_capacity_mismatch(self):
        for host in (
            replace(self.host, host_id="other"),
            replace(self.host, clock_epoch="epoch-" + "cc" * 16),
            replace(self.host, os_name=OSName.MACOS),
            replace(self.host, architecture=Architecture.ARM64),
            replace(self.host, capacity_mib=8193),
        ):
            self.assertRejected(self.assess(replace(self.sample, host=host)))

    def test_unknown_os_and_untyped_source_rejected(self):
        badhost = replace(self.host, os_name="unknown")
        self.assertRejected(self.assess(replace(self.sample, host=badhost), expected_host=badhost))
        badhost = replace(self.host, os_name="linux")
        self.assertRejected(self.assess(replace(self.sample, host=badhost), expected_host=badhost))
        self.assertRejected(self.assess(replace(self.sample, source="synthetic")))
        self.assertRejected(self.assess(replace(self.sample, source="live")))

    def test_epoch_reset_requires_external_registration(self):
        cursor = self.assess().new_cursor
        changed = replace(self.host, clock_epoch="epoch-" + "cc" * 16)
        snapshot = replace(self.sample, host=changed)
        self.assertRejected(self.assess(snapshot, expected_host=changed, cursor=cursor))
        fresh = self.assess(snapshot, expected_host=changed, cursor=None)
        self.assertTrue(fresh.accepted)  # explicit new trusted epoch, not automatic reset

    def test_forged_cursor(self):
        bad_cursor = SampleCursor(self.host, "synthetic", 1, 1)
        self.assertRejected(self.assess(cursor=bad_cursor))
        bad_cursor = SampleCursor(self.host, SensorSource.SYNTHETIC, True, 1)
        self.assertRejected(self.assess(cursor=bad_cursor))

    def test_incomplete_or_repeated_family_is_not_death(self):
        self.assertRejected(self.assess(replace(self.sample, families=self.observations[:2])))
        duplicate = (self.observations[0], self.observations[0], self.observations[2])
        self.assertRejected(self.assess(replace(self.sample, families=duplicate)))
        self.assertRejected(self.assess(replace(self.sample, families=tuple(reversed(self.observations)) + (self.observations[0],))))

    def test_reordering_complete_family_is_valid(self):
        result = self.assess(replace(self.sample, families=tuple(reversed(self.observations))))
        self.assertTrue(result.accepted)
        self.assertEqual(result.summary.family_count, 3)

    def test_scope_mismatch_each_binding_field(self):
        b = self.bindings[0]
        for field in ("host_id", "repo_id", "workspace_id", "session_id", "provider", "request_id", "reservation_id"):
            changed = replace(b, **{field: "different"})
            obs = (replace(self.observations[0], binding=changed),) + self.observations[1:]
            self.assertRejected(self.assess(replace(self.sample, families=obs)))

    def test_raw_pid_like_family_token_rejected(self):
        for token in ("12345", "pid:12345", "python /usr/bin/process", "family-123", "family-" + "g" * 32):
            b = replace(self.bindings[0], family_token=token)
            bindings = (b,) + self.bindings[1:]
            obs = (replace(self.observations[0], binding=b),) + self.observations[1:]
            self.assertRejected(self.assess(replace(self.sample, families=obs), expected_families=bindings))

    def test_duplicate_registry_scopes(self):
        for b in (
            self.bindings[0],
            replace(self.bindings[1], reservation_id=self.bindings[0].reservation_id),
            replace(self.bindings[1], request_id=self.bindings[0].request_id),
            replace(self.bindings[1], workspace_id=self.bindings[0].workspace_id, session_id=self.bindings[0].session_id),
        ):
            self.assertRejected(self.assess(expected_families=(self.bindings[0],b,self.bindings[2])))

    def test_conflicting_repo_same_host_workspace_session_rejected_even_exact_sample(self):
        first, second, third = self.bindings
        foreign = replace(second, repo_id="foreign-repo", provider="foreign-provider",
                          workspace_id=first.workspace_id, session_id=first.session_id)
        registry = (first, foreign, third)
        sample = replace(self.sample, families=(self.observations[0],
            replace(self.observations[1], binding=foreign), self.observations[2]))
        self.assertRejected(self.assess(sample, expected_families=registry))

    def test_metric_range_and_inconsistent_pss(self):
        for available in (True, -1, 8193, 1.5):
            self.assertRejected(self.assess(replace(self.sample, available_mib=available)))
        for rss,pss in ((True,None),(-1,None),(None,0),(10,11),(5,True),(5,-1),(1 << 31,None)):
            obs = (replace(self.observations[0],resident_mib=rss,pss_mib=pss),) + self.observations[1:]
            self.assertRejected(self.assess(replace(self.sample,families=obs)))

    def test_non_linux_pss_cannot_be_footprint(self):
        for os_name in (OSName.MACOS,OSName.WINDOWS):
            host = replace(self.host, os_name=os_name)
            self.assertRejected(self.assess(replace(self.sample,host=host),expected_host=host))
            obs = tuple(replace(x,pss_mib=None) for x in self.observations)
            result = self.assess(replace(self.sample,host=host,families=obs),expected_host=host)
            self.assertTrue(result.accepted)
            self.assertEqual(result.summary.pss_unknown_count,3)

    def test_unknown_lifecycle_and_malformed_collections(self):
        obs = (replace(self.observations[0],state="active"),)+self.observations[1:]
        self.assertRejected(self.assess(replace(self.sample,families=obs)))
        self.assertRejected(self.assess(replace(self.sample,families=list(self.observations))))
        self.assertRejected(self.assess(expected_families=list(self.bindings)))

    def test_78_resume_storm_and_non_additive_rss(self):
        host, registry, snapshot = synthetic_resume_storm()
        result = assess_sample(snapshot,expected_host=host,expected_families=registry,
            previous_cursor=None,now_monotonic_ns=snapshot.observed_monotonic_ns+1)
        self.assertTrue(result.accepted)
        s=result.summary
        self.assertEqual((s.family_count,s.active_count,s.idle_count,s.starting_count),(78,0,0,78))
        self.assertEqual(s.resident_mib,78*768)
        self.assertGreater(s.resident_mib,host.capacity_mib)  # no bogus physical-total inference
        self.assertIsNone(s.pss_mib)
        self.assertEqual(s.pss_unknown_count,78)
        self.assertEqual(s.advisory_available_mib,1024)

    def test_no_process_authority_returned(self):
        result=self.assess()
        self.assertFalse(hasattr(result,"spawn"))
        self.assertFalse(hasattr(result,"terminate"))
        self.assertFalse(hasattr(result,"admitted"))


if __name__=="__main__":
    unittest.main()
