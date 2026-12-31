"""Offline host resource/resume policy. Only explicit synthetic/trusted inputs.

This module produces fixture-only reservation previews, not process-launch commands or grants. Never
use a Plan as evidence of live host health or authorization. A single owner must
serialize transitions and persist the returned state before dispatching a ticket.
"""
from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field, replace
import re
from typing import Sequence

MAX_QUEUE = 4096
MAX_DISPATCHES = 8192
MAX_INT = (1 << 63) - 1
MAX_MEMORY = 1 << 40  # MiB; structural bound, not a measurement
_ID = re.compile(r"[A-Za-z0-9_.:-]{1,96}\Z", re.ASCII)


def _id(v: object) -> bool:
    return type(v) is str and len(v) <= 96 and _ID.fullmatch(v) is not None


def _num(v: object, lo: int = 0, hi: int = MAX_INT) -> bool:
    return type(v) is int and lo <= v <= hi


@dataclass(frozen=True, slots=True)
class Limits:
    active_cap: int = 4
    resident_cap: int = 6
    inflight_cap: int = 2
    min_free_mib: int = 2048
    recover_extra_mib: int = 512
    sample_ttl_ms: int = 2500
    start_window_ms: int = 5000
    max_starts_per_window: int = 2
    interactive_burst: int = 2  # max consecutive interactive starts when background fits


def _limits_valid(v: object) -> bool:
    return (type(v) is Limits
            and all(_num(n, 1, 4096) for n in (v.active_cap, v.resident_cap, v.inflight_cap))
            and v.inflight_cap <= v.active_cap
            and _num(v.min_free_mib, 1, MAX_MEMORY)
            and _num(v.recover_extra_mib, 1, MAX_MEMORY)
            and v.min_free_mib + v.recover_extra_mib <= MAX_MEMORY
            and _num(v.sample_ttl_ms, 1, 3_600_000)
            and _num(v.start_window_ms, 1, 3_600_000)
            and _num(v.max_starts_per_window, 1, 64)
            and _num(v.interactive_burst, 1, 64))


@dataclass(frozen=True, slots=True)
class AccountedTicket:
    """Synthetic assertion that startup is complete and full peak was reserved.

    This must reflect the same sample's host-wide occupancy. An adapter cannot
    infer completion from PID existence or release the peak during startup.
    """
    ticket_id: str
    accounted_memory_mib: int
    accounted_processes: int
    startup_complete: bool


@dataclass(frozen=True, slots=True)
class HostObservation:
    host_id: str
    epoch_id: str  # bind monotonic sample stream to the policy epoch
    observed_ms: int  # same monotonic epoch as now_ms
    total_memory_mib: int | None
    available_memory_mib: int | None
    active_agents: int | None  # host-wide; include all observed active agents
    resident_processes: int | None  # count workload processes, including unmanaged
    starting_agents: int | None  # host-wide subset of active_agents, not just our pending tickets
    accounted_tickets: tuple[AccountedTicket, ...] = ()
    source_kind: str = "synthetic_fixture"
    # Accounted tickets are exact, currently active launches already included in
    # the aggregate values. An adapter must not infer inclusion merely from age.


@dataclass(frozen=True, slots=True)
class ResumeRequest:
    request_id: str  # opaque, stable unique ID within the epoch; never a command
    queued_ms: int
    expected_memory_mib: int | None  # conservative incremental peak bound
    expected_processes: int | None  # conservative incremental processes
    interactive: bool = False


@dataclass(frozen=True, slots=True)
class Ticket:
    ticket_id: str
    request_id: str
    sequence: int
    issued_ms: int
    reserved_memory_mib: int
    reserved_processes: int
    interactive: bool


@dataclass(frozen=True, slots=True)
class GovernorState:
    host_id: str
    epoch_id: str  # externally supplied, durable unique ID; not silently regenerated on restart
    limits: Limits = field(default_factory=Limits)
    clock_floor_ms: int = 0
    last_sample: HostObservation | None = None
    telemetry_blocked_at_ms: int | None = None  # require a new sample after a telemetry hold
    pending: tuple[Ticket, ...] = ()
    issued_request_ids: frozenset[str] = field(default_factory=frozenset)
    released_sequences: frozenset[int] = field(default_factory=frozenset)
    start_times_ms: tuple[int, ...] = ()
    pressure_latched: bool = False
    interactive_streak: int = 0


