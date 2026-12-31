"""Offline fixtures and explicit owned-child measurement; no provider or host scan."""
from __future__ import annotations
import argparse
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from .core import Governor, GovernorError, Host, Session
from .local_monitor import run_fixture_monitor, MonitorError, DEFAULT_BUDGET_MIB
from .monitor_html import render_monitor_html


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
    status=sub.add_parser("status",help="read-only display of an explicitly selected fixture store")
    status.add_argument("path",type=Path)
    a=p.parse_args(argv)
    try:
        if a.command=="monitor-demo":
            result=run_fixture_monitor(budget_mib=a.budget_mib)
            if a.format=="html":
                print(render_monitor_html(result));return 0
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
