# Direct-child job profile (v0.3 candidate)

## Entry point

`python -m governor profile-job --trusted-local-job --budget-mib 64 -- /absolute/trusted/program args ...`

This explicit CLI executes one **trusted local, non-interactive job** you choose. Do not copy unknown command lines into it. The program itself can act with your OS permissions; the profiler is not a sandbox, network guard or permission system. Exactly one child is started; no shell is implicitly inserted, no PID attachment or process enumeration occurs. The child receives only a fixed system PATH and `LANG=C` from the profiler; no inherited credential variables or Python configuration. It shares the current directory and ordinary user permissions. It receives no stdin; both child output streams go to the observer's stderr, not the JSON/HTML. Child output could itself contain private information, so handle stderr appropriately.

## Evidence and bounds

- Linux-only resource collection from the direct owned PID's complete `/proc/<pid>/stat` record, fenced by before/after checks against the same `Popen` handle. Preserve parent and start identity; missing samples remain unknown; changed identity or regressed counter latches conservative HOLD in the shared monitor.
- RSS is sampled resident pages times page size for the direct child. It is not peak RSS, PSS, combined tree usage, or host RAM. CPU is a tick-based interval percentage of one core; the first sample, missing samples and long gaps leave CPU unknown. A reading taking longer than 250 ms stays unknown for the threshold, and an overage is not action authority.
- Sample interval 50–200 ms, maximum 1–2,000 readings, maximum intended sampling window 300 s. OS delay can lengthen the measured elapsed time. The CLI waits for natural direct-child exit after the sampling window without further measurements or automatic signals/retries. A nonterminating job may hold the foreground CLI indefinitely; choose a finite command. If the observer is interrupted, exit is unknown and the selected job may remain alive; it is not signalled to enforce policy.
- The report does not include raw command, args, PID, parent PID, boot start, child output, cwd or credentials. Direct exit result includes the exit code. The CLI propagates a normal child exit code; signal death is mapped to shell convention `128 + signal`. A report's advisory status does not rewrite child success or failure.
- `over_threshold_observed` means at least one trusted sampled RSS above the selected advisory threshold. `incomplete_observation` means readings are absent/unavailable or sampling ended before direct exit with no observed overage. `no_over_threshold_sample_observed` means no recorded sample exceeded the threshold; it is **not** proof the process stayed within budget between samples. These states do not interact with the synthetic admission ledger.

No real AI sessions, external credentials, non-owned PID, host scan, host-wide pressure, descendent process metrics or resource enforcement are exercised or claimed. Historical v0.2 fixture tests remain unchanged in meaning.