@dataclass(frozen=True, slots=True)
class Deferred:
    request_id: str
    reason: str


@dataclass(frozen=True, slots=True)
class Plan:
    state: GovernorState
    tickets: tuple[Ticket, ...] = ()
    deferred: tuple[Deferred, ...] = ()
    hold_reason: str | None = None
    mode: str = field(default="fixture_preview_only", init=False)
    # Effective values include reservations not yet accounted in the sample.
    effective_available_mib: int | None = None
    effective_active_agents: int | None = None
    effective_resident_processes: int | None = None
    effective_starting_agents: int | None = None


@dataclass(frozen=True, slots=True)
class UnstartedReceipt:
    """Trusted assertion no process was created for this exact issued ticket.

    Synthetic here. A live adapter must authenticate/verify this separately.
    No timeout, silence, process name match, or exit guess is sufficient.
    """
    host_id: str
    epoch_id: str
    ticket_id: str
    request_id: str
    observed_ms: int
    no_process_created: bool
    source_kind: str = "synthetic_fixture"


@dataclass(frozen=True, slots=True)
class ReleaseResult:
    state: GovernorState
    released: bool
    reason: str


def _ticket_id(epoch_id: str, n: int) -> str:
    return f"{epoch_id}:{n}"


def _ticket_sequence(epoch_id: str, v: object, issued: int) -> int | None:
    # Check type/length before split or int conversion, even on adversarial input.
    if type(v) is not str or len(v) > 102 or not v.startswith(epoch_id + ":"):
        return None
    part = v[len(epoch_id) + 1:]
    if not 1 <= len(part) <= 4 or not part.isascii() or not part.isdigit():
        return None
    n = int(part)
    if not 1 <= n <= issued or v != _ticket_id(epoch_id, n):
        return None
    return n


def _accounting_shape(v: object) -> bool:
    return (type(v) is AccountedTicket and type(v.ticket_id) is str
            and 1 <= len(v.ticket_id) <= 102
            and _num(v.accounted_memory_mib, 1, MAX_MEMORY)
            and _num(v.accounted_processes, 1, 4096)
            and type(v.startup_complete) is bool and v.startup_complete)


def _obs_shape(v: object, host: str, epoch: str) -> bool:
    return (type(v) is HostObservation and _id(v.host_id) and v.host_id == host
            and _id(v.epoch_id) and v.epoch_id == epoch
            and _num(v.observed_ms)
            and type(v.source_kind) is str and v.source_kind == "synthetic_fixture"
            and (v.total_memory_mib is None or _num(v.total_memory_mib, 1, MAX_MEMORY))
            and (v.available_memory_mib is None or _num(v.available_memory_mib, 0, MAX_MEMORY))
            and (v.active_agents is None or _num(v.active_agents, 0, MAX_INT))
            and (v.resident_processes is None or _num(v.resident_processes, 0, MAX_INT))
            and (v.starting_agents is None or _num(v.starting_agents, 0, MAX_INT))
            and type(v.accounted_tickets) is tuple and len(v.accounted_tickets) <= MAX_DISPATCHES
            and all(_accounting_shape(t) for t in v.accounted_tickets)
            and len({t.ticket_id for t in v.accounted_tickets}) == len(v.accounted_tickets))


def _obs_known(v: HostObservation) -> bool:
    return (v.total_memory_mib is not None and v.available_memory_mib is not None
            and v.active_agents is not None and v.resident_processes is not None
            and v.starting_agents is not None
            and v.available_memory_mib <= v.total_memory_mib
            and v.starting_agents <= v.active_agents <= v.resident_processes
            and len(v.accounted_tickets) <= v.active_agents - v.starting_agents
            and sum(t.accounted_processes for t in v.accounted_tickets) <= v.resident_processes
            and sum(t.accounted_memory_mib for t in v.accounted_tickets)
                <= v.total_memory_mib - v.available_memory_mib)


