"""Read-only resources for one explicitly launched, owned local fixture child.

No PID/command selection, host scan, provider, signals, attach or scheduler.
The core reservation is a separate synthetic ledger, NEVER OS capacity proof.
"""
from __future__ import annotations

from dataclasses import dataclass
import math
import os
from pathlib import Path
import secrets
import statistics
import subprocess
import sys
from tempfile import TemporaryDirectory
import time

from .core import Governor, GovernorError, Host, Session

SCHEMA = 'workspace-governor.owned-monitor.v1'
PROFILE = 'owned-sleep-fixture-proc-stat-v1'
DEFAULT_BUDGET_MIB = 16
MAX_BUDGET_MIB = 512
SAMPLE_TTL_MS = 250
SAMPLE_INTERVAL_SEC = 0.05
MAX_SAMPLES = 8
WAIT_TIMEOUT_SEC = 2.0
MAX_STAT_BYTES = 4096
MAX_INT = (1 << 63)-1
MIB = 1024*1024
# Fixed harmless fixture, not a caller-supplied program, with bounded memory
# and duration. -I -S isolates the interpreter from environment/user site.
_FIXTURE_CODE = 'import time; x=bytearray(2*1024*1024); x[::4096]=b"\\x01"*(len(x)//4096); time.sleep(0.36)'


class MonitorError(ValueError):
    """Fixed low-detail diagnostic, no paths, process names or private fields."""


def _int(x,lo=0,hi=MAX_INT):
    return type(x) is int and lo<=x<=hi


def _optional_int(x,lo=0,hi=MAX_INT):
    return x is None or _int(x,lo,hi)


def _budget_valid(x):
    return _int(x,1,MAX_BUDGET_MIB)


@dataclass(frozen=True,slots=True)
class Identity:
    pid: int
    parent_pid: int
    start_ticks: int  # Linux boot-relative, not wall-clock time


@dataclass(frozen=True,slots=True)
class ProcStat:
    identity: Identity
    state: str
    rss_pages: int
    cpu_ticks: int


@dataclass(frozen=True,slots=True)
class Snapshot:
    sequence: int
    sampled_from_ns: int
    observed_at_ns: int
    status: str  # running_observed | exited_observed | unknown
    reason: str
    source: str
    identity: Identity | None = None
    rss_bytes: int | None = None
    cpu_ticks: int | None = None
    ticks_per_second: int | None = None
    cpu_percent_one_core: float | None = None
    cpu_interval_ns: int | None = None
    exit_code: int | None = None


@dataclass(frozen=True,slots=True)
class Recommendation:
    status: str  # within_budget | over_budget | unknown | exited
    reason: str
    budget_mib: int
    sample_age_ms: float | None
    observed_rss_bytes: int | None
    remaining_budget_bytes: int | None
    authorized: bool = False
    action_performed: bool = False


def _identity_valid(x):
    return type(x) is Identity and _int(x.pid,1,2**31-1) and _int(x.parent_pid,1,2**31-1) and _int(x.start_ticks,1)


def _decimal(raw,lo=0,hi=MAX_INT):
    # Linux proc fields parsed as exact bounded ASCII integers; no huge ints.
    if type(raw) is not bytes or not 0<len(raw)<=20 or not raw.isdigit():raise MonitorError('proc_stat_malformed')
    v=int(raw)
    if not lo<=v<=hi:raise MonitorError('proc_stat_malformed')
    return v


def parse_proc_stat(raw:bytes,*,expected_pid:int,expected_parent_pid:int)->ProcStat:
    """Pure parser for selected bytes, not a process lookup. No comm/name output."""
    if (type(raw) is not bytes or not 0<len(raw)<=MAX_STAT_BYTES or not _int(expected_pid,1,2**31-1)
            or not _int(expected_parent_pid,1,2**31-1)):
        raise MonitorError('proc_stat_malformed')
    opening=raw.find(b'(');closing=raw.rfind(b')')
    if opening<2 or closing<=opening or raw[closing+1:closing+2]!=b' ':
        raise MonitorError('proc_stat_malformed')
    pid=_decimal(raw[:opening].strip(),1,2**31-1)
    tail=raw[closing+1:]
    # A partial read can truncate a decimal RSS field to a smaller valid
    # integer. Require a complete modern Linux stat record, through field
    # 52 and its terminal newline. Older/unsupported shapes stay unknown.
    if not tail.endswith(b'\n') or tail.count(b'\n')!=1:
        raise MonitorError('proc_stat_incomplete')
    fields=tail.split() # starts at field 3; comm may contain spaces/parentheses
    if not 50<=len(fields)<=64:
        raise MonitorError('proc_stat_incomplete')
    if fields[0] not in (b'R',b'S',b'D',b'T',b't',b'Z',b'X',b'x',b'K',b'W',b'P',b'I') or any(
            not 0<len(v)<=21 or not v.removeprefix(b'-').isdigit() for v in fields[1:]):
        raise MonitorError('proc_stat_malformed')
    ppid=_decimal(fields[1],1,2**31-1)
    if pid!=expected_pid or ppid!=expected_parent_pid:raise MonitorError('owned_identity_mismatch')
    utime,stime=_decimal(fields[11]),_decimal(fields[12])
    start=_decimal(fields[19],1);rss=_decimal(fields[21])
    if utime+stime>MAX_INT:raise MonitorError('proc_stat_malformed')
    return ProcStat(Identity(pid,ppid,start),fields[0].decode('ascii'),rss,utime+stime)


