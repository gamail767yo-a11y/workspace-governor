"""Single-owner, offline cross-module review demonstration; never a live gate.

The core is the only persistent fixture accounting store. Sensor cursors,
pressure preview state, continuity ledger and resource proposals here are
in-memory, intentionally separate and NOT atomic with core admission. Never
use this example as a supervisor, authorization, or real provider dispatch.
Run `python -m governor.review_demo` for a deterministic synthetic scenario.
"""
from __future__ import annotations
from dataclasses import asdict, dataclass
import json
from pathlib import Path
import re
from tempfile import TemporaryDirectory

from .core import Governor, GovernorError, Host, Session
from .continuity import ContinuityError, ContinuityLedger, FixtureIdCodec, make_receipt
from .resource import GovernorState, HostObservation, ResumeRequest, plan_resumes
from .resources import Owner, Resource, ResourceError, ResourceGovernor
from .telemetry import (Architecture, AssessmentStatus, FamilyObservation, HostIdentity,
                        Lifecycle, ManagedFamilyBinding, OSName, ResourceSample, assess_sample)

_ID=re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,95}\Z",re.ASCII)
_IDENTITY=("host_id","repo_id","workspace_id","session_id","provider","request_id")
_HELD=("reserved","running")


@dataclass(frozen=True)
class ReviewResult:
    status: str
    reason: str
    request_id: str | None
    core_invoked: bool = False
    reservation_id: str | None = None
    mode: str = "offline_fixture"
    live_ready: bool = False
    authorized: bool = False


def _head(snapshot,host_id):
    host=next((h for h in snapshot["hosts"] if h["host_id"]==host_id),None)
    if host is None: return None,None
    pending=[r for r in snapshot["sessions"] if r["host_id"]==host_id and r["state"]=="pending"]
    interactive=[r for r in pending if r["priority"]=="interactive"]
    background=[r for r in pending if r["priority"]=="background"]
    force=background and interactive and host["interactive_streak"]>=host["max_interactive_streak"]
    lane=background if force else interactive or background
    return host,min(lane,key=lambda r:r["enqueue_seq"]) if lane else None


def _expected_registry(snapshot,host_id,bindings):
    # Managed registry must match exact held core requests (not host processes).
    if type(bindings) is not tuple or len(bindings)>10_000 or any(type(b) is not ManagedFamilyBinding for b in bindings): return False
    fields=(*_IDENTITY,"reservation_id")
    held=[r for r in snapshot["sessions"] if r["host_id"]==host_id and r["state"] in _HELD]
    expected={tuple(r[k] for k in fields) for r in held}
    if any(type(getattr(b,k)) is not str or not _ID.fullmatch(getattr(b,k)) for b in bindings for k in fields): return False
    got={tuple(getattr(b,k) for k in fields) for b in bindings}
    return len(got)==len(bindings)==len(held) and got==expected