def _state_valid(s: object) -> bool:
    # This is shape/invariant checking, not authentication or storage durability.
    if (type(s) is not GovernorState or not _id(s.host_id) or not _id(s.epoch_id)
            or len(s.epoch_id) > 90 or not _num(s.clock_floor_ms) or not _limits_valid(s.limits)
            or (s.telemetry_blocked_at_ms is not None
                and not _num(s.telemetry_blocked_at_ms, 0, s.clock_floor_ms))
            or type(s.issued_request_ids) is not frozenset
            or len(s.issued_request_ids) > MAX_DISPATCHES
            or not all(_id(x) for x in s.issued_request_ids)
            or type(s.released_sequences) is not frozenset
            or len(s.released_sequences) > len(s.issued_request_ids)
            or not all(_num(x, 1, len(s.issued_request_ids)) for x in s.released_sequences)
            or type(s.pending) is not tuple or len(s.pending) > s.limits.inflight_cap
            or type(s.start_times_ms) is not tuple
            or len(s.start_times_ms) > s.limits.max_starts_per_window
            or not all(_num(t, 0, s.clock_floor_ms) for t in s.start_times_ms)
            or s.start_times_ms != tuple(sorted(s.start_times_ms))
            or type(s.pressure_latched) is not bool
            or not _num(s.interactive_streak, 0, s.limits.interactive_burst)):
        return False
    if s.last_sample is not None and (not _obs_shape(s.last_sample, s.host_id, s.epoch_id)
                                       or not _obs_known(s.last_sample)
                                       or s.last_sample.observed_ms > s.clock_floor_ms):
        return False
    pending_sequences, pending_ids = set(), set()
    for t in s.pending:
        if (type(t) is not Ticket or not _num(t.sequence, 1, len(s.issued_request_ids))
                or type(t.ticket_id) is not str or t.ticket_id != _ticket_id(s.epoch_id, t.sequence)
                or not _id(t.request_id) or t.request_id not in s.issued_request_ids
                or t.sequence in s.released_sequences or t.sequence in pending_sequences
                or t.request_id in pending_ids or not _num(t.issued_ms, 0, s.clock_floor_ms)
                or not _num(t.reserved_memory_mib, 1, MAX_MEMORY)
                or not _num(t.reserved_processes, 1, 4096) or type(t.interactive) is not bool):
            return False
        pending_sequences.add(t.sequence)
        pending_ids.add(t.request_id)
    if s.last_sample is not None:
        for ack in s.last_sample.accounted_tickets:
            n = _ticket_sequence(s.epoch_id, ack.ticket_id, len(s.issued_request_ids))
            if n is None or n in s.released_sequences or n in pending_sequences:
                return False
    return True


def _request_shape(r: object, now: int) -> bool:
    return (type(r) is ResumeRequest and _id(r.request_id) and _num(r.queued_ms, 0, now)
            and (r.expected_memory_mib is None or _num(r.expected_memory_mib, 1, MAX_MEMORY))
            and (r.expected_processes is None or _num(r.expected_processes, 1, 4096))
            and type(r.interactive) is bool)


def _held(s: GovernorState, reason: str) -> Plan:
    return Plan(state=s, hold_reason=reason)


def _telemetry_held(s: GovernorState, reason: str) -> Plan:
    return _held(replace(s, telemetry_blocked_at_ms=s.clock_floor_ms), reason)


