# Core fixture contract v1

## Identity and data

`Host(host_id, capacity_mib, slots, startup_slots, max_interactive_streak=3)`
configures an immutable accounting budget; it is **not** a measurement of
physical host RAM. Values are bounded positive integers (1–2^31-1 MiB,
1–1024 slots, startup slots <= total, streak 1–32). Booleans are not integers.

`Session(host_id, repo_id, workspace_id, session_id, provider, request_id,
memory_mib, priority="background")` declares a synthetic managed request.
All IDs must be opaque canonical ASCII `[A-Za-z0-9][A-Za-z0-9._:-]{0,95}`;
not prompts, paths, passwords, native process IDs or credentials. A canonical
shape is a validation rule, not secret detection or authentication. Only
trusted fixture callers may construct these values. Identity is bound to
(host_id, workspace_id, session_id), with exact repo and provider.
The global request ID binds one exact request forever. Same scope may have
historical terminal requests but at most one pending/reserved/running request.
Same textual scope on distinct host IDs is separate. Different sessions in one
workspace are allowed at the core layer; no cross-worktree/process exclusivity
is claimed. A separate future boundary must validate physical identity.

## Persistent API, fixture only

- `Governor.create(path)`: explicitly create a new database. Refuses an existing
  path. Invalid/partially created stores are held for inspection, not recreated.
- `Governor(path, read_only=False)`: open an existing versioned store. Missing or
  structurally invalid stores fail closed. Exact schema, quick integrity and
  persisted binding/resource totals checked on reopen; trusted local supervisor
  file ownership is assumed. No independent whole-file rollback protection.
- `register_host(Host)`: immutable accounting budget; exact repeated config safe.
- `enqueue(Session)`: return current stored request; identical request ID/input
  is idempotent, a conflicting replay fails. A demand larger than total host
  budget is `blocked` immediately, not admitted and not blocking others.
- `admit(host_id, event_id)`: choose one request under one SQLite write lock.
  Returns `Admission` with decision `reserved`, `wait`, or `empty`; wait/empty
  never consume capacity. A reservation is an offline accounting record,
  never an execution authorization. An event ID cannot be reused with other
  operation/inputs. Identical event replay returns the original historical
  result, which does not authorize a new dispatch. No implicit retry/replay.
- `start(request_id, reservation_id, event_id)`: synthetic start acknowledgment.
  In this model `reserved` consumes one startup slot; `running` means fixture
  acknowledged ready and still consumes memory and total slot. It is not a
  real process launch or evidence of native readiness. Unknown/stale IDs fail.
- `hold(request_id, reservation_id, event_id)`: mark a held reservation uncertain;
  state remains reserved/running and all accounting is retained. Reopening
  never releases it. No later synthetic start on a held-uncertain reservation.
- `settle(request_id, reservation_id, event_id, receipt=...)`: fixture-only explicit
  matching receipt `fixture_completed` (running), `fixture_never_started`
  (reserved), or `fixture_stopped` (either) changes to completed/released.
  A real runtime would require independent identity-bound process/cessation
  proof; this text enum is not that proof. No untrusted callbacks accepted.
- `snapshot()`: consistent read transaction. State does not mutate on snapshot.
  Reservation states/reasons, historical events and wait previews are advisory.
  User-supplied fixture IDs are not automatically redacted; do not use secrets.

## Fairness

Per host, FIFO within each lane. Up to `max_interactive_streak` distinct
interactive reservations are selected before a pending background head must
be considered; streak is capped and resets on background admission. If the
selected old head cannot fit the budget, the host stops admitting more work
until resources release, with a reason. This deliberately trades utilization
for reducing starvation by small, newer work. It is not a guaranteed latency
bound: progress requires a feasible request, bounded service/settlement of
existing reservations and a caller making new admission attempts. Other hosts
remain independent. No background request exceeds its declared host budget.

Reservation accounting:

- `reserved_mib`: sum of declared memory demands for reserved + running requests.
- `reserved_slots`: count of reserved + running requests.
- `starting_slots`: number of reserved (not yet fixture-ready) requests.
- A waiting selection is checked under the same write transaction as reserve.

The database is bounded to 128 hosts, 10,000 requests and 50,000 mutation-event
IDs. No history eviction or automatic reset. The core is a synthetic scheduler,
not an authoritative measurement of all host resident processes. Real pressure
and physical capacity must have distinct names from fixture accounting.

## Canonical `workspace-governor.status.v1` JSON

```json
{"schema":"workspace-governor.status.v1","mode":"offline_fixture","sequence":5,
 "live_ready":false,"authorized":false,
 "hosts":[{"host_id":"a","capacity_mib":1024,"slots":4,"startup_slots":2,
 "reserved_mib":256,"reserved_slots":1,"starting_slots":1,
 "interactive_streak":1,"max_interactive_streak":3}],
 "sessions":[{"host_id":"a","repo_id":"demo","workspace_id":"w",
 "session_id":"s","provider":"fixture","request_id":"r","priority":"interactive",
 "memory_mib":256,"enqueue_seq":4,"state":"reserved",
 "reservation_id":"res-example","reason":"fixture_reserved"}]}
```

Each row represents a request, including terminal historical rows. Global
request ID and enqueue sequence are unique. A reservation is present for the
reserved/running/completed/released states, absent for pending/blocked.
Reasons for stored rows: queued, capacity_exceeded, fixture_reserved,
fixture_running, fixture_completed, fixture_released, reconciliation_required.
Pending head snapshots can also report capacity_wait, slot_wait, startup_wait,
fairness_wait; a wait is advisory at the instant of observation, not a permit.
Sequence is a local mutation sequence, not wall-clock age or freshness.

## Implementation limits

The database uses one local transaction per mutation, durable SQLite defaults
and trusted fixture writers, not authenticated distributed consensus. Exact
retry of an admission event is historical, not current. Backing store rollback,
privileged host tampering, untrusted clients and an external side-effect commit
boundary remain out of scope. Real OS-wide pressure, exclusive managed family
identity, live launch and provider credentials cannot be inferred from a local
fixture or a returned record. No native process is launched or killed; no
provider is called. This module is not a production safety boundary.
