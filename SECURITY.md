# Security policy

Workspace Governor v0.2 is a local preview, not a production process supervisor or security boundary. Its queue, pressure, continuity, and lease accounting are synthetic. The explicit `monitor-demo` command observes only one fixed benign child it owns. It accepts no arbitrary PID or command. Do not use a fixture reservation, recommendation, or receipt to authorize a real process or provider action.

## Reporting an issue

Use GitHub's private vulnerability-reporting channel if enabled for this repository. Otherwise request a private reporting channel in a minimal issue without exploiting or disclosing sensitive details. Include affected version, a reproducible **synthetic** test case, expected behavior, actual behavior, and relevant environment. Do not post credentials, actual process identifiers, private paths, logs from agent sessions, or user data.

We prioritize incorrect authorization claims, identity mismatch or replay promotion, stale observation reuse, and unbounded resource behavior. Production hardening, independently authenticated telemetry, and arbitrary workload execution are explicitly outside the current trust model.
