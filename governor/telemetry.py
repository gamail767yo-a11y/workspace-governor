"""Workspace Governor synthetic-only resource/scope observations.

No process scanning, system calls, subprocesses, time reads or admission authority.
The caller supplies a trusted, current host registration, complete managed family
registry, durable cursor and monotonic time in the SAME clock epoch.
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
import re

_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,95}")
_FAMILY = re.compile(r"family-[0-9a-f]{32}")
_EPOCH = re.compile(r"epoch-[0-9a-f]{32}")
MAX_FAMILIES = 10_000
MAX_MIB = (1 << 31) - 1
MAX_COUNTER = (1 << 63) - 1
DEFAULT_MAX_AGE_NS = 30_000_000_000
MAX_AGE_LIMIT_NS = 300_000_000_000


class OSName(str, Enum):
    LINUX = "linux"
    MACOS = "macos"
    WINDOWS = "windows"


class Architecture(str, Enum):
    ARM64 = "arm64"
    X86_64 = "x86_64"


class SensorSource(str, Enum):
    SYNTHETIC = "synthetic"


class Lifecycle(str, Enum):
    ACTIVE = "active"
    IDLE = "idle"
    STARTING = "starting"


class AssessmentStatus(str, Enum):
    OBSERVED = "observed"
    METRICS_UNKNOWN = "metrics_unknown"
    INVALID = "invalid"
    REPLAY = "replay"
    STALE = "stale"


@dataclass(frozen=True, slots=True)
class HostIdentity:
    host_id: str
    clock_epoch: str
    os_name: OSName
    architecture: Architecture
    capacity_mib: int


@dataclass(frozen=True, slots=True)
class ManagedFamilyBinding:
    host_id: str
    repo_id: str
    workspace_id: str
    session_id: str
    provider: str
    request_id: str
    reservation_id: str
    family_token: str


@dataclass(frozen=True, slots=True)
class FamilyObservation:
    binding: ManagedFamilyBinding
    state: Lifecycle
    # Sum of the resident set of each process belonging to the managed family,
    # with shared pages potentially counted more than once.
    resident_mib: int | None
    # Proportional share of resident pages, if measured on Linux; otherwise None.
    pss_mib: int | None


@dataclass(frozen=True, slots=True)
class ResourceSample:
    host: HostIdentity
    sequence: int
    observed_monotonic_ns: int
    available_mib: int | None
    families: tuple[FamilyObservation, ...]
    source: SensorSource = SensorSource.SYNTHETIC


@dataclass(frozen=True, slots=True)
class SampleCursor:
    host: HostIdentity
    source: SensorSource
    sequence: int
    observed_monotonic_ns: int


@dataclass(frozen=True, slots=True)
class ResourceSummary:
    family_count: int
    active_count: int
    idle_count: int
    starting_count: int
    # Distinguish unknown total from measured zero. Known subtotal is diagnostic.
    resident_mib: int | None
    resident_known_subtotal_mib: int
    resident_unknown_count: int
    pss_mib: int | None
    pss_known_subtotal_mib: int
    pss_unknown_count: int
    available_mib: int | None
    # Conservative *observation*, never an admission decision or reservation.
    advisory_available_mib: int | None


@dataclass(frozen=True, slots=True)
class SampleAssessment:
    status: AssessmentStatus
    reason: str
    new_cursor: SampleCursor | None = None
    summary: ResourceSummary | None = None

    @property
    def accepted(self) -> bool:
        return self.status in (AssessmentStatus.OBSERVED, AssessmentStatus.METRICS_UNKNOWN)


def _integer(value: object, minimum: int, maximum: int) -> bool:
    # bool is an int subclass and is deliberately not a numeric observation.
    return type(value) is int and minimum <= value <= maximum


def _id(value: object) -> bool:
    return type(value) is str and _ID.fullmatch(value) is not None


def _token(value: object, pattern: re.Pattern[str]) -> bool:
    return type(value) is str and pattern.fullmatch(value) is not None


def _optional_mib(value: object) -> bool:
    return value is None or _integer(value, 0, MAX_MIB)


def _host_valid(host: object) -> bool:
    return (
        type(host) is HostIdentity
        and _id(host.host_id)
        and _token(host.clock_epoch, _EPOCH)
        and type(host.os_name) is OSName
        and type(host.architecture) is Architecture
        and _integer(host.capacity_mib, 1, MAX_MIB)
    )


def _binding_valid(binding: object, host_id: str) -> bool:
    return (
        type(binding) is ManagedFamilyBinding
        and all(_id(v) for v in (
            binding.host_id, binding.repo_id, binding.workspace_id,
            binding.session_id, binding.provider, binding.request_id,
            binding.reservation_id,
        ))
        and binding.host_id == host_id
        and _token(binding.family_token, _FAMILY)
    )


def _registry(bindings: object, host_id: str) -> dict[str, ManagedFamilyBinding] | None:
    if type(bindings) is not tuple or len(bindings) > MAX_FAMILIES:
        return None
    found: dict[str, ManagedFamilyBinding] = {}
    reservations: set[str] = set()
    sessions: set[tuple[str, str]] = set()
    requests: set[str] = set()
    for binding in bindings:
        if not _binding_valid(binding, host_id):
            return None
        # Core binds repo/provider to host-local workspace+session; changing repo
        # cannot create another active identity for the same session scope.
        key = (binding.workspace_id, binding.session_id)
        if (
            binding.family_token in found
            or binding.reservation_id in reservations
            or key in sessions
            or binding.request_id in requests
        ):
            return None
        found[binding.family_token] = binding
        reservations.add(binding.reservation_id)
        sessions.add(key)
        requests.add(binding.request_id)
    return found


def _cursor_valid(cursor: object, host: HostIdentity) -> bool:
    return (
        type(cursor) is SampleCursor
        and _host_valid(cursor.host)
        and cursor.host == host
        and cursor.source is SensorSource.SYNTHETIC
        and _integer(cursor.sequence, 1, MAX_COUNTER)
        and _integer(cursor.observed_monotonic_ns, 0, MAX_COUNTER)
    )


def _reject(status: AssessmentStatus, reason: str) -> SampleAssessment:
    # An invalid/stale/replayed record cannot yield metrics or overwrite a cursor.
    return SampleAssessment(status=status, reason=reason)


def assess_sample(
    sample: ResourceSample,
    *,
    expected_host: HostIdentity,
    expected_families: tuple[ManagedFamilyBinding, ...],
    previous_cursor: SampleCursor | None,
    now_monotonic_ns: int,
    max_age_ns: int = DEFAULT_MAX_AGE_NS,
) -> SampleAssessment:
    """Pure validation and advisory summary. No admission, stop or spawn authority.

    Persist new_cursor atomically with the accepted input before consuming it.
    Pass last durable cursor on each invocation. None is only for initial,
    explicitly registered clock epoch; the function never trusts an epoch reset.
    """
    if not _host_valid(expected_host):
        return _reject(AssessmentStatus.INVALID, "invalid_expected_host")
    registry = _registry(expected_families, expected_host.host_id)
    if registry is None:
        return _reject(AssessmentStatus.INVALID, "invalid_expected_registry")
    if not _integer(now_monotonic_ns, 0, MAX_COUNTER) or not _integer(max_age_ns, 1, MAX_AGE_LIMIT_NS):
        return _reject(AssessmentStatus.INVALID, "invalid_clock_policy")
    if previous_cursor is not None and not _cursor_valid(previous_cursor, expected_host):
        return _reject(AssessmentStatus.INVALID, "cursor_scope_mismatch")
    if type(sample) is not ResourceSample or not _host_valid(sample.host):
        return _reject(AssessmentStatus.INVALID, "invalid_sample")
    if sample.host != expected_host or sample.source is not SensorSource.SYNTHETIC:
        return _reject(AssessmentStatus.INVALID, "sample_scope_mismatch")
    if not _integer(sample.sequence, 1, MAX_COUNTER) or not _integer(sample.observed_monotonic_ns, 0, MAX_COUNTER):
        return _reject(AssessmentStatus.INVALID, "invalid_sample_clock")
    if sample.observed_monotonic_ns > now_monotonic_ns:
        return _reject(AssessmentStatus.INVALID, "future_sample")
    if previous_cursor is not None and (
        sample.sequence <= previous_cursor.sequence
        or sample.observed_monotonic_ns <= previous_cursor.observed_monotonic_ns
    ):
        return _reject(AssessmentStatus.REPLAY, "non_monotonic_sample")
    if now_monotonic_ns - sample.observed_monotonic_ns > max_age_ns:
        return _reject(AssessmentStatus.STALE, "sample_expired")
    if not _optional_mib(sample.available_mib) or (
        sample.available_mib is not None and sample.available_mib > sample.host.capacity_mib
    ):
        return _reject(AssessmentStatus.INVALID, "invalid_host_available")
    # A partial observation cannot mean the missing reservation has died/stopped.
    if type(sample.families) is not tuple or len(sample.families) != len(registry):
        return _reject(AssessmentStatus.INVALID, "incomplete_family_scope")
    seen: set[str] = set()
    active = idle = starting = rss_known = rss_unknown = pss_known = pss_unknown = 0
    for obs in sample.families:
        if type(obs) is not FamilyObservation or not _binding_valid(obs.binding, expected_host.host_id):
            return _reject(AssessmentStatus.INVALID, "invalid_family")
        token = obs.binding.family_token
        if token in seen or registry.get(token) != obs.binding:
            return _reject(AssessmentStatus.INVALID, "family_scope_mismatch")
        seen.add(token)
        if type(obs.state) is not Lifecycle:
            return _reject(AssessmentStatus.INVALID, "unknown_lifecycle")
        if not _optional_mib(obs.resident_mib) or not _optional_mib(obs.pss_mib):
            return _reject(AssessmentStatus.INVALID, "invalid_family_metric")
        # This contract's PSS is Linux proportional set size, not footprint or
        # working set on another OS. No fabricated substitute.
        if obs.pss_mib is not None and (
            sample.host.os_name is not OSName.LINUX
            or obs.resident_mib is None
            or obs.pss_mib > obs.resident_mib
        ):
            return _reject(AssessmentStatus.INVALID, "inconsistent_pss")
        if obs.state is Lifecycle.ACTIVE:
            active += 1
        elif obs.state is Lifecycle.IDLE:
            idle += 1
        else:
            starting += 1
        if obs.resident_mib is None:
            rss_unknown += 1
        else:
            rss_known += obs.resident_mib
        if obs.pss_mib is None:
            pss_unknown += 1
        else:
            pss_known += obs.pss_mib
    if seen != registry.keys():
        return _reject(AssessmentStatus.INVALID, "incomplete_family_scope")
    required_metrics_known = sample.available_mib is not None and rss_unknown == 0
    summary = ResourceSummary(
        family_count=len(seen), active_count=active, idle_count=idle,
        starting_count=starting,
        resident_mib=rss_known if rss_unknown == 0 else None,
        resident_known_subtotal_mib=rss_known,
        resident_unknown_count=rss_unknown,
        pss_mib=pss_known if pss_unknown == 0 else None,
        pss_known_subtotal_mib=pss_known,
        pss_unknown_count=pss_unknown,
        available_mib=sample.available_mib,
        advisory_available_mib=sample.available_mib if required_metrics_known else None,
    )
    # Record structurally valid samples even when metrics are unknown, preventing
    # an older "healthy" sample from becoming fresh after unknown telemetry.
    cursor = SampleCursor(sample.host, sample.source, sample.sequence, sample.observed_monotonic_ns)
    return SampleAssessment(
        AssessmentStatus.OBSERVED if required_metrics_known else AssessmentStatus.METRICS_UNKNOWN,
        "synthetic_observation_only" if required_metrics_known else "required_metric_unknown",
        cursor, summary,
    )


def synthetic_resume_storm() -> tuple[HostIdentity, tuple[ManagedFamilyBinding, ...], ResourceSample]:
    """Deterministic 78-family starting storm, not a reading of a real machine."""
    host = HostIdentity("fixture-host", "epoch-" + "01" * 16, OSName.MACOS, Architecture.ARM64, 24_576)
    bindings = tuple(
        ManagedFamilyBinding(
            host.host_id, "fixture-repo", f"workspace-{n}", f"session-{n}",
            "fixture-provider", f"request-{n}", f"reservation-{n}", f"family-{n:032x}",
        )
        for n in range(1, 79)
    )
    sample = ResourceSample(
        host, 1, 10_000_000_000, 1_024,
        tuple(FamilyObservation(b, Lifecycle.STARTING, 768, None) for b in bindings),
    )
    return host, bindings, sample