def _proc_config():
    def value(name,maxval):
        try:v=os.sysconf(name)
        except (AttributeError,OSError,ValueError,KeyError):return None
        return v if _int(v,1,maxval) else None
    if not sys.platform.startswith('linux'):return None,None
    return value('SC_PAGE_SIZE',1<<20),value('SC_CLK_TCK',1_000_000)


def _read_owned_stat(pid):
    """Private primitive called ONLY for the owned live Popen handle's PID."""
    if not sys.platform.startswith('linux'):raise MonitorError('procfs_unsupported')
    if not _int(pid,1,2**31-1):raise MonitorError('owned_identity_mismatch')
    try:
        fd=os.open(f'/proc/{pid}/stat',os.O_RDONLY|getattr(os,'O_CLOEXEC',0)|getattr(os,'O_NOFOLLOW',0)|getattr(os,'O_NONBLOCK',0))
        try:
            # Read this one small record through EOF; never trust a prefix.
            parts=[];remaining=MAX_STAT_BYTES+1
            while remaining:
                part=os.read(fd,min(remaining,1024))
                if not part:break
                parts.append(part);remaining-=len(part)
            raw=b''.join(parts)
        finally:os.close(fd)
    except OSError:raise MonitorError('owned_proc_stat_unavailable') from None
    if not raw or len(raw)>MAX_STAT_BYTES:raise MonitorError('proc_stat_malformed')
    return raw


def _snapshot_valid(x):
    if (type(x) is not Snapshot or not _int(x.sequence,1,MAX_SAMPLES+2) or not _int(x.sampled_from_ns)
            or not _int(x.observed_at_ns,x.sampled_from_ns) or type(x.status) is not str or type(x.reason) is not str
            or type(x.source) is not str or not _optional_int(x.rss_bytes) or not _optional_int(x.cpu_ticks)
            or not _optional_int(x.ticks_per_second,1,1_000_000) or not _optional_int(x.cpu_interval_ns,1)
            or not (x.cpu_percent_one_core is None or type(x.cpu_percent_one_core) is float and math.isfinite(x.cpu_percent_one_core) and x.cpu_percent_one_core>=0)
            or not _optional_int(x.exit_code,-255,255)
            or (x.cpu_percent_one_core is None)!=(x.cpu_interval_ns is None)):
        return False
    if x.status=='running_observed':
        return (x.source=='owned_linux_proc_stat' and _identity_valid(x.identity) and x.cpu_ticks is not None
                and x.exit_code is None and (x.cpu_percent_one_core is None or x.ticks_per_second is not None))
    if x.status=='exited_observed':
        return (x.source=='direct_owned_child_exit' and x.exit_code is not None and
                (x.identity is None or _identity_valid(x.identity)) and all(v is None for v in
                    (x.rss_bytes,x.cpu_ticks,x.ticks_per_second,x.cpu_percent_one_core,x.cpu_interval_ns)))
    if x.status=='unknown':
        return x.source=='unavailable' and all(v is None for v in (x.identity,x.rss_bytes,x.cpu_ticks,x.ticks_per_second,
                     x.cpu_percent_one_core,x.cpu_interval_ns,x.exit_code))
    return False


