# Security policy

Workspace Governor v0.3 candidate is a local preview, not a production process supervisor or security boundary. Its queue, pressure, continuity, and lease accounting are synthetic. The explicit `monitor-demo` command observes only one fixed benign child it owns. That original command accepts no arbitrary PID or command. The separate Linux `profile-job` requires explicit opt-in and an absolute executable after `--`; it runs only the caller-chosen trusted local job, under ordinary OS permissions, with no implicit shell or inherited secret environment. It will not attach to an existing PID, inspect descendants, send signals, or capture program output into the report. It is **not** a sandbox: do not run untrusted code or jobs that require confinement. Sampling is bounded but waiting for natural exit can take indefinitely; use finite jobs. Do not use a fixture reservation, recommendation, or receipt to authorize a real process or provider action.

## Reporting an issue

Use GitHub's private vulnerability-reporting channel if enabled for this repository. Otherwise request a private reporting channel in a minimal issue without exploiting or disclosing sensitive details. Include affected version, a reproducible **synthetic** test case, expected behavior, actual behavior, and relevant environment. Do not post credentials, actual process identifiers, private paths, logs from agent sessions, or user data.

We prioritize incorrect authorization claims, identity mismatch or replay promotion, stale observation reuse, and unbounded resource behavior. Production hardening, independently authenticated telemetry, and automatic arbitrary workload execution remain outside the current trust model.
