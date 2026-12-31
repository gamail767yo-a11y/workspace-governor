# Integration and evidence scope

Workspace Governor is an original clean-room project. It was motivated by public user-reported resource/continuity issues, not by copying a previous product's code or claiming compatibility.

- [Orca issue #73080](https://github.com/stablyai/orca/issues/73080): a reported burst of 78 agents resuming after restart and memory pressure. This motivates per-host limits and staggered admission. The original incident was not reproduced here.
- [Orca issue #90906](https://github.com/stablyai/orca/issues/90906): reported provider startup latency and process memory overhead. This motivates separate observations and accounting, not measured provider performance improvements.
- [Orca #60144](https://github.com/stablyai/orca/issues/60144) and [#60214](https://github.com/stablyai/orca/issues/60214): reported continuity/history fragmentation. This motivates explicit selected identity and replay fencing. No provider history is accessed.

## Verified implementation boundaries

The original core SQLite queue/receipt, managed-family telemetry, host pressure preview, continuity, resource collision preview, and static UI modules have independent fixture regressions. The complete 78-resume stress case is synthetic, with deliberately low headroom and a separate host. Core remains the single fixture accounting authority; pressure previews never silently release an unbound reservation. Unknown/stale/foreign observations and competing resource scopes hold. There is no actual provider integration, native process-family census, or OS-wide pressure policy.

v0.2 adds actual **owned local fixture** measurements through `python -m governor monitor-demo`: a fixed short benign child, direct lifetime and Linux proc-stat identity, RSS/CPU samples, freshness and separate synthetic reservation comparison. Process identity changes, incomplete records and CPU rollback across unavailable gaps hold. This does not make production admission, external process control, host capacity inference, protected durability, actual resource savings, or provider performance claims valid.

The source is tested on a cloud Linux Python runtime. It includes 145 unit/integration tests and original local fixture examples. Browser layout was also checked on desktop and mobile widths; local fixture results are historical samples. Platform-specific support, agent integrations and physical performance need separate real-world validation. See [owned monitor](OWNED-MONITOR.md), [core contract](CORE-CONTRACT.md), and [security policy](../SECURITY.md).
