# Changelog

## v0.3.0rc1 — unpublished direct-child profiler candidate

- Added explicit Linux `profile-job` command and a read-only JSON/HTML timeline for one user-selected trusted local executable.
- Bounded sampling, natural direct-child exit and child exit-code propagation; no PID attachment, implicit shell, auto-retry, or signals. A sample window that ends early remains incomplete.
- Added installable wheel metadata and console script; runtime remains standard-library only.
- Extended local regression checks and retained the v0.2 fixture API/behavior.

## v0.2 — owned fixture monitor preview

- Added an explicit read-only child resource diagnostic using Linux proc-stat, exact PID/parent/start identity, CPU tick high-water and monotonic snapshot freshness.
- Added JSON and static HTML timelines comparing actual sampled RSS with a **synthetic** reservation, including over-budget and unknown recommendations.
- Direct owned-child exit remains distinct from synthetic settlement; advisory comparisons do not send signals or authorize actions.
- Complete-record read-through-EOF validation, PID lifetime fences and unavailable-gap counter regression checks.
- Preserved all original synthetic queue, pressure, continuity, leases and dashboard behavior.

## v0.1 — offline admission preview

- SQLite fixture queue, per-host reservation accounting, startup and fairness caps.
- Explicit synthetic resource and continuity evidence, collision preview, and alias-only read-only dashboard.
- No actual agent or provider integration.
