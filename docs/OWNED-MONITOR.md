# v0.2: read-only owned-fixture resource timeline

The original v0.1 queue, transaction authority, synthetic host pressure policy,
continuity/resource leases, dashboard and 78-resume stress fixtures remain
unchanged. **No physical resources or actual host-wide telemetry are inferred
from that synthetic inventory.** v0.2 adds an explicitly invoked, local,
single-child measurement demonstration. It is not a general process manager,
agent adapter, protected supervisor, host admission, production deployment or
independent resource savings proof.

## Actual local fixture (opt in)

```sh
python -m governor monitor-demo
python -m governor monitor-demo --budget-mib 1
python -m governor monitor-demo --format html > my-owned-fixture.html
```

The CLI accepts only a fixture reservation size (integer 1–512 MiB, default
16) and report format. It accepts **no PID, command, script, path, agent,
worktree, provider credentials or arbitrary workload input.** It runs exactly
one owned Python interpreter (`-I -S`, fixed 2 MiB allocation touching pages,
360 ms sleep, no inherited environment except Windows SystemRoot if necessary,
stdin/stdout/stderr discarded), once per explicit command. It does not execute
shell/agent/user code, inspect process lists, use network or interact with
other/user processes. No `kill`, `terminate`, signal, hibernate or retry.
The fixture normally exits by itself; the bounded wait does not turn timeouts
into exit evidence. An unexpected accounting failure waits only for its own
fixed child, not another process, without forced termination. Use an isolated
trusted CLI process (not a program with an external SIGCHLD reaper manipulating
its direct child handle). This is not an in-process security sandbox.

On Linux the monitor reads only `/proc/<owned-child-pid>/stat` (4 KiB cap,
no fallback command or scan). Read through EOF and require complete modern
Linux stat record (at least all fields through 52 and terminal newline); a
partial/truncated digit cannot become a smaller RSS observation. Direct `Popen.poll()` before and after the read
fences the child PID lifetime; parent PID and exact initial start ticks are
bound and checked again on each sample. Once the child has exited/reaped, no
more proc reads for that PID. Foreign identity or regressed CPU counter holds
further process observations; the same identity’s cumulative CPU high-water
survives unavailable gaps while interval baseline resets. Typed unavailable/
malformed readings do not reuse older data. Linux kernel start ticks are boot-relative; public report
contains verified-identity flag and boot-relative start milliseconds (when
clock units known), not PID/PPID/name. On platforms without supported procfs
(or missing unit/field access), corresponding resource fields are unknown; a
direct owned child exit can still be observed. No unowned process is read.

Actual observations: RSS pages × local OS page size, process user+system CPU
ticks / clock ticks per second, and two-sample interval CPU percent of **one
CPU**, not whole-machine CPU load. A first/missing/clock-quantized or too-old
interval is unknown; zero measured CPU during sleep is valid. RSS includes the
interpreter and its allocated pages, is not unique memory or unified-memory
RSS accounting, and the largest sampled value is not the true peak. The
monotonic observation call duration measures this Python read path, not
provider startup/restart speed or overhead of a live supervisor. At most eight
regular samples, 50 ms interval, two-second owned-child wait, no signals.

## Recommendation versus measurement

The fixture opens its own temporary v0.1 Governor database and reserves one
synthetic slot and predeclared MiB. The explicitly requested smoke child is
launched by the fixture code, **not by a governor admission grant**. Synthetic
start/settlement records are labelled separately from read-only OS observations.
After an exact direct-child exit (status code returned from its owned handle),
the synthetic accounting demonstration settles its reservation; if exit cannot
be confirmed, accounting holds. The temporary ledger is not merged into a
user's persistent store. A low fixture reservation deliberately demonstrates
`over_budget` from actual RSS without taking an action. This is not a physical
memory reservation or production resource limit.

`recommend(snapshot, now_ns, budget_mib)` compares an exact fresh typed owned
observation to the selected synthetic budget only. The conservative age starts
at the beginning of the read, not display time or end of a delayed call; max
250 ms default TTL, caller can tighten. Invalid timestamps/shape, missing RSS,
expired snapshots or wrong identity yield unknown; no guessed capacity. No
positive/negative recommendation authorizes any action or measures host-wide
headroom. The standalone JSON/HTML is a **historical report** of freshness at
comparison time, not a live dashboard or freshness at viewing time. HTML is
self-contained, no JS, external content or network; JSON has no raw PID/path,
raw process name or host identity. Optional `--format html` produces a fresh
captured run; the bundled [16 MiB report](../examples/owned-monitor-16mib.html) and
[1 MiB report](../examples/owned-monitor-1mib.html) each render their exact saved
JSON for consistent numbers. Low-budget evidence is separate.

## Reproduce and verify

```sh
PYTHONDONTWRITEBYTECODE=1 python -m unittest discover -s tests -v
python -m governor demo  # existing 78-resume fixture unchanged
```

Release verification preserves the original core and all fixture invariants. The public source includes independently reviewed code, its tests, and original bounded examples, without internal archive history or private paths. No actual agent/provider or user's active process was launched/inspected; the actual experiment concerns one owned fixed benign Linux child. Physical/performance benefits for a real workspace remain unverified.
