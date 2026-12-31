"""Offline, no-script rendering of a bounded owned-fixture snapshot report."""
from html import escape
import math
from .local_monitor import SCHEMA, MonitorError

_PHASE={'synthetic_reserved':'Reservation created','owned_child_launched':'Owned fixture started','owned_child_sample':'Resource reading',
        'owned_child_wait':'Direct-child exit check','synthetic_settled_after_owned_exit':'Reservation settled','launch_unavailable_hold':'Launch uncertain · held',
        'owned_exit_unknown_hold':'Exit uncertain · held'}
_DECISION={'within_budget':('Within reservation','good'),'over_budget':('Over reservation','caution'),
           'exited':('Owned exit observed','good'),'unknown':('Unknown · hold','unknown')}
_STATUS={'owned_resources_observed':'Actual owned-fixture observations','partial_owned_fixture':'Partial fixture observations','owned_fixture_unknown':'Fixture outcome unknown'}
_ACCOUNT={'reserved':'Reserved','running':'Held during fixture','completed':'Completed','released':'Released','blocked':'Held · uncertain','pending':'Pending'}
_CSS='''
:root{color-scheme:dark;--bg:#0b111a;--panel:#101c2b;--line:#253448;--text:#eaf1fb;--muted:#a3b3c8;--accent:#56d6c5;--warn:#f6be72;--gray:#b5c1d1}
*{box-sizing:border-box}body{margin:0;background:radial-gradient(ellipse at top right,#192c40 0%,var(--bg) 55%);font-family:system-ui,-apple-system,"Segoe UI",sans-serif;color:var(--text);font-size:15px}
main{max-width:1180px;margin:auto;padding:40px 32px 64px}.eyebrow{font-size:12px;letter-spacing:.16em;text-transform:uppercase;color:var(--accent);font-weight:700}h1{font-size:clamp(28px,4vw,46px);letter-spacing:-.04em;margin:12px 0 10px;line-height:1.12}p{line-height:1.55;color:var(--muted);max-width:80ch}h2{margin:31px 0 14px;font-size:21px;letter-spacing:-.015em}.badges{display:flex;gap:8px;flex-wrap:wrap;margin:21px 0 26px}.badge,.pill{display:inline-flex;align-items:center;border-radius:100px;border:1px solid var(--line);padding:6px 11px;font-size:12px;font-weight:650;line-height:1.25}.badge.actual{border-color:#286861;background:#112c2c;color:var(--accent)}.badge.synthetic{border-color:#36516e;color:#bbd5ff}.badge.safe{color:var(--gray)}.cards{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:12px}.card{background:linear-gradient(145deg,#152438,var(--panel));border:1px solid var(--line);padding:20px;border-radius:14px;min-width:0}.card .name{color:var(--muted);font-size:13px;margin-bottom:9px}.card strong{display:block;font-size:27px;letter-spacing:-.03em;overflow-wrap:anywhere}.card small{display:block;color:var(--muted);line-height:1.4;font-size:12px;margin-top:8px}.banner{background:#142737;border:1px solid #315267;border-radius:13px;padding:16px 19px;margin:22px 0;display:flex;gap:14px;align-items:flex-start}.banner strong{color:#dcecf9}.banner p{margin:3px 0 0;font-size:13px}.circle{width:27px;height:27px;border:1px solid #4e7784;border-radius:50%;display:flex;align-items:center;justify-content:center;color:var(--accent);flex:none;font-weight:750}.table-wrap{border:1px solid var(--line);border-radius:14px;background:var(--panel);overflow:hidden}.timeline{width:100%;border-collapse:collapse;text-align:left;table-layout:fixed}.timeline th{font-size:11px;color:var(--muted);text-transform:uppercase;letter-spacing:.075em;padding:13px 12px;background:#18263a;white-space:normal}.timeline td{border-top:1px solid var(--line);padding:15px 12px;vertical-align:middle;font-size:13px;overflow-wrap:break-word}.timeline td:first-child,.number{font-variant-numeric:tabular-nums}.timeline th:nth-child(1){width:9%}.timeline th:nth-child(2){width:22%}.timeline th:nth-child(3),.timeline th:nth-child(4){width:12%}.timeline th:nth-child(5){width:20%}.timeline th:nth-child(6){width:25%}.muted{color:var(--muted)}.pill{font-size:11px;max-width:100%;white-space:normal}.pill.good{background:#11332e;border-color:#236b5e;color:#72e1c7}.pill.caution{background:#382819;border-color:#896136;color:#ffd095}.pill.unknown{background:#263040;color:#d3dfeb}.bar{height:4px;width:100%;max-width:92px;background:#293c50;border-radius:5px;margin-top:7px;overflow:hidden}.bar>span{display:block;height:100%;background:var(--accent);border-radius:5px}.bar.over>span{background:var(--warn)}.foot{font-size:12px;color:var(--muted);margin-top:19px}.legend{display:flex;gap:12px;flex-wrap:wrap;font-size:12px;color:var(--muted);margin:9px 0 14px}.dot{color:var(--accent)}.note{border-top:1px solid var(--line);padding-top:17px;margin-top:30px;font-size:13px}
@media(max-width:850px){.cards{grid-template-columns:repeat(2,minmax(0,1fr))}main{padding:30px 20px 50px}.timeline td{padding:12px 9px}.timeline th{padding:11px 9px}}
@media(max-width:600px){main{padding:22px 15px 45px}.cards{gap:9px}.card{padding:14px}.card strong{font-size:22px}.timeline,.timeline tbody,.timeline tr,.timeline td{display:block;width:100%}.timeline thead{position:absolute;width:1px;height:1px;overflow:hidden;clip:rect(0,0,0,0)}.timeline tr{padding:13px 12px;border-top:1px solid var(--line);display:grid;grid-template-columns:1fr 1fr;gap:10px}.timeline tr:first-child{border-top:0}.timeline td{padding:0;border:0;font-size:13px;min-width:0}.timeline td::before{content:attr(data-label);display:block;font-size:10px;letter-spacing:.05em;text-transform:uppercase;color:var(--muted);margin-bottom:4px}.timeline td:nth-child(2){font-weight:660}.timeline td:nth-child(6){grid-column:span 2}.banner{padding:13px}.badges{gap:5px}.badge{font-size:11px}.pill{font-size:11px}h2{font-size:19px}}
'''