def plan_resumes(state: GovernorState, observation: HostObservation | None,
                 requests: Sequence[ResumeRequest], *, now_ms: int,
                 limits: Limits | None = None) -> Plan:
    """Plan one serialized decision; explicit inputs only, no I/O, sleeps or killing.

    Fail closed on malformed or unknown observations. A valid monotonic clock
    advance is retained even on a hold. A caller must commit ``plan.state``
    before dispatch and must not independently dispatch from multiple states.
    """
    if not _state_valid(state):
        return _held(state, "invalid_state")
    if not _num(now_ms) or now_ms < state.clock_floor_ms:
        return _held(state, "clock_rollback_or_invalid")
    state = replace(state, clock_floor_ms=now_ms)
    cfg = state.limits
    if limits is not None and (not _limits_valid(limits) or limits != cfg):
        return _held(state, "limits_changed_or_invalid")
    if observation is None:
        return _telemetry_held(state, "telemetry_unknown")
    if not _obs_shape(observation, state.host_id, state.epoch_id):
        return _telemetry_held(state, "telemetry_invalid_or_wrong_host")
    if not _obs_known(observation):
        return _telemetry_held(state, "telemetry_unknown_or_inconsistent")
    if observation.observed_ms > now_ms or now_ms - observation.observed_ms > cfg.sample_ttl_ms:
        return _telemetry_held(state, "telemetry_stale_or_future")
    if (state.telemetry_blocked_at_ms is not None
            and observation.observed_ms <= state.telemetry_blocked_at_ms):
        return _held(state, "telemetry_requires_new_sample")
    last = state.last_sample
    if last is not None and (observation.observed_ms < last.observed_ms or
                             (observation.observed_ms == last.observed_ms and observation != last)):
        return _telemetry_held(state, "telemetry_replay_or_conflict")
    accounting = {t.ticket_id: t for t in observation.accounted_tickets}
    for ack in accounting:
        n = _ticket_sequence(state.epoch_id, ack, len(state.issued_request_ids))
        if n is None or n in state.released_sequences:
            return _telemetry_held(state, "telemetry_accounting_conflict")
    for t in state.pending:
        ack = accounting.get(t.ticket_id)
        if ack is not None and (observation.observed_ms <= t.issued_ms
                                or ack.accounted_memory_mib < t.reserved_memory_mib
                                or ack.accounted_processes < t.reserved_processes):
            # Mere process existence is not completion or full peak accounting.
            return _telemetry_held(state, "telemetry_accounting_conflict")
    pending = [t for t in state.pending if t.ticket_id not in accounting]
    starts = [t for t in state.start_times_ms if now_ms - t < cfg.start_window_ms]
    free = observation.available_memory_mib - sum(t.reserved_memory_mib for t in pending)
    active = observation.active_agents + len(pending)
    starting = observation.starting_agents + len(pending)
    resident = observation.resident_processes + sum(t.reserved_processes for t in pending)
    pressure = state.pressure_latched
    if free <= cfg.min_free_mib:
        pressure = True
    elif free >= cfg.min_free_mib + cfg.recover_extra_mib:
        pressure = False
    state = replace(state, last_sample=observation, telemetry_blocked_at_ms=None, pending=tuple(pending),
                    start_times_ms=tuple(starts), pressure_latched=pressure)
    # Bound by length *before* iteration; no arbitrary iterables or coercion.
    if type(requests) not in (tuple, list) or len(requests) > MAX_QUEUE:
        return _held(state, "queue_invalid_or_too_large")
    if any(not _request_shape(r, now_ms) for r in requests):
        return _held(state, "queue_invalid_request")
    if len({r.request_id for r in requests}) != len(requests):
        return _held(state, "queue_duplicate_id")
    denied: dict[str, str] = {}
    available: list[ResumeRequest] = []
    for r in requests:
        if r.request_id in state.issued_request_ids:
            denied[r.request_id] = "already_dispatched"
        elif r.expected_memory_mib is None or r.expected_processes is None:
            denied[r.request_id] = "unknown_reservation"
        else:
            available.append(r)
    queues = [deque(sorted((r for r in available if r.interactive is flag),
                           key=lambda r: (r.queued_ms, r.request_id))) for flag in (False, True)]
    issued: list[Ticket] = []
    seen = set(state.issued_request_ids)
    streak = state.interactive_streak

    def cap_reason() -> str | None:
        if pressure:
            return "memory_pressure_latched"
        if len(seen) >= MAX_DISPATCHES:
            return "epoch_history_full"
        if starting >= cfg.inflight_cap:
            return "inflight_cap"
        if active >= cfg.active_cap:
            return "active_cap"
        if resident >= cfg.resident_cap:
            return "resident_cap"
        if len(starts) >= cfg.max_starts_per_window:
            return "start_ramp"
        return None

    def next_fit(queue: deque[ResumeRequest]) -> ResumeRequest | None:
        while queue:
            r = queue.popleft()
            if free - r.expected_memory_mib < cfg.min_free_mib:
                denied[r.request_id] = "memory_reservation_cap"
            elif resident + r.expected_processes > cfg.resident_cap:
                denied[r.request_id] = "process_reservation_cap"
            else:
                return r
        return None

    global_reason = None
    while queues[0] or queues[1]:
        global_reason = cap_reason()
        if global_reason:
            break
        # Give interactive work priority, but a feasible background request
        # receives a turn after a bounded streak. FIFO ages within each class.
        prefer = 0 if queues[0] and streak >= cfg.interactive_burst else 1
        r = next_fit(queues[prefer]) or next_fit(queues[1 - prefer])
        if r is None:
            break
        serial = len(seen) + 1
        t = Ticket(_ticket_id(state.epoch_id, serial), r.request_id, serial, now_ms,
                   r.expected_memory_mib, r.expected_processes, r.interactive)
        seen.add(r.request_id)
        pending.append(t)
        issued.append(t)
        starts.append(now_ms)
        free -= t.reserved_memory_mib
        active += 1
        starting += 1
        resident += t.reserved_processes
        streak = min(cfg.interactive_burst, streak + 1) if r.interactive else 0
    if global_reason is not None:
        for q in queues:
            for r in q:
                denied[r.request_id] = global_reason
    result_state = replace(state, pending=tuple(pending), issued_request_ids=frozenset(seen),
                           start_times_ms=tuple(starts), interactive_streak=streak)
    return Plan(result_state, tuple(issued), tuple(Deferred(r.request_id, denied[r.request_id])
                                                   for r in requests if r.request_id in denied),
                hold_reason=global_reason, effective_available_mib=free,
                effective_active_agents=active, effective_resident_processes=resident,
                effective_starting_agents=starting)


