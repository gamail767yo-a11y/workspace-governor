# Original fixture reports

The JSON and matching static HTML files are historical outputs of two explicit `monitor-demo` runs on one owned benign Python child at a time. The 16 MiB and 1 MiB thresholds are synthetic fixture reservations, not physical memory limits. The reports contain only measurements of those short-lived children, separate synthetic accounting, and advisory comparisons. They contain no raw process identifiers or user/agent data.

Reproduce your own observation:

```sh
python -m governor monitor-demo --budget-mib 16
python -m governor monitor-demo --budget-mib 1
python -m governor monitor-demo --format html > monitor.html
```

Actual sampled RSS and observation time vary by machine. Unknown or stale observations stay unknown. A recommendation never authorizes or performs a process action.