class FixtureReview:
    """One serialized fixture owner only; no cross-store transaction or resume.

    Store/clock/registry/refs are explicit supplied synthetic inputs. All
    hosts in this demonstration share one common virtual supervisor timeline;
    independent native monotonic epochs are not synchronized by this example.
    Do not instantiate multiple reviewers or reset state to obtain a passing preview.
    Even successful output means only core fixture accounting was updated.
    """
    def __init__(self,core: Governor,continuity: ContinuityLedger,codec: FixtureIdCodec,resources: ResourceGovernor):
        self.core=core; self.continuity=continuity; self.codec=codec; self.resources=resources
        self._cursors={}; self._pressure={}; self._event_ids=set(); self._clock_floor_ns=0

    def review(self, *, host: HostIdentity, sample: ResourceSample, registry: tuple[ManagedFamilyBinding,...],
               observation: HostObservation, owner: Owner, request_id: str, worktree_ref: str, run_ref: str,
               revision_ref: str, receipt_sha256: str, resources: tuple[Resource,...], now_ns: int,
               event_id: str, expected_processes: int) -> ReviewResult:
        def hold(reason,called=False): return ReviewResult("hold",reason,request_id if type(request_id) is str and _ID.fullmatch(request_id) else None,called)
        if (type(host) is not HostIdentity or type(host.host_id) is not str or not _ID.fullmatch(host.host_id) or
                type(host.clock_epoch) is not str or not _ID.fullmatch(host.clock_epoch) or
                type(now_ns) is not int or not 0<=now_ns<2**63 or len(self._event_ids)>=10_000 or
                type(event_id) is not str or not _ID.fullmatch(event_id) or event_id in self._event_ids or
                type(expected_processes) is not int or not 1<=expected_processes<=4096 or
                type(request_id) is not str or not _ID.fullmatch(request_id)):
            return hold("invalid_or_replayed_fixture_input")
        if now_ns < self._clock_floor_ns:
            return hold("common_fixture_timeline_rollback")
        self._clock_floor_ns=now_ns
        now_ms=now_ns//1_000_000; now_s=now_ns//1_000_000_000
        snap=self.core.snapshot(); budget,row=_head(snap,host.host_id)
        if budget is None or row is None: return hold("unknown_host_or_empty_queue")
        # Absolutely no substitution of another pressure-fitting request.
        if row["request_id"]!=request_id or type(owner) is not Owner or any(getattr(owner,k)!=row[k] for k in _IDENTITY if k!="request_id"):
            return hold("core_selected_identity_mismatch")
        state=self._pressure.get(host.host_id,GovernorState(host.host_id,host.clock_epoch))
        if state.epoch_id!=host.clock_epoch: return hold("fixture_epoch_mismatch")
        # Unknown/stale consumes no core event; a valid unknown sample advances cursor.
        if not _expected_registry(snap,host.host_id,registry):
            self._pressure[host.host_id]=plan_resumes(state,None,(),now_ms=now_ms).state
            return hold("managed_registry_mismatch")
        measured=assess_sample(sample,expected_host=host,expected_families=registry,
            previous_cursor=self._cursors.get(host.host_id),now_monotonic_ns=now_ns)
        if measured.accepted: self._cursors[host.host_id]=measured.new_cursor
        if measured.status is not AssessmentStatus.OBSERVED or measured.summary.advisory_available_mib is None:
            self._pressure[host.host_id]=plan_resumes(state,None,(),now_ms=now_ms).state
            return hold("sensor_"+measured.status.value)
        # This example has no authenticated mapping between pressure preview
        # tickets and core lifecycle receipts. Never accept ticket-accounting
        # acknowledgements, even if the host reports sufficient active count.
        # Retain all preview reservations conservatively until a future design
        # explicitly connects the exact identities and completion witnesses.
        if type(observation) is HostObservation and (type(observation.accounted_tickets) is not tuple or observation.accounted_tickets):
            self._pressure[host.host_id]=plan_resumes(state,None,(),now_ms=now_ms).state
            return hold("unbound_pressure_accounting")
        # Managed-family lifecycle must be consistent with core fixture
        # accounting; readiness is not inferred from this observation.
        held_states={r["request_id"]:r["state"] for r in snap["sessions"] if r["host_id"]==host.host_id and r["state"] in _HELD}
        for family in sample.families:
            state_name=held_states[family.binding.request_id]
            consistent=(family.state is Lifecycle.STARTING if state_name=="reserved"
                        else family.state in (Lifecycle.ACTIVE,Lifecycle.IDLE))
            if not consistent:
                self._pressure[host.host_id]=plan_resumes(state,None,(),now_ms=now_ms).state
                return hold("managed_lifecycle_mismatch")
        # Physical host capacity and host-wide occupancy are explicit input,
        # separate from configured core budget and managed-family counts.
        summary=measured.summary
        if (type(observation) is not HostObservation or observation.host_id!=host.host_id or
                observation.epoch_id!=host.clock_epoch or observation.observed_ms!=sample.observed_monotonic_ns//1_000_000 or
                observation.total_memory_mib!=host.capacity_mib or observation.available_memory_mib!=summary.available_mib or
                budget["capacity_mib"]>host.capacity_mib or
                any(type(x) is not int for x in (observation.active_agents,observation.resident_processes,observation.starting_agents)) or
                observation.active_agents<summary.active_count+summary.starting_count or
                observation.starting_agents<summary.starting_count or observation.resident_processes<summary.family_count):
            self._pressure[host.host_id]=plan_resumes(state,None,(),now_ms=now_ms).state
            return hold("host_wide_observation_missing_or_incoherent")
        # Empty request preview only advances pressure observation/time; no ticket.
        observed=plan_resumes(state,observation,(),now_ms=now_ms)
        self._pressure[host.host_id]=observed.state
        if observed.hold_reason: return hold("pressure_"+observed.hold_reason)
        # Bind exact independently provided fixture target/revision and latest receipt.
        try:
            selected={k:row[k] for k in _IDENTITY}
            target=self.codec.core_target(selected,worktree_ref=worktree_ref,run_ref=run_ref,revision_ref=revision_ref)
            checked=self.continuity.check_target(target,expected_receipt_sha256=receipt_sha256)
            context=next((r for r in self.continuity.snapshot(now=now_s)["sessions"] if r["target"]==target),None)
        except ContinuityError:
            return hold("continuity_unknown_identity")
        if (checked["status"]!="known_current_fixture" or checked.get("exact_receipt_matched") is not True or
                context is None or context["latest_receipt_sha256"]!=receipt_sha256 or context["state"]!="pending" or
                not 0<=now_s-context["observed_at"]<=90):
            return hold("continuity_stale_or_mismatched_fixture")
        if (budget["reserved_mib"]+row["memory_mib"]>budget["capacity_mib"] or budget["reserved_slots"]>=budget["slots"] or budget["starting_slots"]>=budget["startup_slots"]):
            return hold("core_selected_head_capacity_wait")
        # Pressure only the core-selected head, not the queue; never skip aged background.
        preview=plan_resumes(observed.state,observation,(ResumeRequest(request_id,0,row["memory_mib"],expected_processes,row["priority"]=="interactive"),),now_ms=now_ms)
        if (len(preview.tickets)!=1 or preview.tickets[0].request_id!=request_id or preview.hold_reason):
            reason=preview.hold_reason or (preview.deferred[0].reason if preview.deferred else "no_preview")
            return hold("pressure_"+reason)
        # These are in-memory resource proposals only; no real resource binding.
        try:
            claim=self.resources.claim(owner,resources,request_id=request_id,ttl=120,now=now_s)
        except ResourceError:
            return hold("resource_observation_invalid")
        if claim.status!="proposed" or claim.duplicate or claim.authorized or claim.executed:
            return hold("resource_"+claim.reason)
        # Compare again before invoking the fixture store; in this single-owner
        # scenario no other writers exist. A changed snapshot leaves the proposal
        # held for explicit review, not automatic release. NOT an atomic boundary.
        if self.core.snapshot()["sequence"]!=snap["sequence"]:
            return hold("core_snapshot_changed_proposal_held")
        self._event_ids.add(event_id)
        try:
            admission=self.core.admit(host.host_id,event_id)
        except GovernorError:
            return hold("core_fixture_error_proposal_held",True)
        after=self.core.snapshot()
        actual=next((r for r in after["sessions"] if r["request_id"]==request_id),None)
        if (admission.decision!="reserved" or admission.request_id!=request_id or actual is None or
                actual["state"]!="reserved" or actual["reservation_id"]!=admission.reservation_id or
                after["sequence"]<=snap["sequence"] or admission.sequence!=after["sequence"]):
            return hold("core_fixture_mismatch_proposal_held",True)
        # Keep advisory pressure proposal state conservatively; do not count it
        # as another core reservation or infer completion from a core receipt.
        self._pressure[host.host_id]=preview.state
        return ReviewResult("fixture_reserved","core_accounting_only",request_id,True,admission.reservation_id)


