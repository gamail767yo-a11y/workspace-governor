"""Opt-in one-shot local command profiling. Neither a sandbox nor a supervisor.

The caller selects a trusted local executable and argv, not a PID, shell string,
agent session, report, or remote command. This is separate from the synthetic
admission ledger. The profiler never creates an authorization or sends a signal.
"""
from __future__ import annotations

from html import escape
import math
import os
import subprocess
import sys
import time

from .local_monitor import MonitorError, MIB, _OwnedProcessMonitor

SCHEMA = 'workspace-governor.job-profile.v1'
DEFAULT_INTERVAL_MS = 100
DEFAULT_SAMPLES = 300
MAX_SAMPLES = 2000
MAX_WINDOW_MS = 300_000
MAX_BUDGET_MIB = 1_048_576


def _integer(value, low, high):
    return type(value) is int and low <= value <= high


def _validate(argv, budget_mib, interval_ms, max_samples, trusted):
    if trusted is not True:
        raise MonitorError('explicit_trusted_local_job_required')
    if not sys.platform.startswith('linux'):
        raise MonitorError('job_profile_linux_only')
    if (type(argv) not in (tuple, list) or not 1 <= len(argv) <= 128
            or any(type(a) is not str or '\x00' in a or len(a) > 65536 for a in argv)
            or not os.path.isabs(argv[0]) or sum(len(a) for a in argv) > 262144):
        raise MonitorError('absolute_local_executable_and_bounded_argv_required')
    if not (_integer(budget_mib, 1, MAX_BUDGET_MIB) and _integer(interval_ms, 50, 200)
            and _integer(max_samples, 1, MAX_SAMPLES) and interval_ms * max_samples <= MAX_WINDOW_MS):
        raise MonitorError('invalid_profile_budget_or_sampling_window')


class _JobMonitor(_OwnedProcessMonitor):
    def __init__(self, argv, max_samples):
        self._init_tracking(max_samples)
        # Do not implicitly inherit tokens, user Python settings, or PATH.
        # The program itself is trusted by the CLI user and retains ordinary
        # OS permissions; minimal environment is not security isolation.
        self.child = subprocess.Popen(tuple(argv), shell=False, stdin=subprocess.DEVNULL,
                                      stdout=2, stderr=None, close_fds=True,
                                      env={'PATH': os.defpath, 'LANG': 'C'})


def _measurement(snap, started_ns, budget_mib):
    status = snap.status
    rss = snap.rss_bytes if status == 'running_observed' else None
    # A slow reading may span many ticks or a scheduling stall. No current
    # comparison is asserted for a measurement taking more than 250 ms.
    if snap.observed_at_ns - snap.sampled_from_ns > 250_000_000:
        status = 'unknown'; rss = None; reason = 'sample_too_slow'
    else:
        reason = snap.reason
    threshold = ('unknown' if rss is None else
                 'over' if rss > budget_mib * MIB else 'at_or_below')
    cpu = snap.cpu_percent_one_core if status == 'running_observed' else None
    return {'sequence': snap.sequence, 'elapsed_ms': round(max(0, snap.observed_at_ns - started_ns) / 1e6, 3),
            'status': status, 'reason': reason, 'rss_bytes': rss, 'threshold': threshold,
            'cpu_percent_one_core': round(cpu, 3) if cpu is not None else None}


