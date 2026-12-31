# Workspace Governor

**Measure before you resume. Keep resource observations, reservations, and authority separate.**

[![MIT license · Python 3.12+ · v0.2 local preview](assets/release-badges.svg)](LICENSE)

[▶ Watch the 40-second narrated walkthrough](media/workspace-governor-demo.mp4) · [English SRT captions](media/workspace-governor-demo.srt) · [Quick start](#quick-start)

A small, dependency-free reliability prototype for explicitly managed local workspaces. It combines a deterministic synthetic admission ledger with a real, read-only diagnostic of one fixed **owned child process**. It is not an agent manager and never treats a measured resource value, a synthetic reservation, or an advisory recommendation as permission to execute an action.

![Actual low-budget owned-fixture timeline in Chrome: measured RSS, synthetic reservation, CPU samples, natural exit and accounting settlement](assets/owned-monitor-timeline.png)

*The video uses original English narration and captions, with no music. It shows exact recorded CLI output and the matching actual browser report. Historical cloud Linux fixture: 7.125 MiB largest sampled RSS against a deliberately low 1 MiB synthetic reservation; seven over-budget readings, no signals, natural exit code 0. The screenshot is a real browser render of the [exact example](examples/owned-monitor-1mib.html), not a live dashboard or an imported mockup.*

## Why this exists

A burst of queued sessions can create memory pressure and unclear recovery decisions. Workspace Governor explores a narrower, testable question: **which accounting facts are known, which observations are current, and what must remain on hold?** Instead of borrowing a process name or interpreting a timeout as proof of exit, it binds decisions to explicit scoped evidence.

## Capabilities

| Capability | Evidence level |
| --- | --- |
| Per-host queue, memory/slot reservations, startup cap and fairness | Deterministic synthetic SQLite fixture |
| Conservative pressure and resource-collision previews | Synthetic only; missing/stale/foreign observations hold |
| Selected-context continuity and replay checks | Explicit synthetic scopes; no provider history access |
| Owned local process RSS, CPU, start identity and exit | Actual Linux read of one fixed benign child; no arbitrary PID |
| JSON/HTML timeline and freshness-aware budget comparison | Actual sampled values beside separate synthetic accounting |

## Quick start

Python **3.12+**. No third-party runtime dependencies. Run from the repository directory.

```sh
# Verify the implementation
python -m unittest discover -s tests -v

# Inspect the original 78-resume synthetic stress fixture
python -m governor demo

# Observe one fixed benign child; 16 MiB synthetic reservation
python -m governor monitor-demo --budget-mib 16

# Intentionally low reservation: compare sampled RSS, take no action
python -m governor monitor-demo --budget-mib 1

# Create a self-contained historical HTML report
python -m governor monitor-demo --format html > monitor.html
```

The demonstration explicitly launches one owned sleeping Python fixture with a fixed 2 MiB allocation. It can read only that child's Linux `/proc/<pid>/stat`. It samples PID/parent/start identity, RSS, CPU intervals and time, then observes the direct child's natural exit. Where resources are unavailable, the data stays unknown. It does not enumerate or attach to user/agent processes, send signals, or reinterpret an exit as a live capacity grant.

### Example result

An actual captured 1 MiB fixture run (`examples/owned-monitor-1mib.json`) yielded the following **excerpt** of the JSON summary:

```json
{
  "max_sampled_rss_mib": 7.125,
  "rss_measurements": 7,
  "cpu_interval_measurements": 6,
  "over_budget_observations": 7,
  "exit_code": 0,
  "synthetic_settled": true,
  "final_synthetic_reserved_mib": 0
}
```

The threshold is not a physical memory cap. An over-budget recommendation does not kill, stop, or launch anything. Actual sample values vary with the runtime and machine.

**Browse recorded examples:** [16 MiB JSON](examples/owned-monitor-16mib.json) · [16 MiB HTML](examples/owned-monitor-16mib.html) · [1 MiB JSON](examples/owned-monitor-1mib.json) · [1 MiB HTML](examples/owned-monitor-1mib.html)

## Architecture

```mermaid
flowchart LR
    A[Selected fixture request] --> B[Core synthetic ledger]
    C[Synthetic pressure, continuity, collisions] --> B
    D[Fixed owned child] --> E[Read-only proc-stat and exit]
    B --> F[Advisory comparison]
    E --> F
    F --> G[JSON or static HTML]
```

- **Core:** one SQLite accounting authority for fixture reservations. Exact receipt/replay checks; uncertain release retains capacity.
- **Policy:** pressure preview, startup caps, fairness, collision and continuity rules consume explicitly selected synthetic evidence only.
- **Monitor:** direct owned-child identity, complete bounded proc-stat read, cumulative CPU monotonicity and stale-data hold. Host-wide resources are not measured.
- **Report:** separate actual and synthetic columns; unknown data is never silently treated as zero. No runtime authority.

## What is tested

The v0.2 preview includes **145 local tests** covering the preserved synthetic core, telemetry, pressure, continuity, resource policies and dashboard, plus owned-child resource observations. The original 78-resume fixture has 83 total requests across two synthetic hosts. The new diagnostic tests identity changes, incomplete RSS records, CPU regression across unavailable samples, bounded reads, stale/rollback inputs, natural exit and separate synthetic settlement.

See the [verification record](docs/VERIFICATION.md) for actual local results. A GitHub Actions workflow is included to repeat checks on a Linux runner; its remote status is not assumed.

## Limitations and safety

- This is **not** a production orchestrator, host-wide collector, live scheduler, agent launcher, protected process supervisor, or arbitrary process monitor.
- Only the fixed owned benign local child is actually observed. Linux procfs data is supported; other platforms return typed unknown resource fields where unavailable. General platform compatibility is not claimed.
- RSS is sampled process memory, not peak, unique physical memory, host-wide headroom or unified memory accounting. CPU intervals measure one-core utilization and are quantized by OS ticks.
- All reservation, pressure and continuity logic remains synthetic. A local fixture exit does not prove actual provider cessation or release real capacity.
- Measurements, browser QA and fixture tests are not evidence of real-agent restart speed, savings, or production readiness.

## Documentation

- [Owned monitor contract](docs/OWNED-MONITOR.md)
- [Core API and accounting](docs/CORE-CONTRACT.md)
- [Managed telemetry contract](docs/SENSOR_CONTRACT.md)
- [Pressure policy](docs/resource-policy.md)
- [Resource leases](docs/resource-leases-candidate.md)
- [Provenance and evidence scope](docs/INTEGRATION-PROVENANCE.md)
- [Changelog](CHANGELOG.md) · [Contributing](CONTRIBUTING.md) · [Security](SECURITY.md) · [Notices](NOTICE.md)

## License

[MIT](LICENSE) for the project's original source and documentation. Independent software/service notices are listed in [NOTICE.md](NOTICE.md).
