# Workspace Governor: host pressure preview (isolated fixture candidate)

**Status: synthetic, offline, advisory only.** `governor.resource` has no OS inspection, process spawn/kill, API calls, networking, filesystem access, actual health detection, or authoritative admission. `Plan.mode` is `fixture_preview_only`. The separate core ledger remains authoritative; do not use a preview ticket as a live admission token. No files in DAWN or the core project are changed here.

## Why this exists

Primary reports consulted 2026-12-31:

- [Orca #73080](https://github.com/stablyai/orca/issues/73080) (created 2026-12-18; backlog when checked): reporter described a Mac restart storm of 78 agent sessions with very low free memory, massive load and a watchdog restart; another user on Dec 26 described constrained internet and requested a global active limit. This motivated a 78-request fixture, host-wide concurrency/resident caps and startup ramp, not a claim that our code fixes Orca itself.
- [Orca #90906](https://github.com/stablyai/orca/issues/90906) (created 2026-12-29; backlog when checked): reporter measured slower AGY session startup (median ~4.58 s vs Codex ~0.31 s) and ~1.55 GB for five AGY processes. Provider-ready latency and process-family cost differ. This motivates separate starting/active/resident counts and conservative per-request reservation; these reported numbers are **not** used as a universal host estimate.

## Contract and defaults

Use one durable state per `(host_id, epoch_id)`. Identifiers are bounded opaque ASCII IDs, not terminal commands, paths or secrets. The epoch must uniquely bind the monotonic telemetry stream; never reuse an epoch/reset state merely because a process restarted. The state and limits are immutable and configuration is fixed in that epoch. An owner must serialize pure transitions; re-evaluating an identical old input returns the same preview, so parallel callers must not treat independently returned plans as dispatch authority. Storage, authentication, reliable command execution, sensor cursor validation and live measurement are deliberately out of scope.

```python
from governor.resource import GovernorState, HostObservation, ResumeRequest, plan_resumes
s = GovernorState("fixture-host", "unique-fixture-epoch")
obs = HostObservation("fixture-host", "unique-fixture-epoch", 100,
                      24576, 16384, 0, 0, 0) # total/available MiB, active/resident/starting
q = [ResumeRequest("request-001", 0, 1536, 1, interactive=True)]
p = plan_resumes(s, obs, q, now_ms=100)
assert p.mode == "fixture_preview_only"
assert p.effective_available_mib == 14848
s = p.state # single simulation owner commits before using the next state
```

- Host inputs are explicitly synthetic (`source_kind="synthetic_fixture"`). Even a structurally valid sample cannot prove real sensor authenticity. Memory is aggregate available MiB; count **all relevant active and resident provider workload processes/families, including unmanaged occupancy**, plus all starting agents. The `resident_processes` figure is process count, not a managed-family count. `starting_agents` is a subset of active agents. Do **not** translate the sensor candidate's managed-family count into host-wide process count. Unknown or incoherent counts are a hold, not zero. A future bridge needs verified sources, sequence/restart binding and actual safe upper bounds.
- Default *fixture* limits: 4 active agents, 6 resident workload processes, 2 simultaneously starting, 2048 MiB headroom, +512 MiB hysteresis, 2500 ms sample freshness, 2 previews in a rolling 5000 ms window. These are knobs, not a recommendation/default for every physical Mac or machine.
- Each prospective resume reserves one active/starting slot, conservative incremental peak memory and process count **before** inclusion. Unknown estimates defer that request. Older/same-time conflicting, other-host/epoch, malformed, missing, future or stale samples fail closed. A telemetry hold creates a monotonic barrier; the next known sample must be newer than the barrier (an older healthy sample cannot override a newer unknown). Clock rollback is rejected. Same exact sample can be used only with the updated local state; pending occupancy and rolling ramp still count.
- Pending preview reservations are added to aggregate occupancy, even if this conservatively double-counts a launch already partially visible. No time-based reclaim. A future sample can transfer a pending reservation only with an exact `AccountedTicket(ticket_id, accounted_memory_mib, accounted_processes, startup_complete=True)` asserting **full** peak occupancy and complete startup already reflected in that sample's counts and memory. Proof must be newer than issue, match namespace and satisfy aggregate bounds. No inference from PID/name/existence/elapsed time. If actual usage falls below a conservative estimate, an adapter needs a separate validated upper-bound/lifecycle protocol; this fixture holds rather than guess. A known-completed ticket no longer needs startup reservation; normal host occupancy still counts.
- A separate `release_unstarted` transition requires exact epoch, host, ticket, request, fresh timestamp and explicit trusted no-process-created assertion. It does not call a stop operation. A release keeps request history and does not refund the rolling start quota; a fresh sample is required before more admission previews. A later contradictory acknowledgment is rejected. Unknown launch outcome retains reservation indefinitely until an explicit verified result; this intentionally favors safety over auto-retry.
- A valid plan can return some tickets and a `hold_reason` for the rest. `deferred` reasons are per-request. Above-cap unmanaged occupancy results in no new previews; the policy never kills or evicts anything already running.
- Interactive work starts first, but after two consecutive interactive starts (when background work is feasible), background gets a turn. The streak persists across calls; FIFO age then ID within each class. Infeasible reservations can be skipped, so a large request can starve if memory never becomes available: this is visible as a per-request hold, not a fabricated guarantee of progress. No background/interactive class can override resource constraints.
- Work bounded before scanning: at most 4096 request entries and 8192 epoch request IDs, at most 64 starts per rolling window. Duplicated IDs and malformed shapes fail closed. Full history does not silently forget old IDs; a safe durable epoch migration/continuation protocol is required before more previews. Existing history is not an execution ledger.

A future integration should take only an advisory pressure/capacity decision from this candidate and combine it with the core's atomic admissions. Never replace core's independent startup/active/resident safeguards with this fixture. Partial proof, oversubscribed real process starts, two schedulers consuming the same preview, dishonest/incorrect telemetry, changing memory peaks after readiness, state loss, authenticity, actual process handling and host clock synchronization all require a separately approved live adapter and real tests. The module never claims actual GPU/CPU/thermal state, memory savings, Orca compatibility or application performance.

## Reproducible verification

```sh
PYTHONDONTWRITEBYTECODE=1 python -m unittest discover -s tests -v
```

Measured 19/19 tests passed on cloud Linux x86_64, Python 3.12.16, wall ~0.058 s for unittest (one run). Includes 200 seeded random admission-invariant inputs and a 4096-entry infeasible queue. The 78-request fixture first holds all 78 at 1024 MiB free, then feeds explicit virtual 5-second samples with 3000 ms synthetic startup and 15-second synthetic lifetime. At a simulated 305 seconds all 78 had one preview each and no pending/running fixtures remained, peak effective active=4, resident=4, starting=2, minimum effective available=12288 MiB on healthy simulation samples. This is **not** actual restart duration, real memory consumption, an Orca benchmark, or proof that all 78 live tasks will succeed. It is a deterministic policy invariant on those declared inputs.

Local timing (80 repeats each, five warmups, `time.perf_counter_ns`; fixture only):

| Scenario | p50 | p95 | max |
|---|---:|---:|---:|
| 78-request healthy decision (includes construction) | 0.159 ms | 0.442 ms | 0.518 ms |
| Entire 78-request synthetic lifecycle | 9.855 ms | 13.466 ms | 21.292 ms |
| 4096-request infeasible decision | 7.426 ms | 12.754 ms | 15.984 ms |
| 8192-ID history-full decision | 2.540 ms | 4.591 ms | 6.590 ms |

Reproduce timings (report actual machine values, do not assume previous numbers):

```sh
PYTHONDONTWRITEBYTECODE=1 python - <<'PY'
import sys, time, statistics
sys.path.insert(0,'tests')
from test_resource import *
large=[request(f'r{i}',memory=24576) for i in range(MAX_QUEUE)]
full=replace(state(),issued_request_ids=frozenset(f'h{i}' for i in range(MAX_DISPATCHES)))
for label, fn in [
 ('78 decision',lambda: plan_resumes(state(),host(0),[request(f'r{i:02}') for i in range(78)],now_ms=0)),
 ('78 lifecycle',burst_fixture),
 ('4096 queue',lambda: plan_resumes(state(),host(0),large,now_ms=0)),
 ('8192 history',lambda: plan_resumes(full,host(0),[request('new')],now_ms=0)),
]:
    for _ in range(5): fn()
    times=[]
    for _ in range(80):
        t=time.perf_counter_ns(); fn(); times.append((time.perf_counter_ns()-t)/1e6)
    print(label, statistics.median(times), sorted(times)[75], max(times))
PY
```