def profile_job(argv, *, budget_mib=64, interval_ms=DEFAULT_INTERVAL_MS,
                max_samples=DEFAULT_SAMPLES, trusted_local_job=False):
    """Run exactly one caller-selected trusted job; wait for its natural exit.

    The sampling window is finite. If it expires, the profiler waits for the
    direct child without further measurements or automatic signals. A job that
    never exits makes this foreground command wait indefinitely. It is not a
    process-tree or sandbox mechanism. Stdio is not captured into the report.
    """
    _validate(argv, budget_mib, interval_ms, max_samples, trusted_local_job)
    started = time.monotonic_ns()
    try:
        monitor = _JobMonitor(argv, max_samples)
    except (OSError, ValueError):
        raise MonitorError('selected_job_launch_failed') from None
    readings = []
    exhausted = False
    try:
        for _ in range(max_samples):
            if monitor.child.poll() is not None:
                break
            elapsed = time.monotonic_ns() - started
            if elapsed >= interval_ms * max_samples * 1_000_000:
                exhausted = True
                break
            snap = monitor.sample()
            if snap.status == 'exited_observed':
                break
            readings.append(_measurement(snap, started, budget_mib))
            # Sleep only until the next sample or direct child exit; the wait
            # is non-signalling and avoids busy loops and delayed exit reports.
            try:
                monitor.child.wait(timeout=interval_ms / 1000)
            except subprocess.TimeoutExpired:
                continue
            break
        if monitor.child.poll() is None:
            exhausted = True
        exit_code = monitor.child.wait()
    except (OSError, KeyboardInterrupt):
        # Do not signal a selected program or claim that it stopped when the
        # observer is interrupted. The CLI reports that the status is unknown.
        raise MonitorError('job_observation_interrupted_exit_unknown') from None
    rss = [r['rss_bytes'] for r in readings if r['rss_bytes'] is not None]
    over = sum(r['threshold'] == 'over' for r in readings)
    unknown = sum(r['threshold'] == 'unknown' for r in readings)
    return {'schema': SCHEMA, 'mode': 'explicit_local_job_profile',
            'job_started': True, 'signals_sent_by_governor': False,
            'automatic_retries': False, 'arbitrary_pid_attach': False,
            'descendants_measured': False, 'live_ready': False,
            'authorization_granted': False, 'host_resources_measured': False,
            'command_recorded': False, 'child_output_captured': False,
            'sampling': {'threshold_mib': budget_mib, 'interval_ms': interval_ms,
                         'max_samples': max_samples},
            'summary': {'exit_observed': True, 'exit_code': exit_code,
                        'elapsed_ms': round((time.monotonic_ns() - started) / 1e6, 3),
                        'observations': len(readings), 'rss_measurements': len(rss),
                        'cpu_interval_measurements': sum(r['cpu_percent_one_core'] is not None for r in readings),
                        'unknown_observations': unknown, 'over_threshold_observations': over,
                        'largest_sampled_rss_bytes': max(rss, default=None),
                        'sampling_window_exhausted': exhausted,
                        'result': ('over_threshold_observed' if over else 'incomplete_observation' if exhausted or unknown or not rss else 'no_over_threshold_sample_observed')},
            'readings': readings}


