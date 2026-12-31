# Local release verification

The public source was extracted from the independently reviewed v0.2 owned-fixture preview. Its Python package and existing tests were retained byte-for-byte. Public README, provenance, contributor/security/license/CI documents and original examples were added separately. Remote CI has not been executed here.

## Actual quick start

- `python -m unittest discover -s tests -q` — **145/145** tests passed on the cloud Linux Python runtime.
- `python -m governor demo` — 83 fixture sessions across two synthetic hosts; no live readiness.
- `python -m governor.review_demo` — the selected synthetic pressure/continuity/collision composition completed locally.
- `python -m governor monitor-demo --budget-mib 16` — fresh local run: 7 running/RSS observations, 6 interval CPU measurements, largest sampled RSS 7.125 MiB, 0 over-budget readings, owned child exit 0, final synthetic reservation 0.
- `python -m governor monitor-demo --budget-mib 1` — a separate fresh run: 6 running/RSS observations, 5 interval CPU measurements, largest sampled RSS 7.125 MiB, 6 over-budget readings; no signals, owned child exit 0, final synthetic reservation 0.
- `python -m governor monitor-demo --format html` — a separate actual command returned self-contained historical HTML.

The checked-in examples are the exact earlier reviewed v0.2 captures (7 running readings in each). The screenshot is the actual browser render of the checked-in 1 MiB example; 1440, 390 and 320 widths were checked for normal and low-budget reports in Chrome, with no overflow, script errors or external page requests. New run values differ naturally; reports do not imply live monitoring or authorization. The cloud Linux Chromium binary was unavailable for a new screenshot, so the already verified matching browser image was retained, not reconstructed.

The original source/test archive was independently reviewed before packaging. No user process, actual provider or arbitrary PID/command was exercised. No host-wide resources or physical savings were measured.