def recommend(snapshot:Snapshot,now_ns:int,budget_mib:int,*,ttl_ms:int=SAMPLE_TTL_MS)->Recommendation:
    """Pure comparison against one predeclared fixture reservation, not host headroom."""
    if not _budget_valid(budget_mib):raise MonitorError('invalid_fixture_budget')
    if not _int(ttl_ms,1,SAMPLE_TTL_MS):raise MonitorError('invalid_freshness_limit')
    if not _snapshot_valid(snapshot) or not _int(now_ns):
        return Recommendation('unknown','snapshot_invalid',budget_mib,None,None,None)
    if now_ns<snapshot.observed_at_ns:
        return Recommendation('unknown','clock_rollback',budget_mib,None,None,None)
    # Use the earliest possible instant of the read for conservative age.
    delta=now_ns-snapshot.sampled_from_ns;age=delta/1e6
    if delta>ttl_ms*1_000_000:return Recommendation('unknown','snapshot_stale',budget_mib,age,None,None)
    if snapshot.status=='exited_observed':
        return Recommendation('exited','direct_child_exit_observed',budget_mib,age,None,None)
    if snapshot.status!='running_observed' or snapshot.rss_bytes is None:
        return Recommendation('unknown','owned_resource_unavailable',budget_mib,age,None,None)
    left=budget_mib*MIB-snapshot.rss_bytes
    return Recommendation('within_budget' if left>=0 else 'over_budget',
        'observed_rss_within_fixture_reservation' if left>=0 else 'observed_rss_exceeds_fixture_reservation',
        budget_mib,age,snapshot.rss_bytes,left)


class _OwnedProcessMonitor:
    """Internal lifetime/identity fences for a direct, explicitly owned Popen."""
    def _init_tracking(self, sample_limit=MAX_SAMPLES+1):
        self.parent=os.getpid()
        self.page_size,self.hz=_proc_config()
        self.identity=None;self.previous=None;self.cpu_high_water=None;self.identity_fault=False;self.clock_fault=False;self.count=0
        self.clock_floor_ns=time.monotonic_ns()
        self.sample_limit=sample_limit

    def _unknown(self,begin,reason):
        self.previous=None
        end=time.monotonic_ns()
        if end<begin or begin<self.clock_floor_ns:
            self.clock_fault=True;reason='owned_clock_regression'
        self.clock_floor_ns=max(self.clock_floor_ns,begin,end)
        return Snapshot(self.count,begin,max(begin,end),'unknown',reason,'unavailable')

    def _exit(self,begin,code):
        self.previous=None
        if not _int(code,-255,255):return self._unknown(begin,'owned_exit_status_unavailable')
        end=time.monotonic_ns()
        if self.clock_fault or end<begin or begin<self.clock_floor_ns:
            self.clock_fault=True;return self._unknown(begin,'owned_clock_regression')
        self.clock_floor_ns=end
        return Snapshot(self.count,begin,end,'exited_observed','owned_child_exit_observed',
                        'direct_owned_child_exit',self.identity,exit_code=code)

    def sample(self):
        if self.count>=self.sample_limit:raise MonitorError('sample_budget_exhausted')
        self.count+=1;begin=time.monotonic_ns()
        if self.clock_fault or begin<self.clock_floor_ns:
            self.clock_fault=True;return self._unknown(begin,'owned_clock_regression')
        # Before/after polling fences PID lifetime. A direct unreaped child
        # cannot have its PID recycled; once reaped we never read that PID.
        try:code=self.child.poll()
        except OSError:return self._unknown(begin,'owned_exit_status_unavailable')
        if code is not None:return self._exit(begin,code)
        if self.identity_fault:return self._unknown(begin,'owned_identity_held')
        if not sys.platform.startswith('linux'):return self._unknown(begin,'procfs_unsupported')
        try:
            raw=_read_owned_stat(self.child.pid)
            stat=parse_proc_stat(raw,expected_pid=self.child.pid,expected_parent_pid=self.parent)
        except MonitorError as e:
            if str(e)=='owned_identity_mismatch':self.identity_fault=True
            try:code=self.child.poll()
            except OSError:code=None
            if code is not None:return self._exit(begin,code)
            return self._unknown(begin,str(e))
        try:code=self.child.poll()
        except OSError:return self._unknown(begin,'owned_exit_status_unavailable')
        if code is not None:return self._exit(begin,code)
        if stat.state in ('Z','X','x'):return self._unknown(begin,'owned_exit_not_confirmed')
        if self.identity is not None and stat.identity!=self.identity:
            self.identity_fault=True;return self._unknown(begin,'owned_identity_mismatch')
        self.identity=stat.identity
        # Missing samples reset only interval baseline, never the cumulative
        # high-water mark of this exact owned identity.
        if self.cpu_high_water is not None and stat.cpu_ticks<self.cpu_high_water:
            self.identity_fault=True;return self._unknown(begin,'owned_counter_regression')
        self.cpu_high_water=stat.cpu_ticks
        rss=stat.rss_pages*self.page_size if self.page_size is not None else None
        if rss is not None and not _int(rss):return self._unknown(begin,'owned_resource_limit')
        end=time.monotonic_ns();percent=None;interval=None
        if end<begin:
            self.clock_fault=True;return self._unknown(begin,'owned_clock_regression')
        old=self.previous
        if old is not None:
            if stat.cpu_ticks<old.cpu_ticks:
                self.identity_fault=True;return self._unknown(begin,'owned_counter_regression')
            dt=end-old.observed_at_ns
            if self.hz is not None and 1_000_000_000<=dt*self.hz and dt<=SAMPLE_TTL_MS*1_000_000:
                value=(stat.cpu_ticks-old.cpu_ticks)*1e9*100.0/(self.hz*dt)
                if math.isfinite(value) and value>=0:percent,interval=value,dt
        result=Snapshot(self.count,begin,end,'running_observed','owned_proc_stat_observed','owned_linux_proc_stat',
                        self.identity,rss,stat.cpu_ticks,self.hz,percent,interval,None)
        self.previous=result;self.clock_floor_ns=end
        return result