def render_job_html(report):
    """Static, bounded, privacy-preserving report for exact local output."""
    required_false = ('signals_sent_by_governor', 'automatic_retries', 'arbitrary_pid_attach',
                      'descendants_measured', 'live_ready', 'authorization_granted',
                      'host_resources_measured', 'command_recorded', 'child_output_captured')
    if (type(report) is not dict or report.get('schema') != SCHEMA
            or report.get('mode') != 'explicit_local_job_profile' or report.get('job_started') is not True
            or any(report.get(k) is not False for k in required_false)):
        raise MonitorError('invalid_job_profile_report')
    s = report.get('summary'); sampling = report.get('sampling'); rows = report.get('readings')
    if type(s) is not dict or type(sampling) is not dict or type(rows) is not list or len(rows) > MAX_SAMPLES:
        raise MonitorError('invalid_job_profile_report')
    threshold = sampling.get('threshold_mib')
    if not _integer(threshold, 1, MAX_BUDGET_MIB):
        raise MonitorError('invalid_job_profile_report')
    def number(x, scale=1, unit=''):
        if type(x) not in (int,float) or not -1e18 <= x <= 1e18 or not math.isfinite(x): return 'Unknown'
        return f'{x/scale:,.2f}{unit}'
    results = {'over_threshold_observed': 'Above threshold observed', 'incomplete_observation': 'Incomplete observation',
               'no_over_threshold_sample_observed': 'No above-threshold sample observed'}
    result = results.get(s.get('result'), 'Unknown') if type(s.get('result')) is str else 'Unknown'
    cards = ''.join(f'<section><span>{escape(k)}</span><strong>{escape(v)}</strong></section>' for k,v in (
        ('Largest sampled RSS', number(s.get('largest_sampled_rss_bytes'), MIB, ' MiB')),
        ('Advisory threshold', f'{threshold:,} MiB'),
        ('Above threshold samples', number(s.get('over_threshold_observations'))),
        ('Direct child exit code', str(s['exit_code']) if type(s.get('exit_code')) is int and s.get('exit_observed') is True else 'Unknown')))
    body=[]
    for r in rows:
        if type(r) is not dict: raise MonitorError('invalid_job_profile_report')
        value = r.get('rss_bytes'); state = r.get('threshold')
        tag = {'over': 'Above threshold', 'at_or_below': 'At / below', 'unknown': 'Unknown'}.get(state, 'Unknown') if type(state) is str else 'Unknown'
        width = min(100, max(0, value / (threshold*MIB) * 100)) if _integer(value,0,1<<63) else 0
        bar = f'<div class="bar"><i style="width:{width:.1f}%"></i></div>' if _integer(value,0,1<<63) else ''
        cells = [('Elapsed',number(r.get('elapsed_ms'),unit=' ms')),('Sampled RSS',number(value,MIB,' MiB')),('CPU interval',number(r.get('cpu_percent_one_core'),unit='%')),('Comparison',tag)]
        body.append('<tr>'+''.join(f'<td data-label="{k}">{escape(v)}{bar if k=="Sampled RSS" else ""}</td>' for k,v in cells)+'</tr>')
    css = '''*{box-sizing:border-box}body{margin:0;background:#0b1220;color:#e5edf8;font:15px system-ui,sans-serif}main{max-width:1000px;padding:35px 20px;margin:auto}h1{font-size:clamp(28px,5vw,43px);letter-spacing:-.04em}p{color:#afc0d7;line-height:1.55}.eyebrow{letter-spacing:.13em;text-transform:uppercase;color:#7ce6ce;font-weight:700}.grid{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:10px;margin:24px 0}.grid section{border:1px solid #334760;background:#142236;padding:16px;border-radius:12px}.grid span{display:block;color:#aabed2;font-size:12px}.grid strong{display:block;font-size:22px;margin-top:8px;overflow-wrap:anywhere}.status{border:1px solid #3e6474;background:#142937;padding:18px;border-radius:12px}table{width:100%;border-collapse:collapse;table-layout:fixed;margin:24px 0}th,td{text-align:left;padding:11px 8px;border-bottom:1px solid #334760;overflow-wrap:anywhere}th{color:#afc0d7;font-weight:600}.bar{height:5px;border-radius:4px;background:#334760;margin-top:6px;max-width:100px}.bar i{display:block;background:#7ce6ce;height:5px;border-radius:4px}@media(max-width:600px){.grid{grid-template-columns:1fr 1fr}.grid strong{font-size:18px}table,tbody,tr,td{display:block}thead{position:absolute;width:1px;height:1px;overflow:hidden;clip:rect(0,0,0,0)}tr{display:grid;grid-template-columns:1fr 1fr;gap:8px;border-bottom:1px solid #334760}td{border:0}td:before{content:attr(data-label);display:block;font-size:11px;color:#afc0d7}}'''
    note = 'Sampling ended before the direct child exited; later activity was not measured.' if s.get('sampling_window_exhausted') is True else 'Samples are discrete observations, not an exact peak measurement.'
    return f'<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><meta http-equiv="Content-Security-Policy" content="default-src \'none\'; style-src \'unsafe-inline\'; base-uri \'none\'; form-action \'none\'"><title>Workspace Governor · Job profile</title><style>{css}</style></head><body><main><div class="eyebrow">Workspace Governor / v0.3 candidate</div><h1>One local job, measured.</h1><p>Direct PID lifetime and RSS/CPU observations. No command, arguments, or process identifiers captured in this report.</p><div class="status"><strong>{escape(result)}</strong><p>{escape(note)} The threshold is advisory; no authorization, sandbox, process-tree or host-capacity claim.</p></div><div class="grid">{cards}</div><h2>Observation timeline</h2><table><thead><tr><th>Elapsed</th><th>Sampled RSS</th><th>CPU interval (% of one core)</th><th>Comparison</th></tr></thead><tbody>{"".join(body)}</tbody></table><p>Unobserved data stays unknown. No signal or automatic retry was issued by the profiler.</p></main></body></html>'