def record_context(ledger,codec,row,*,worktree_ref,run_ref,revision_ref,now_s):
    """Invented first selected-export receipt; not evidence of native history."""
    target=codec.core_target({k:row[k] for k in _IDENTITY},worktree_ref=worktree_ref,run_ref=run_ref,revision_ref=revision_ref)
    src={"source_type":"operator_fixture","source_session_id":codec.reference("source_session_id",row["session_id"]),
         "source_epoch_id":codec.reference("source_epoch_id","fixture-export-epoch"),"export_id":codec.reference("export_id",row["request_id"]),"source_seq":1}
    receipt=make_receipt(target=target,source=src,seq=1,previous_sha256=None,observed_at=now_s,
        kind="session_open",state=row["state"],location_id=codec.reference("location_id",worktree_ref))
    ledger.append(receipt)
    return receipt["receipt_sha256"]


def demo():
    """78 resumes held under synthetic pressure; independent host proceeds."""
    with TemporaryDirectory(prefix="wg-review-fixture-") as d:
        with Governor.create(Path(d)/"review.sqlite3") as g:
            g.register_host(Host("primary",8192,6,2)); g.register_host(Host("secondary",2048,2,1))
            for i in range(78): g.enqueue(Session("primary","repo",f"ws-{i}",f"s-{i}","fixture",f"resume-{i}",512))
            g.enqueue(Session("secondary","repo","side-ws","side-session","fixture","side-request",256,"interactive"))
            ledger=ContinuityLedger(); codec=FixtureIdCodec(b"fixture-review-key:"+b"x"*14); claims=ResourceGovernor()
            review=FixtureReview(g,ledger,codec,claims); outputs=[]
            for host_id,available in (("primary",1024),("secondary",4096)):
                _,row=_head(g.snapshot(),host_id)
                h=HostIdentity(host_id,"epoch-"+("a" if host_id=="primary" else "b")*32,OSName.LINUX,Architecture.X86_64,16384)
                o=Owner(host_id,row["repo_id"],"common-fixture",row["workspace_id"],row["session_id"],row["provider"],1)
                refs=dict(worktree_ref="tree-"+row["workspace_id"],run_ref="run-"+row["request_id"],revision_ref="fixture-revision")
                digest=record_context(ledger,codec,row,**refs,now_s=10)
                claims.observe_owner(o,sequence=1,status="active",observed_at=10,ttl=60,now=10)
                claims.observe_occupancy(o,Resource.workspace(),sequence=1,status="free",observed_at=10,ttl=60,now=10)
                sample=ResourceSample(h,1,10_000_000_000,available,())
                pressure=HostObservation(host_id,h.clock_epoch,10_000,h.capacity_mib,available,0,0,0)
                outputs.append(asdict(review.review(host=h,sample=sample,registry=(),observation=pressure,owner=o,
                    request_id=row["request_id"],**refs,receipt_sha256=digest,resources=(),now_ns=10_000_000_000,
                    event_id="review-"+host_id,expected_processes=1)))
            return {"mode":"offline_fixture","live_ready":False,"authorized":False,"results":outputs,"status":g.snapshot()}


if __name__=="__main__":
    print(json.dumps(demo(),sort_keys=True,indent=2))
