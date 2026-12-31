# Contributing

Thank you for helping improve reliable and honest resource accounting.

1. Work in a local checkout with Python 3.12 or newer. The package has no third-party runtime dependency.
2. Run `python -m unittest discover -s tests -v` before proposing changes.
3. Use original synthetic fixtures or the existing explicit owned-child demo. Never attach to unrelated processes, use real agent credentials, or introduce arbitrary shell execution.
4. Include targeted regressions for identity/freshness/replay behavior, bounded failure, and truthful unknown states. Keep synthetic accounting separate from measured local observations.
5. Describe the scope, test commands, actual results, and what was not tested. An attractive dashboard or successful fixture does not establish live readiness.

Prefer small changes with deterministic tests. Documentation fixes, reproducible bug reports, and independent reviews are welcome. By contributing code you offer it under the repository's MIT license and confirm that you have the right to contribute it.
