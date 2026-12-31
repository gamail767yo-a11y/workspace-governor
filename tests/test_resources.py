"""All identity/occupancy/stop observations are artificial trusted fixtures."""
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
import unittest
import json

from governor.resources import Owner, Resource, ResourceError, ResourceGovernor, StopWitness, public_decision, ResourceKey, Finding


def own(host="host-a",repo="repo-a",common="git-a",workspace="wt-a",
        session="session-a",provider="codex",generation=1):
    return Owner(host,repo,common,workspace,session,provider,generation)


class ResourceTests(unittest.TestCase):
    def setUp(self):
        self.g=ResourceGovernor()
        self.a=own()
        self.b=own(workspace="wt-b",session="session-b")
        self.c=own(host="host-b")
        self.port=Resource.port("tcp",8765)
        self.time=100
        self.seq={}

    def owner(self,o,*,status="active",sequence=1,ttl=100):
        return self.g.observe_owner(o,sequence=sequence,status=status,
            observed_at=self.time,ttl=ttl,now=self.time)

    def occupancy(self,o,r,*,status="free",holder=None,ttl=100):
        key=r.key(o)
        sequence=self.seq.get(key,0)+1
        self.seq[key]=sequence
        return self.g.observe_occupancy(o,r,sequence=sequence,status=status,
                    observed_owner=holder,observed_at=self.time,ttl=ttl,now=self.time)

    def ready(self,o,*resources,ttl=100):
        self.owner(o,ttl=ttl)
        self.occupancy(o,Resource.workspace(),ttl=ttl)
        for r in resources: self.occupancy(o,r,ttl=ttl)

    def claim(self,o,*resources,request="req",ttl=50):
        return self.g.claim(o,resources,request_id=request,ttl=ttl,now=self.time)

    @staticmethod
    def reasons(d):
        return {f.reason for f in d.findings}

    def test_missing_and_stale_explicit_observation_hold(self):
        self.assertEqual(self.claim(self.a,self.port).reason,"unknown_owner")
        self.owner(self.a)
        d=self.claim(self.a,self.port)
        self.assertEqual(self.reasons(d),{"unknown_resource_occupancy"})
        self.occupancy(self.a,Resource.workspace())
        self.occupancy(self.a,self.port,ttl=3)
        self.time=103
        self.assertIn("stale_resource_observation",self.reasons(self.claim(self.a,self.port)))
        self.occupancy(self.a,self.port)
        self.assertEqual(self.claim(self.a,self.port).status,"proposed")

    def test_same_host_port_conflict_different_host_and_protocol_allowed(self):
        for owner in (self.a,self.b,self.c): self.ready(owner,self.port)
        one=self.claim(self.a,self.port)
        self.assertEqual(one.status,"proposed")
        self.assertFalse(one.authorized);self.assertFalse(one.executed)
        two=self.claim(self.b,self.port)
        self.assertIn("exclusive_collision",self.reasons(two))
        self.assertEqual(self.claim(self.c,self.port).status,"proposed")
        udp=Resource.port("udp",8765)
        self.occupancy(self.b,udp)
        self.assertEqual(self.claim(self.b,udp).status,"proposed")

    def test_git_common_dir_collision_even_different_repo_aliases(self):
        shared=Resource.lockfile("refs-lock",scope="git_common")
        other=replace(self.b,repo_id="different-repo-alias")
        self.ready(self.a,shared);self.ready(other,shared)
        self.assertEqual(self.claim(self.a,shared).status,"proposed")
        self.assertIn("exclusive_collision",self.reasons(self.claim(other,shared)))
        self.assertEqual(shared.key(self.a),shared.key(other))
        local=Resource.lockfile("refs-lock",scope="workspace")
        self.occupancy(other,local)
        self.assertEqual(self.claim(other,local).status,"proposed")

    def test_distinct_common_dirs_and_cross_host_common_ids(self):
        r=Resource.lockfile("refs-lock",scope="git_common")
        distinct=replace(self.b,common_dir_id="git-b")
        for o in (self.a,distinct,self.c): self.ready(o,r)
        for o in (self.a,distinct,self.c): self.assertEqual(self.claim(o,r).status,"proposed")

    def test_global_db_target_collision_different_migration_ids(self):
        m1=Resource.migration("db-integration","m-001")
        m2=Resource.migration("db-integration","m-002")
        self.ready(self.a,m1);self.ready(self.c,m2)
        self.assertEqual(m1.key(self.a),m2.key(self.c))
        self.assertEqual(self.claim(self.a,m1).status,"proposed")
        self.assertIn("exclusive_collision",self.reasons(self.claim(self.c,m2)))
        independent=Resource.migration("other-db","m-002")
        self.occupancy(self.c,independent)
        self.assertEqual(self.claim(self.c,independent).status,"proposed")

    def test_stale_occupancy_context_and_source_replay(self):
        self.ready(self.a,self.port)
        self.ready(self.b)
        self.time=101
        new=replace(self.a,generation=2)
        self.owner(new,sequence=2)
        self.assertIn("stale_resource_context",self.reasons(self.claim(self.b,self.port)))
        with self.assertRaises(ResourceError):
            self.occupancy(self.a,self.port)
        self.occupancy(self.b,self.port)
        self.assertEqual(self.claim(self.b,self.port).status,"proposed")

    def test_shared_host_service_then_exclusive_holds(self):
        r=Resource.service("fixture-api",mode="shared")
        third=own(workspace="wt-c",session="session-c")
        for o in (self.a,self.b,third): self.ready(o,r)
        self.assertEqual(self.claim(self.a,r).status,"proposed")
        self.assertEqual(self.claim(self.b,r).status,"proposed")
        exact=Resource.service("fixture-api")
        d=self.claim(third,exact)
        self.assertEqual(d.status,"hold")
        self.assertEqual(len([f for f in d.findings if f.reason=="exclusive_collision"]),2)

    def test_same_workspace_different_session_and_same_owner_duplicate(self):
        other=replace(self.a,session_id="session-other")
        self.ready(self.a);self.ready(other)
        one=self.claim(self.a)
        self.assertEqual(one.status,"proposed")
        self.assertTrue(self.claim(self.a).duplicate)
        self.assertEqual(self.claim(self.a).lease,one.lease)
        self.assertIn("same_session_lease",self.reasons(self.claim(self.a,request="second")))
        self.assertIn("exclusive_collision",self.reasons(self.claim(other)))

    def test_batch_atomic_concurrent_conflict(self):
        free=Resource.port("tcp",9999)
        self.ready(self.a,self.port)
        self.ready(self.b,self.port,free)
        with ThreadPoolExecutor(max_workers=2) as pool:
            results=list(pool.map(lambda o:self.claim(o,self.port),[self.a,self.b]))
        self.assertEqual(sorted(r.status for r in results),["hold","proposed"])
        self.assertEqual(len(self.g.snapshot(now=self.time)["leases"]),1)
        # A rejected batch did not retain unrelated resources.
        loser=self.a if results[0].status=="hold" else self.b
        self.occupancy(loser,free)
        d=self.claim(loser,self.port,free,request="batch")
        self.assertEqual(d.status,"hold")
        self.assertEqual(self.claim(loser,free,request="free-only").status,"proposed")

    def test_expired_lease_not_released_unknown_owner_and_free_update(self):
        self.ready(self.a,self.port);self.ready(self.b,self.port)
        first=self.claim(self.a,self.port,ttl=3)
        self.time=103
        self.occupancy(self.b,self.port,status="free")
        d=self.claim(self.b,self.port)
        self.assertIn("expired_lease",self.reasons(d))
        self.assertEqual(first.lease.released_at,None)
        self.assertEqual(len(self.g.snapshot(now=self.time)["leases"]),1)
        self.owner(self.a,sequence=2,status="unknown")
        d=self.claim(self.b,self.port)
        self.assertEqual(d.status,"hold")

    def test_generation_advances_old_lease_holds_exact_reconciliation(self):
        self.ready(self.a,self.port);self.ready(self.b,self.port)
        lease=self.claim(self.a,self.port).lease
        new=replace(self.a,generation=2)
        self.time=102
        self.owner(new,sequence=2)
        self.assertEqual(self.claim(self.a,self.port,request="old").reason,"stale_generation")
        self.assertIn("stale_generation",self.reasons(self.claim(self.b,self.port)))
        with self.assertRaises(ResourceError): self.owner(self.a,sequence=3)
        wrong=StopWitness(lease.lease_id,new,"proof-bad",102,True)
        self.assertEqual(self.g.reconcile_stopped(wrong,now=102).status,"hold")
        exact=StopWitness(lease.lease_id,self.a,"proof-old",102,True)
        self.assertEqual(self.g.release(exact,now=102).status,"hold")
        self.assertEqual(self.g.reconcile_stopped(exact,now=102).status,"retired")
        d=self.claim(self.b,self.port)
        self.assertIn("resource_observation_predates_retirement",self.reasons(d))
        self.time=103
        self.occupancy(self.b,self.port)
        self.assertEqual(self.claim(self.b,self.port).status,"proposed")

    def test_stale_stop_witness_after_newer_active_and_generation_rollover(self):
        self.ready(self.a,self.port); self.ready(self.b,self.port)
        lease=self.claim(self.a,self.port,ttl=2).lease
        self.time=103
        self.owner(self.a,sequence=2,status="active")
        for timestamp in (101,103):
            bad=StopWitness(lease.lease_id,self.a,f"pre-active-{timestamp}",timestamp,True)
            self.assertEqual(self.g.reconcile_stopped(bad,now=103).reason,
                             "contradictory_or_stale_stop_witness")
        self.time=104
        new=replace(self.a,generation=2)
        self.owner(new,sequence=3)
        stale=StopWitness(lease.lease_id,self.a,"old-stop",101,True)
        self.assertEqual(self.g.reconcile_stopped(stale,now=104).reason,
                         "contradictory_or_stale_stop_witness")
        self.occupancy(self.b,self.port)
        self.assertEqual(self.claim(self.b,self.port).status,"hold")
        exact=StopWitness(lease.lease_id,self.a,"later-stop",104,True)
        self.assertEqual(self.g.reconcile_stopped(exact,now=104).status,"retired")
        self.time=105
        self.occupancy(self.b,self.port)
        self.assertEqual(self.claim(self.b,self.port).status,"proposed")

    def test_backdated_new_generation_and_same_time_contradictions(self):
        self.ready(self.a,self.port)
        with self.assertRaisesRegex(ResourceError,"same-time owner"):
            self.owner(self.a,sequence=2,status="unknown")
        with self.assertRaisesRegex(ResourceError,"same-time occupancy"):
            self.occupancy(self.a,self.port,status="occupied")
        self.time=103
        new=replace(self.a,generation=2)
        self.owner(new,sequence=2)
        for resource in (Resource.workspace(),self.port):
            with self.subTest(resource=resource.kind),self.assertRaisesRegex(ResourceError,"predates"):
                self.g.observe_occupancy(new,resource,sequence=2,status="free",
                    observed_at=100,ttl=100,now=103)
        self.assertEqual(self.claim(new,self.port).status,"hold")
        self.occupancy(new,Resource.workspace())
        self.occupancy(new,self.port)
        self.assertEqual(self.claim(new,self.port).status,"proposed")

    def test_ui_projection_pseudonymizes_every_private_identifier(self):
        owner=Owner("rawHost","rawRepo","rawCommon","rawWorkspace","123456:FakeSecretId",
                    "rawProvider",1)
        alias=Resource.service("rawService")
        self.ready(owner,alias)
        d=self.claim(owner,alias,request="rawRequest")
        key=b"x"*32
        public=public_decision(d,alias_key=key)
        summary=self.g.public_snapshot(now=100,alias_key=key)
        raw=json.dumps([public,summary])
        for value in ("rawHost","rawRepo","rawCommon","rawWorkspace","123456:FakeSecretId",
                      "rawProvider","rawService","rawRequest",d.lease.lease_id):
            self.assertNotIn(value,raw)
        self.assertEqual(public["lease"]["alias"],summary["leases"][0]["lease"]["alias"])
        self.assertNotEqual(public["lease"]["alias"],
                            public_decision(d,alias_key=b"y"*32)["lease"]["alias"])
        self.assertFalse(public["authorized"]);self.assertFalse(public["executed"])
        with self.assertRaises(ResourceError): self.g.public_snapshot(now=100,alias_key=b"short")
        self.time=101
        self.owner(owner,sequence=2,status="stopped")
        proof=StopWitness(d.lease.lease_id,owner,"123456:FakeProofSecret",101,True)
        retired=self.g.release(proof,now=101)
        self.assertEqual(retired.status,"retired")
        projected=public_decision(retired,alias_key=key)
        snapshot=self.g.public_snapshot(now=101,alias_key=key)
        self.assertNotIn(proof.proof_id,json.dumps([projected,snapshot]))
        self.assertEqual(projected["lease"]["proof"],snapshot["leases"][0]["lease"]["proof"])

    def test_public_projection_rejects_forged_numeric_and_nested_values(self):
        self.ready(self.a,self.port)
        d=self.claim(self.a,self.port)
        lease=d.lease
        secret="fakeNumericSourceSecret"
        bad_owner=replace(lease.owner)
        object.__setattr__(bad_owner,"generation",secret)
        bad_resource=replace(lease.items[0].resource)
        object.__setattr__(bad_resource,"mode",secret)
        bad_item=replace(lease.items[0],resource=bad_resource)
        malformed=[
            replace(d,lease=replace(lease,issued_at=secret)),
            replace(d,lease=replace(lease,expires_at=True)),
            replace(d,lease=replace(lease,released_at=secret,release_proof_id="proof")),
            replace(d,lease=replace(lease,owner=bad_owner)),
            replace(d,lease=replace(lease,owner={"generation":secret})),
            replace(d,lease=replace(lease,items=(bad_item,*lease.items[1:]))),
            replace(d,lease=replace(lease,items=list(lease.items))),
            replace(d,lease=replace(lease,items=(replace(lease.items[0],key=ResourceKey("port",("host-a","tcp",secret))),))),
            replace(d,status=secret),
            replace(d,reason=secret),
            replace(d,duplicate=1),
            replace(d,authorized=True),
            replace(d,findings=(Finding(ResourceKey("port",("host-a","tcp","8765")),secret),)),
            replace(d,findings=(Finding(ResourceKey("port",("host-a","tcp","8765")),"exclusive_collision",secret),)),
        ]
        for case in malformed:
            with self.subTest(case=case),self.assertRaises(ResourceError) as caught:
                public_decision(case,alias_key=b"q"*32)
            self.assertNotIn(secret,str(caught.exception))

    def test_public_aliases_separate_same_labels_across_hosts_and_generations(self):
        one=self.a
        other=replace(one,host_id="host-b")
        self.ready(one,self.port);self.ready(other,self.port)
        da=self.claim(one,self.port)
        db=self.claim(other,self.port)
        key=b"z"*32
        a=public_decision(da,alias_key=key)["lease"]
        b=public_decision(db,alias_key=key)["lease"]
        for field in ("owner","host","repo","common_dir","workspace","session"):
            self.assertNotEqual(a["owner"][field],b["owner"][field])
        self.assertEqual(a["owner"]["provider"],b["owner"]["provider"])
        self.assertNotEqual(a["request"],b["request"])
        self.assertNotEqual(a["items"][0]["resource"]["alias"],b["items"][0]["resource"]["alias"])
        snap=self.g.public_snapshot(now=100,alias_key=key)
        self.assertEqual({r["lease"]["owner"]["session"] for r in snap["leases"]},
                         {a["owner"]["session"],b["owner"]["session"]})
        self.time=101
        newer=replace(one,generation=2)
        self.owner(newer,sequence=2)
        snap=self.g.public_snapshot(now=101,alias_key=key)
        observed=next(r["owner"] for r in snap["owners"] if r["owner"]["generation"]==2)
        self.assertEqual(observed["workspace"],a["owner"]["workspace"])
        self.assertNotEqual(observed["session"],a["owner"]["session"])

    def test_current_stopped_release_requires_exact_proof_and_fresh_free(self):
        self.ready(self.a,self.port);self.ready(self.b,self.port)
        lease=self.claim(self.a,self.port).lease
        proof=StopWitness(lease.lease_id,self.a,"fixture-proof",100,True)
        self.assertEqual(self.g.release(proof,now=100).status,"hold")
        self.assertEqual(self.g.reconcile_stopped(proof,now=100).status,"hold")
        self.time=102
        self.owner(self.a,status="stopped",sequence=2)
        self.assertEqual(self.g.release(proof,now=102).status,"hold")
        proof=StopWitness(lease.lease_id,self.a,"fixture-proof",102,True)
        result=self.g.release(proof,now=102)
        self.assertEqual(result.status,"retired")
        self.assertFalse(result.authorized);self.assertFalse(result.executed)
        self.assertTrue(self.g.release(proof,now=102).duplicate)
        self.assertEqual(self.claim(self.a,self.port,request="again").reason,"stopped_generation")
        with self.assertRaises(ResourceError): self.owner(self.a,sequence=3)
        self.assertIn("resource_observation_predates_retirement",self.reasons(self.claim(self.b,self.port)))
        self.time=103
        self.occupancy(self.b,self.port)
        self.assertEqual(self.claim(self.b,self.port).status,"proposed")

    def test_unknown_external_owner_never_inferred_free(self):
        self.ready(self.a,self.port)
        self.time=101
        self.occupancy(self.a,self.port,status="occupied")
        self.assertIn("unknown_resource_owner",self.reasons(self.claim(self.a,self.port)))
        self.time=102
        self.occupancy(self.a,self.port,status="occupied",holder=self.b)
        self.assertIn("occupied_by_unknown_owner",self.reasons(self.claim(self.a,self.port)))
        self.owner(self.b)
        self.assertIn("resource_occupied",self.reasons(self.claim(self.a,self.port)))
        self.time=103
        self.occupancy(self.a,self.port)
        self.assertEqual(self.claim(self.a,self.port).status,"proposed")

    def test_changed_request_or_binding_and_invalid_resources(self):
        self.ready(self.a,self.port)
        old=self.claim(self.a,self.port)
        new=Resource.port("tcp",9999)
        self.assertEqual(self.claim(self.a,new).reason,"request_identity_conflict")
        self.assertEqual(self.claim(self.a,self.port,ttl=40).reason,"request_identity_conflict")
        with self.assertRaises(ResourceError): self.owner(replace(self.a,repo_id="new-repo"),sequence=2)
        with self.assertRaises(ResourceError): self.owner(replace(self.a,provider="other"),sequence=2)
        for value in ("/tmp/lock","postgres://abc","123:token","x"*97):
            with self.subTest(value=value),self.assertRaises(ResourceError):
                Resource.lockfile(value,scope="git_common")
        for value in (0,65536,True,"123"):
            with self.subTest(value=value),self.assertRaises(ResourceError): Resource.port("tcp",value)
        with self.assertRaises(ResourceError): self.claim(self.a,self.port,self.port)
        self.assertEqual(len(self.g.snapshot(now=self.time)["leases"]),1)
        self.assertEqual(old.status,"proposed")

    def test_clock_and_stale_observation_replay(self):
        self.ready(self.a,self.port)
        self.time=103
        self.occupancy(self.a,self.port)
        with self.assertRaises(ResourceError):
            self.g.observe_occupancy(self.a,self.port,sequence=1,status="free",
                                     observed_at=100,ttl=100,now=103)
        with self.assertRaises(ResourceError): self.g.snapshot(now=102)
        with self.assertRaises(ResourceError):
            self.g.observe_owner(self.a,sequence=2,status="active",observed_at=104,ttl=50,now=103)
        self.assertEqual(self.claim(self.a,self.port).status,"proposed")

    def test_shared_exact_duplicate_checks_new_stale_holder(self):
        r=Resource.service("shared-preview",mode="shared")
        self.ready(self.a,r);self.ready(self.b,r)
        self.assertEqual(self.claim(self.a,r,ttl=50).status,"proposed")
        self.assertEqual(self.claim(self.b,r,ttl=2).status,"proposed")
        self.time=102
        d=self.claim(self.a,r,ttl=50)
        self.assertEqual((d.status,d.reason,d.duplicate),("hold","holder_became_unresolved",True))
        self.assertIn("expired_lease",self.reasons(d))

    def test_stale_shared_holder_still_holds(self):
        r=Resource.service("preview",mode="shared")
        self.ready(self.a,r);self.ready(self.b,r)
        self.claim(self.a,r,ttl=2)
        self.time=102
        self.assertIn("expired_lease",self.reasons(self.claim(self.b,r)))

    def test_capacity_limits_and_no_automatic_eviction(self):
        self.g=ResourceGovernor(max_owners=2,max_observations=3,max_leases=1,max_batch=1)
        self.ready(self.a,self.port)
        self.owner(self.b)
        self.occupancy(self.b,Resource.workspace())
        with self.assertRaises(ResourceError): self.owner(self.c)
        with self.assertRaises(ResourceError): self.occupancy(self.b,Resource.port("tcp",80))
        with self.assertRaises(ResourceError): self.claim(self.a,self.port,Resource.port("tcp",90))
        self.assertEqual(self.claim(self.a,self.port).status,"proposed")
        self.assertEqual(self.claim(self.b).reason,"lease_inventory_full")

    def test_stop_witness_replay_cannot_retire_other_exact_lease(self):
        self.ready(self.a);self.ready(self.b)
        first=self.claim(self.a).lease
        second=self.claim(self.b).lease
        self.time=102
        self.owner(self.a,status="stopped",sequence=2)
        self.owner(self.b,status="stopped",sequence=2)
        w=StopWitness(first.lease_id,self.a,"same-proof",102,True)
        self.assertEqual(self.g.release(w,now=102).status,"retired")
        bad=StopWitness(second.lease_id,self.b,"same-proof",102,True)
        self.assertEqual(self.g.release(bad,now=102).reason,"stop_proof_replay")
        self.assertIsNone([l for _,l,_ in self.g.snapshot(now=102)["leases"] if l==second][0].released_at)

    def test_stale_stop_proof_and_no_same_generation_resurrection(self):
        self.g=ResourceGovernor(proof_max_age=2)
        self.ready(self.a,self.port);self.ready(self.b,self.port)
        lease=self.claim(self.a,self.port,ttl=2).lease
        self.time=106
        stale=StopWitness(lease.lease_id,self.a,"old",103,True)
        self.assertEqual(self.g.reconcile_stopped(stale,now=106).reason,"stale_stopped_witness")
        current=StopWitness(lease.lease_id,self.a,"fresh",106,True)
        self.assertEqual(self.g.reconcile_stopped(current,now=106).status,"retired")
        self.assertEqual(self.claim(self.a,request="resurrect").reason,"stopped_generation")
        with self.assertRaises(ResourceError):
            self.owner(self.a,sequence=2,status="active")

    def test_duplicate_current_lease_holds_if_occupancy_changes(self):
        self.ready(self.a,self.port)
        self.claim(self.a,self.port)
        self.time=101
        self.occupancy(self.a,self.port,status="unknown")
        d=self.claim(self.a,self.port)
        self.assertEqual((d.status,d.reason,d.duplicate),("hold","occupancy_changed",True))

    def test_concurrent_claim_order_and_snapshot_determinism(self):
        self.ready(self.a,self.port);self.ready(self.b,self.port)
        self.claim(self.a,self.port)
        self.assertEqual(self.g.snapshot(now=100),self.g.snapshot(now=100))
        self.assertEqual(self.claim(self.b,self.port),self.claim(self.b,self.port))


if __name__=="__main__":
    unittest.main()