class _OwnedFixture(_OwnedProcessMonitor):
    """Private fixed fixture; no arbitrary PID/command/process input."""
    def __init__(self):
        executable=sys.executable
        if type(executable) is not str or not os.path.isabs(executable):raise MonitorError('fixture_interpreter_unavailable')
        self._init_tracking()
        # Do not propagate credentials or Python configuration. Windows may
        # need its system directory; no other inherited environment values.
        env={}
        if sys.platform=='win32' and type(os.environ.get('SystemRoot')) is str:env['SystemRoot']=os.environ['SystemRoot']
        self.child=subprocess.Popen((executable,'-I','-S','-c',_FIXTURE_CODE),stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,env=env,close_fds=True)

    def wait_for_exit(self):
        # Wait for this fixed short child only. No kill/terminate/signal/retry.
        try:self.child.wait(timeout=WAIT_TIMEOUT_SEC)
        except (subprocess.TimeoutExpired,OSError):
            self.count+=1;return self._unknown(time.monotonic_ns(),'owned_wait_timeout')
        return self.sample()


def _ms(ns):return round(ns/1e6,3)
def _mib(b):return None if b is None else round(b/MIB,3)


def _public_snapshot(s):
    return {'status':s.status,'reason':s.reason,'source':s.source,'identity_verified':s.status=='running_observed' and s.identity is not None,
            'start_since_boot_ms':(s.identity.start_ticks*1000//s.ticks_per_second if s.identity is not None and s.ticks_per_second is not None else None),
            'rss_bytes':s.rss_bytes,'rss_mib':_mib(s.rss_bytes),'cpu_total_ms':(round(s.cpu_ticks*1000/s.ticks_per_second,3) if s.cpu_ticks is not None and s.ticks_per_second is not None else None),
            'cpu_percent_one_core':None if s.cpu_percent_one_core is None else round(s.cpu_percent_one_core,3),
            'cpu_interval_ms':None if s.cpu_interval_ns is None else _ms(s.cpu_interval_ns),
            'exit_code':s.exit_code,'observation_call_ms':_ms(s.observed_at_ns-s.sampled_from_ns)}


def run_fixture_monitor(*,budget_mib:int=DEFAULT_BUDGET_MIB)->dict:
    """Explicit bounded own-child smoke + separate offline reservation timeline."""
    if not _budget_valid(budget_mib):raise MonitorError('invalid_fixture_budget')
    began=time.monotonic_ns();rows=[];samples=[];fixture=None;reservation=None;settled=False;launched=False;exit_code=None
    with TemporaryDirectory(prefix='governor-owned-fixture-') as directory:
        with Governor.create(Path(directory)/'fixture.sqlite3') as g:
            host='owned-fixture-host';req='owned-fixture-request'
            g.register_host(Host(host,max(64,budget_mib),1,1))
            g.enqueue(Session(host,'fixture-repo','fixture-workspace','fixture-session','fixture',req,budget_mib))
            def row(phase,observation=None):
                account=g.snapshot();h=account['hosts'][0];session=account['sessions'][0];now=time.monotonic_ns()
                recommendation=None
                if observation is not None:
                    samples.append(observation);rec=recommend(observation,now,budget_mib)
                    recommendation={'status':rec.status,'reason':rec.reason,'observed_rss_bytes':rec.observed_rss_bytes,
                        'remaining_budget_bytes':rec.remaining_budget_bytes,'sample_age_ms':None if rec.sample_age_ms is None else round(rec.sample_age_ms,3),
                        'authorized':False,'action_performed':False}
                rows.append({'sequence':len(rows)+1,'elapsed_ms':_ms(now-began),'phase':phase,
                    'synthetic_accounting':{'state':session['state'],'reserved_mib':h['reserved_mib'],'reserved_slots':h['reserved_slots'],
                        'starting_slots':h['starting_slots']},
                    'observation':None if observation is None else _public_snapshot(observation),'recommendation':recommendation})
            reservation=g.admit(host,'owned-fixture-reserve')
            if reservation.decision!='reserved':raise MonitorError('fixture_reservation_unavailable')
            row('synthetic_reserved')
            try:fixture=_OwnedFixture();launched=True
            except (OSError,MonitorError):
                g.hold(req,reservation.reservation_id,'owned-fixture-launch-unknown');row('launch_unavailable_hold')
            if fixture is not None:
                # Explicit smoke opt-in launches one fixed child independently
                # of fixture admission; this acknowledgment is synthetic only.
                try:
                    g.start(req,reservation.reservation_id,'owned-fixture-start-accounting');row('owned_child_launched')
                    time.sleep(SAMPLE_INTERVAL_SEC)
                    for _ in range(MAX_SAMPLES):
                        snap=fixture.sample();row('owned_child_sample',snap)
                        if snap.status=='exited_observed':exit_code=snap.exit_code;break
                        time.sleep(SAMPLE_INTERVAL_SEC)
                    if exit_code is None:
                        snap=fixture.wait_for_exit();row('owned_child_wait',snap)
                        if snap.status=='exited_observed':exit_code=snap.exit_code
                    if exit_code is not None:
                        g.settle(req,reservation.reservation_id,'owned-fixture-settle-accounting',
                                 receipt='fixture_completed' if exit_code==0 else 'fixture_stopped')
                        settled=True;row('synthetic_settled_after_owned_exit')
                    else:
                        g.hold(req,reservation.reservation_id,'owned-fixture-exit-unknown');row('owned_exit_unknown_hold')
                except BaseException:
                    # Do not leave our tiny known child unreaped on an unrelated
                    # accounting/report failure; never signal or retry it.
                    try:fixture.child.wait(timeout=WAIT_TIMEOUT_SEC)
                    except (subprocess.TimeoutExpired,OSError):pass
                    raise
    running=[x for x in samples if x.status=='running_observed']
    rss=[x.rss_bytes for x in running if x.rss_bytes is not None]
    cpu=[x.cpu_percent_one_core for x in running if x.cpu_percent_one_core is not None]
    lat=[_ms(x.observed_at_ns-x.sampled_from_ns) for x in samples]
    return {'schema':SCHEMA,'profile':PROFILE,'mode':'owned_local_fixture_only','authorized':False,'live_ready':False,
        'actual_agent_processes_observed':False,'other_processes_accessed':False,'host_wide_resources':'unknown_not_measured','signals_sent':False,
        'fixture':{'alias':'fixture-'+secrets.token_hex(5),'workload':'fixed_2mib_allocation_and_360ms_sleep',
            'child_launched':launched,'budget_mib':budget_mib,'reservation_kind':'synthetic_accounting_only','sample_ttl_ms':SAMPLE_TTL_MS},
        'summary':{'status':('owned_resources_observed' if rss and exit_code is not None and all(x.status!='unknown' for x in samples) else 'partial_owned_fixture' if exit_code is not None else 'owned_fixture_unknown'),
            'observations':len(samples),'running_observations':len(running),'rss_measurements':len(rss),'cpu_interval_measurements':len(cpu),
            'unknown_observations':sum(x.status=='unknown' for x in samples),
            'over_budget_observations':sum(row['recommendation'] is not None and row['recommendation']['status']=='over_budget' for row in rows),
            'max_sampled_rss_mib':_mib(max(rss)) if rss else None,'median_observation_call_ms':round(statistics.median(lat),3) if lat else None,
            'elapsed_ms':_ms(time.monotonic_ns()-began),'exit_observed':exit_code is not None,'exit_code':exit_code,
            'synthetic_settled':settled,'final_synthetic_reserved_mib':rows[-1]['synthetic_accounting']['reserved_mib']},
        'timeline':rows}