def _num(v):return type(v) in (int,float) and abs(v)<=1e18 and math.isfinite(v)
def _fmt(v,unit='',decimals=2):
    return f'{v:,.{decimals}f}{unit}' if _num(v) else 'Unknown'
def _intfmt(v,unit=''):
    return f'{v:,}{unit}' if type(v) is int and v>=0 else 'Unknown'
def _label(mapping,value,default='Unknown'):
    return mapping.get(value,default) if type(value) is str else default

def _card(name,value,note):
    return f'<section class="card"><div class="name">{escape(name)}</div><strong>{escape(value)}</strong><small>{escape(note)}</small></section>'


def render_monitor_html(report:dict)->str:
    """Historical presentation, not a current telemetry or authority assertion."""
    if (type(report) is not dict or report.get('schema')!=SCHEMA or report.get('mode')!='owned_local_fixture_only'
            or report.get('authorized') is not False or report.get('live_ready') is not False or report.get('signals_sent') is not False
            or report.get('actual_agent_processes_observed') is not False or report.get('other_processes_accessed') is not False
            or report.get('host_wide_resources')!='unknown_not_measured'
            or type(report.get('fixture')) is not dict or type(report.get('summary')) is not dict
            or type(report.get('timeline')) is not list or len(report['timeline'])>14):
        raise MonitorError('invalid_monitor_report')
    f,s=report['fixture'],report['summary'];budget=f.get('budget_mib');rows=[]
    for row in report['timeline']:
        if type(row) is not dict:raise MonitorError('invalid_monitor_report')
        acc=row.get('synthetic_accounting');obs=row.get('observation');rec=row.get('recommendation')
        if type(acc) is not dict or (obs is not None and type(obs) is not dict) or (rec is not None and type(rec) is not dict):raise MonitorError('invalid_monitor_report')
        elapsed=_fmt(row.get('elapsed_ms'),' ms',1);phase=_label(_PHASE,row.get('phase'))
        rss=obs.get('rss_mib') if obs else None;cpu=obs.get('cpu_percent_one_core') if obs else None
        saved=_intfmt(acc.get('reserved_mib'),' MiB');state=_label(_ACCOUNT,acc.get('state'))
        rstatus=rec.get('status') if rec else None;label,color=_DECISION.get(rstatus,('—','unknown')) if type(rstatus) is str else ('—','unknown')
        bar=''
        if _num(rss) and _num(budget) and budget>0 and rss>=0:
            width=max(0.,min(100.,rss/budget*100));bar=f'<div class="bar{" over" if rss>budget else ""}" aria-hidden="true"><span style="width:{width:.2f}%"></span></div>'
        measured_rss=_fmt(rss,' MiB',2) if obs else '—';measured_cpu=_fmt(cpu,'%',2) if obs else '—'
        cpu_detail=''
        if obs is not None and _num(obs.get('cpu_total_ms')):cpu_detail=f'<br><span class="muted">Total {escape(_fmt(obs["cpu_total_ms"]," ms",2))}</span>'
        hint=''
        if rec is not None:
            age=rec.get('sample_age_ms');hint=f'<br><span class="muted">Age: {escape(_fmt(age," ms",2))}</span>'
            left=rec.get('remaining_budget_bytes')
            if type(left) is int:
                headroom=('Reservation remaining' if left>=0 else 'Reservation exceeded by')+': '+_fmt(abs(left)/(1024*1024),' MiB',2)
                hint+=f'<br><span class="muted">{escape(headroom)}</span>'
        scalabel=f'<span class="pill {color}">{escape(label)}</span>{hint}' if rec else '<span class="muted">Accounting step only</span>'
        rows.append(f'<tr><td data-label="Elapsed" class="number">{escape(elapsed)}</td><td data-label="Checkpoint">{escape(phase)}</td><td data-label="Actual RSS" class="number">{escape(measured_rss)}{bar}</td><td data-label="Actual CPU" class="number">{escape(measured_cpu)}{cpu_detail}</td><td data-label="Synthetic reservation">{escape(saved)}<br><span class="muted">{escape(state)}</span></td><td data-label="Recommendation">{scalabel}</td></tr>')
    exitlabel='Exit observed' if s.get('exit_observed') is True else 'Exit unknown'
    settlement='Settled in synthetic ledger' if s.get('synthetic_settled') is True else 'Synthetic reservation held'
    cards=''.join((_card('Largest sampled RSS',_fmt(s.get('max_sampled_rss_mib'),' MiB',2),'Observed child only, not process peak'),
                    _card('Predeclared reservation',_intfmt(budget,' MiB'),'Synthetic capacity, not physical RAM'),
                    _card('CPU interval readings',_intfmt(s.get('cpu_interval_measurements')),'One-core utilization, sleeping fixture'),
                    _card('Median observation call',_fmt(s.get('median_observation_call_ms'),' ms',3),'Measured locally, not startup speedup')))
    identity_samples=[r.get('observation') for r in report['timeline'] if type(r) is dict and type(r.get('observation')) is dict and r['observation'].get('identity_verified') is True]
    start=identity_samples[0].get('start_since_boot_ms') if identity_samples else None
    identity_text='PID + parent + start ticks matched for captured readings.' if identity_samples else 'Resource identity unavailable; no process data inferred.'
    return f'''<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'"><title>Workspace Governor · Owned fixture monitor</title><style>{_CSS}</style></head><body><main><div class="eyebrow">Workspace Governor / 0.2 local fixture</div><h1>Resource observation timeline</h1><p>Actual, read-only measurements for one explicitly owned, fixed sleeping child, compared with a separate synthetic reservation. This is a historical capture, never a live host or agent dashboard.</p><div class="badges"><span class="badge actual">{escape(_label(_STATUS,s.get('status')))}</span><span class="badge synthetic">Synthetic accounting</span><span class="badge safe">No action authority</span></div><div class="cards">{cards}</div><div class="banner"><span class="circle">i</span><div><strong>{escape(exitlabel)} · {escape(settlement)}</strong><p>{escape(identity_text)} Boot-relative start: {escape(_intfmt(start,' ms'))}. Exit code: {escape(str(s.get('exit_code')) if type(s.get('exit_code')) is int else 'Unknown')}. No external processes inspected, no signals sent, no host-wide memory or physical capacity claim.</p></div></div><h2>Observed vs reserved</h2><div class="legend"><span><span class="dot">●</span> Measured process data</span><span>◌ Synthetic ledger states</span><span>CPU: interval % of one CPU</span></div><div class="table-wrap"><table class="timeline"><thead><tr><th>Elapsed</th><th>Checkpoint</th><th>Actual RSS</th><th>Actual CPU</th><th>Synthetic reservation</th><th>Recommendation</th></tr></thead><tbody>{''.join(rows)}</tbody></table></div><p class="foot">Run took {escape(_fmt(s.get('elapsed_ms'),' ms',1))}; readings: {escape(_intfmt(s.get('observations')))}. A missing or stale observation stays unknown. A recommendation does not start, stop or grant anything.</p><p class="note">Scope: fixed local fixture only. Linux /proc data where available, direct child exit elsewhere. The base v0.1 78-resume stress scenario remains synthetic. No production readiness, global CPU/RAM inference, physical savings or provider performance claims.</p></main></body></html>'''