def release_unstarted(state: GovernorState, receipt: UnstartedReceipt, *, now_ms: int) -> ReleaseResult:
    """Release only a verified no-launch reservation; never stop a process.

    Requests stay in epoch history (no implicit retry). A new request ID is a
    separate scheduler decision. Use a new, fresh host sample for admission.
    """
    if not _state_valid(state):
        return ReleaseResult(state, False, "invalid_state")
    if not _num(now_ms) or now_ms < state.clock_floor_ms:
        return ReleaseResult(state, False, "clock_rollback_or_invalid")
    state = replace(state, clock_floor_ms=now_ms)
    if (type(receipt) is not UnstartedReceipt or not _id(receipt.host_id)
            or receipt.host_id != state.host_id or not _id(receipt.epoch_id)
            or receipt.epoch_id != state.epoch_id or not _id(receipt.request_id)
            or type(receipt.source_kind) is not str or receipt.source_kind != "synthetic_fixture"
            or type(receipt.no_process_created) is not bool or not receipt.no_process_created
            or not _num(receipt.observed_ms, 0, now_ms)
            or now_ms - receipt.observed_ms > state.limits.sample_ttl_ms):
        return ReleaseResult(state, False, "invalid_or_unverified_receipt")
    n = _ticket_sequence(state.epoch_id, receipt.ticket_id, len(state.issued_request_ids))
    if n in state.released_sequences:
        return ReleaseResult(state, False, "already_released")
    ticket = next((t for t in state.pending if t.sequence == n), None)
    if (ticket is None or receipt.request_id != ticket.request_id
            or receipt.observed_ms < ticket.issued_ms):
        return ReleaseResult(state, False, "receipt_not_bound_to_pending_ticket")
    return ReleaseResult(replace(state, pending=tuple(t for t in state.pending if t != ticket),
                                 released_sequences=state.released_sequences | {ticket.sequence},
                                 telemetry_blocked_at_ms=now_ms),
                         True, "verified_unstarted")
