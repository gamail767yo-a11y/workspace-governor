# Workspace Governor synthetic resource observations

This is an isolated candidate, not a live sensor or execution feature. The
module reads no host, process, provider or clock. Its only source is the typed
`SYNTHETIC` fixture source. An accepted sample means validated structured
**observation**, never permission to start, stop, kill, resume, merge or launch
anything. Do not connect this candidate directly to production admission.

## Contract

- `HostIdentity` is an exact registered host, owner-approved boot/clock epoch,
  platform and physical capacity in integer MiB; IDs are opaque, not serial
  numbers. The supervisor supplies the current monotonic timestamp in the
  same clock epoch; wall time is not used.
- Family token is a generated opaque `family-<32 lowercase hex>` identifier
  mapped only in the trusted supervisor registry. The sample must enumerate
  every registered binding, exactly once: host/repo/workspace/session/provider/
  request/reservation/token. Duplicate or unexpected identities, missing family,
  malformed values, unknown lifecycle or wrong OS are rejected. A second
  repo/provider cannot claim the same host-local workspace/session scope, even
  if both appear in the supplied registry. No raw process
  IDs, paths, command lines, environment variables or secrets enter this API.
- Sequence and observed monotonic timestamp strictly increase relative to the
  durable previous cursor. Future, expired (>30 s default), replayed and
  mismatched epoch samples are rejected. Unknown required metrics may be
  accepted as an **unknown** observation so an older healthy record cannot be
  replayed after it. Persist the new cursor atomically with the observation in
  an owner-protected store. Supply `None` only for an explicitly registered
  new epoch with no existing cursor; do not reset after supervisor restart,
  clock ambiguity, or failed collection.
- Active/idle/starting counts derive from complete family observations, never
  an asserted aggregate. Observed idle/absence never proves process death or
  permission to release a reservation. No STOPPED state is accepted.
- Host available memory and family observations use integer MiB, from a
  documented actual memory metric in a future adapter. Use None for unknown,
  not zero. RSS is resident-set sum per non-overlapping managed family (shared
  pages can be counted repeatedly); aggregate family RSS may exceed physical
  capacity and is diagnostic only. PSS (proportional set size) is separate;
  missing/unsupported PSS is None; aggregate total is None if any family's PSS
  is unknown. Do not replace PSS with RSS, private bytes or macOS footprint.
- Host available memory must be independently observed, not capacity minus
  summed RSS. A sample with missing available/RSS metrics has no advisory
  available-memory value. Known zero is distinct from unknown. PSS is optional.
  Even a known advisory value can only inform a conservative block after
  additional trusted integration, never authorize an action.
- A 78-family synthetic resume storm is included to exercise scale and
  accounting without starting any process.

## Future live methods (not implemented or verified)

A new adapter requires separate user permission and availability, exact
protected supervisor ownership of managed children, OS-native stable handle
identity plus creation/start-time verification against reuse, containment and
no untrusted PID/command input. If family membership, identity, measurement
scope or clock cannot be independently confirmed, report unknown/park. No
private user processes, system settings or global scans.

- Linux: kernel [procfs documentation](https://docs.kernel.org/filesystems/proc.html)
  documents `MemAvailable` (a reclaim estimate) and RSS/PSS. Use
  per-managed-child permitted `smaps_rollup` for measured PSS, when available;
  [kernel ABI documentation](https://docs.kernel.org/admin-guide/abi-testing.html)
  documents its rollup semantics. Family identity needs protected creation
  handles / tracked child identities or an already-authorized isolated cgroup
  scope; do not equate cgroup memory charge with process PSS. Host memory
  namespace/container cgroup limits are different scopes.
- macOS: Apple [host_statistics64](https://developer.apple.com/documentation/kernel/1502863-host_statistics64)
  and [Apple DTS discussion](https://developer.apple.com/forums/thread/712940)
  distinguish task/host metrics. Raw VM counters, compression/cache, and
  process footprint are not Linux MemAvailable or PSS. Choose and validate an
  OS-specific availability policy against memory pressure before reporting a
  comparable normalized number; absent this, report None. Use only
  supervisor-owned, permission-supported child observations, PSS None. Do not
  obtain broader task-port privileges.
- Windows: Microsoft documents [GlobalMemoryStatusEx](https://learn.microsoft.com/en-us/windows/win32/api/sysinfoapi/nf-sysinfoapi-globalmemorystatusex)
  and [MEMORYSTATUSEX](https://learn.microsoft.com/en-us/windows/win32/api/sysinfoapi/ns-sysinfoapi-memorystatusex);
  `ullAvailPhys` measures immediately reusable physical memory. For owned
  process handles [GetProcessMemoryInfo](https://learn.microsoft.com/en-us/windows/win32/api/psapi/nf-psapi-getprocessmemoryinfo)
  provides working-set counters. Use supervisor-owned process/job handles (not
  arbitrary PIDs), validate identity/containment, and keep PSS None.
- Live measurements may not be atomic; capture a same-epoch bounded observation
  window and fail closed if freshness/scope exceeds policy. Protect the cursor,
  registry, and OS-specific measurement identity separately from worker data.
  Never infer authorization from process presence, idle state or GUI reports.

No platform was probed in this candidate. These are future methods, not
certification of a live adapter or guarantees about OS/process memory.
