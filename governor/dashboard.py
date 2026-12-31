"""Standalone, deterministic dashboard for Workspace Governor offline status v1.

No HTTP service, agent invocation, external assets, credentials, terminal logs or
provider command surface. The browser receives a bounded synthetic snapshot and
can only arrange a local priority preview. Source scheduler state is immutable.
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import hmac
import json
from pathlib import Path
import re
import secrets

STATIC = Path(__file__).with_name("static")
SCHEMA = "workspace-governor.status.v1"
IDENT = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]{0,95}\Z")
STATES = {"pending", "reserved", "running", "completed", "released", "blocked"}
PRIORITIES = {"interactive", "background"}
PROVIDERS = {"fixture","codex","claude","opencode","cursor","gemini","pi","grok","copilot","cline","aider","qwen","hermes","mistral"}
REASONS = {"queued", "capacity_exceeded", "capacity_wait", "slot_wait", "startup_wait", "fairness_wait",
           "fixture_reserved", "fixture_running", "fixture_completed", "fixture_released", "reconciliation_required"}
MAX_JSON = 2 * 1024 * 1024
MAX_INT = 2**53 - 1
MAX_SESSIONS = 2000
MAX_HOSTS = 64


def _integer(value, name, *, positive=False, limit=MAX_INT):
    if type(value) is not int or not int(positive) <= value <= limit:
        raise ValueError(f"invalid {name}")
    return value


def _id(value, name):
    if not isinstance(value, str) or not IDENT.fullmatch(value):
        raise ValueError(f"invalid {name}")
    return value


def _rows(value, name, limit):
    if not isinstance(value, list) or len(value) > limit or any(not isinstance(row, dict) for row in value):
        raise ValueError(f"invalid {name}")
    return value


def _validated_inventory(snapshot):
    """Validate exact scopes and budget totals before projection."""
    if (not isinstance(snapshot, dict) or snapshot.get("schema") != SCHEMA or
        snapshot.get("mode") != "offline_fixture" or snapshot.get("live_ready") is not False or
        snapshot.get("authorized") is not False):
        raise ValueError("only explicit unauthorized offline fixtures are supported")
    sequence = _integer(snapshot.get("sequence"), "sequence")
    hosts = {}
    for row in _rows(snapshot.get("hosts"), "hosts", MAX_HOSTS):
        hid = _id(row.get("host_id"), "host_id")
        if hid in hosts:
            raise ValueError("duplicate host_id")
        host = {"host_id": hid}
        for key in ("capacity_mib", "slots", "startup_slots", "max_interactive_streak"):
            host[key] = _integer(row.get(key), key, positive=True, limit=2**31-1)
        for key in ("reserved_mib", "reserved_slots", "starting_slots", "interactive_streak"):
            host[key] = _integer(row.get(key), key, limit=2**31-1)
        if (host["startup_slots"] > host["slots"] or
            host["reserved_mib"] > host["capacity_mib"] or host["reserved_slots"] > host["slots"] or
            host["starting_slots"] > min(host["startup_slots"], host["reserved_slots"]) or
            host["interactive_streak"] > host["max_interactive_streak"]):
            raise ValueError("inconsistent host budget")
        hosts[hid] = host
    if not hosts:
        raise ValueError("no fixture host inventory")
    seen, scopes, active_scopes, enqueue, reservation_ids = set(), {}, set(), set(), set()
    sessions = []
    for row in _rows(snapshot.get("sessions"), "sessions", MAX_SESSIONS):
        session = {key:_id(row.get(key), key) for key in ("host_id","repo_id","workspace_id","session_id","provider","request_id")}
        rid = session["request_id"]
        hid = session["host_id"]
        scope = (hid, session["workspace_id"], session["session_id"])
        if hid not in hosts or rid in seen:
            raise ValueError("foreign host or duplicate request_id")
        seen.add(rid)
        owner=(session["repo_id"],session["provider"])
        if scope in scopes and scopes[scope] != owner:
            raise ValueError("session scope changed repo/provider binding")
        scopes[scope]=owner
        state = row.get("state")
        priority = row.get("priority")
        if not isinstance(state,str) or state not in STATES or not isinstance(priority,str) or priority not in PRIORITIES:
            raise ValueError("invalid state or priority")
        if state in {"pending","reserved","running"}:
            if scope in active_scopes: raise ValueError("duplicate active request for session scope")
            active_scopes.add(scope)
        session["state"],session["priority"] = state,priority
        session["memory_mib"] = _integer(row.get("memory_mib"), "memory_mib", positive=True, limit=2**31-1)
        n = session["enqueue_seq"] = _integer(row.get("enqueue_seq"), "enqueue_seq", positive=True)
        if n in enqueue or n > sequence:
            raise ValueError("invalid enqueue sequence")
        enqueue.add(n)
        aid = row.get("reservation_id")
        session["reservation_id"] = None if aid is None else _id(aid, "reservation_id")
        if (state in {"reserved","running","completed","released"}) != (aid is not None):
            raise ValueError("reservation/state identity mismatch")
        if aid is not None:
            if aid in reservation_ids: raise ValueError("duplicate reservation_id")
            reservation_ids.add(aid)
        reason = row.get("reason")
        # The core documents fixed reasons. Never project arbitrary payloads,
        # raw logs, freeform details or unknown fields into the browser.
        if reason is not None and (not isinstance(reason, str) or reason not in REASONS):
            # Future contract values can be shown only as an unknown reason.
            reason = "unknown"
        session["reason"]=reason
        sessions.append(session)

    by_host = {key:[] for key in hosts}
    for row in sessions:
        by_host[row["host_id"]].append(row)
    for hid,host in hosts.items():
        selected = by_host[hid]
        active = [s for s in selected if s["state"] in {"reserved", "running"}]
        if (host["reserved_mib"] != sum(s["memory_mib"] for s in active) or
            host["reserved_slots"] != len(active) or
            host["starting_slots"] != sum(s["state"] == "reserved" for s in active) or
            len(set(s["reservation_id"] for s in active)) != len(active)):
            raise ValueError("reservation totals do not agree with fixture rows")
        totals = {st:sum(s["state"]==st for s in selected) for st in sorted(STATES)}
        host.update(counts=totals,
                    pending_mib=sum(s["memory_mib"] for s in selected if s["state"]=="pending"),
                    pending_interactive=sum(s["state"]=="pending" and s["priority"]=="interactive" for s in selected))
    return {"schema":SCHEMA,"mode":"offline_fixture","sequence":sequence, "live_ready":False,"authorized":False,
            "hosts":list(hosts.values()),"sessions":sessions,
            "freshness":"unknown","actual_processes":None,"actual_ram_mib":None,
            "scenario":"sample snapshot of managed fixture requests, not machine telemetry"}


def normalize(snapshot, *, alias_key=None):
    """Project a validated snapshot to collision-checked per-view aliases.

    Raw identity fields and the alias key stay in Python. A random key per
    export prevents cross-view correlation; callers may supply a 32-byte secret
    for an installation-wide stable view. Never serialize, store or print it.
    """
    inventory = _validated_inventory(snapshot)
    if alias_key is None:
        alias_key = secrets.token_bytes(32)
    if not isinstance(alias_key, bytes) or len(alias_key) != 32:
        raise ValueError("expected 32-byte alias key")
    reverse = {}
    aliases = {}
    def alias(domain, *parts):
        identity = (domain, *parts)
        if identity not in aliases:
            # Length-delimited JSON tuple plus distinct domain avoids ambiguous
            # concatenation and cross-host/cross-object identity correlation.
            message = json.dumps(identity,ensure_ascii=True,separators=(",",":")).encode("ascii")
            token = domain+"-"+hmac.new(alias_key,message,hashlib.sha256).hexdigest()[:20]
            if token in reverse and reverse[token] != identity:
                raise ValueError("identity alias collision")
            reverse[token] = identity
            aliases[identity] = token
        return aliases[identity]

    for h in inventory["hosts"]:
        h["host_id"] = alias("H",h["host_id"])
    for t in inventory["sessions"]:
        host,repo,workspace,session,request,res = (t[k] for k in ("host_id","repo_id","workspace_id","session_id","request_id","reservation_id"))
        t["host_id"]=alias("H",host)
        t["repo_id"]=alias("R",host,repo)
        t["workspace_id"]=alias("W",host,workspace)
        t["session_id"]=alias("S",host,repo,workspace,session)
        t["request_id"]=alias("Q",host,repo,workspace,session,request)
        t["reservation_id"]=None if res is None else alias("V",host,repo,workspace,session,request,res)
        t["provider"]=t["provider"] if t["provider"] in PROVIDERS else "Unknown"
    inventory["identity_mode"]="opaque_per_view"
    return inventory


def demo_snapshot():
    """Small deterministic schema-compatible UI fixture, not real host memory."""
    hosts = [
        {"host_id":"studio-01","capacity_mib":24576,"slots":8,"startup_slots":2,
         "reserved_mib":10240,"reserved_slots":4,"starting_slots":2,
         "interactive_streak":1,"max_interactive_streak":3},
        {"host_id":"build-02","capacity_mib":16384,"slots":4,"startup_slots":1,
         "reserved_mib":4096,"reserved_slots":1,"starting_slots":0,
         "interactive_streak":0,"max_interactive_streak":3}
    ]
    rows=[]
    def request(i,host,repo,workspace,session,priority,state,memory,provider,reason=None):
        rows.append(dict(host_id=host,repo_id=repo,workspace_id=workspace,session_id=session,
                         provider=provider,request_id=f"request-{i:03d}",state=state,priority=priority,
                         memory_mib=memory,enqueue_seq=i,reservation_id=f"reservation-{i:03d}" if state in {"reserved","running"} else None,
                         reason=reason))
    request(1,"studio-01","landing-kit","web-a","codex-a","interactive","running",3072,"codex")
    request(2,"studio-01","landing-kit","web-a","claude-b","background","running",3072,"claude")
    request(3,"studio-01","landing-kit","web-b","codex-c","background","reserved",2048,"codex")
    request(4,"studio-01","media-lab","motion-v2","claude-a","interactive","reserved",2048,"claude")
    request(5,"build-02","landing-kit","web-a","codex-a","background","running",4096,"codex")
    request(6,"studio-01","docs-lab","api-docs","interactive-01","interactive","pending",1024,"codex","capacity_wait")
    request(7,"studio-01","docs-lab","api-docs","too-large","background","blocked",32768,"codex","capacity_exceeded")
    for i in range(8,86):
        host="studio-01" if i<=63 else "build-02"
        project=("landing-kit","media-lab","docs-lab")[i%3]
        request(i,host,project,"task-"+str(i),"session-"+str(i),"background","pending",
                1024+256*(i%4),"codex" if i%2 else "claude","capacity_wait")
    return {"schema":SCHEMA,"mode":"offline_fixture","sequence":90,"hosts":hosts,
            "sessions":rows,"live_ready":False,"authorized":False}


def render_dashboard(snapshot, *, alias_key=None):
    model=normalize(snapshot,alias_key=alias_key)
    payload=json.dumps(model,ensure_ascii=True,separators=(",",":"),allow_nan=False)
    payload=payload.replace("<","\\u003c").replace(">","\\u003e").replace("&","\\u0026")
    script=(STATIC/"governor.js").read_text(encoding="utf-8")
    css=(STATIC/"governor.css").read_text(encoding="utf-8")
    template=(STATIC/"governor.html").read_text(encoding="utf-8")
    digest=base64.b64encode(hashlib.sha256(script.encode()).digest()).decode()
    # Place data last so a payload cannot affect substitutions.
    return template.replace("{{HASH}}",digest).replace("{{CSS}}",css).replace("{{SCRIPT}}",script).replace("{{MODEL}}",payload)


def main(argv=None):
    p=argparse.ArgumentParser(description=__doc__)
    group=p.add_mutually_exclusive_group(required=True)
    group.add_argument("--status",type=Path)
    group.add_argument("--demo",action="store_true")
    p.add_argument("--output",required=True,type=Path)
    a=p.parse_args(argv)
    try:
        if a.status:
            with a.status.open("rb") as f:
                blob=f.read(MAX_JSON+1)
            if len(blob)>MAX_JSON: raise ValueError("snapshot too large")
            snapshot=json.loads(blob)
        else:
            snapshot=demo_snapshot()
        page=render_dashboard(snapshot)
        with a.output.open("x",encoding="utf-8") as f:
            f.write(page)
    except (OSError,ValueError) as exc:
        p.exit(2,f"workspace governor dashboard: {exc}\n")
    print("Offline fixture preview:",a.output)
    return 0


if __name__=="__main__":
    raise SystemExit(main())
