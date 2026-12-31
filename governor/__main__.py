"""Offline fixtures and opt-in direct-child measurement; no provider or host scan."""
from __future__ import annotations
import argparse
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from .core import Governor, GovernorError, Host, Session
from .local_monitor import run_fixture_monitor, MonitorError, DEFAULT_BUDGET_MIB
from .monitor_html import render_monitor_html
from .job_profile import profile_job, render_job_html, DEFAULT_SAMPLES, DEFAULT_INTERVAL_MS


def demo() -> dict:
    """78 simultaneous synthetic background resume requests, four foreground requests and independent host."""
    with TemporaryDirectory(prefix="workspace-governor-fixture-") as tmp:
        with Governor.create(Path(tmp)/"governor.sqlite3") as g:
            g.register_host(Host("atlas-a",8192,6,2))
            g.register_host(Host("atlas-b",4096,2,1))
            for i in range(78):
                g.enqueue(Session("atlas-a","demo-repo",f"work-{i:02d}",f"session-{i:02d}","fixture",f"resume-{i:02d}",512,"background"))
            for i in range(4):
                g.enqueue(Session("atlas-a","demo-repo",f"foreground-{i}",f"interactive-{i}","fixture",f"foreground-{i}",1024,"interactive"))
            g.enqueue(Session("atlas-b","demo-repo","independent","independent","fixture","independent",768))
            for i in range(3):
                a=g.admit("atlas-a",f"demo-admit-{i}")
                assert a.decision=="reserved"
                g.start(a.request_id,a.reservation_id,f"demo-start-{i}")
            g.admit("atlas-a","demo-fairness") # background selected before fourth interactive
            g.admit("atlas-b","demo-other-host")
            return g.snapshot()


def main(argv=None) -> int:
    p=argparse.ArgumentParser(description=__doc__)
    sub=p.add_subparsers(dest="command",required=True)
    sub.add_parser("demo",help="synthetic 78-resume demonstration; no persistence after exit")
    monitor=sub.add_parser("monitor-demo",help="observe one fixed owned sleeping child; no PID or command selection")
    monitor.add_argument("--budget-mib",type=int,default=DEFAULT_BUDGET_MIB,help="synthetic reservation MiB (1–512)")
    monitor.add_argument("--format",choices=("json","html"),default="json",help="historical report format")
    job=sub.add_parser("profile-job",help="Linux: profile one explicitly selected trusted local executable; no PID attachment")
    job.add_argument("--trusted-local-job",action="store_true",help="confirm you choose and trust this non-interactive local job")
    job.add_argument("--budget-mib",type=int,default=64,help="advisory RSS threshold, not a cap (MiB)")
    job.add_argument("--interval-ms",type=int,default=DEFAULT_INTERVAL_MS,help="sample interval (50–200 ms)")
    job.add_argument("--max-samples",type=int,default=DEFAULT_SAMPLES,help="sample limit (1–2000; window ≤ 300 s)")
    job.add_argument("--format",choices=("json","html"),default="json")
    job.add_argument("argv",nargs=argparse.REMAINDER,help="-- /absolute/executable optional-args; no implicit shell")
    status=sub.add_parser("status",help="read-only display of an explicitly selected fixture store")
    status.add_argument("path",type=Path)
    a=p.parse_args(argv)
    try:
        if a.command=="monitor-demo":
            result=run_fixture_monitor(budget_mib=a.budget_mib)
            if a.format=="html":
                print(render_monitor_html(result));return 0
        elif a.command=="profile-job":
            if not a.argv or a.argv[0] != "--":
                raise MonitorError("explicit_command_separator_required")
            result=profile_job(a.argv[1:], budget_mib=a.budget_mib, interval_ms=a.interval_ms,
                               max_samples=a.max_samples, trusted_local_job=a.trusted_local_job)
            print(render_job_html(result) if a.format=="html" else json.dumps(result,sort_keys=True,indent=2))
            code=result['summary']['exit_code']
            return code if code>=0 else 128-code
        elif a.command=="demo":
            result=demo()
        else:
            with Governor(a.path,read_only=True) as g: result=g.snapshot()
        print(json.dumps(result,sort_keys=True,indent=2))
        return 0
    except (GovernorError,MonitorError,OSError) as e:
        print(f"workspace-governor: {e}",file=sys.stderr)
        return 2


if __name__=="__main__":
    sys.exit(main())
