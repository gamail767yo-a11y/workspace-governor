# Changelog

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
