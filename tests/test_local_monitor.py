"""Only original synthetic proc-stat records and one own fixed benign child."""
from dataclasses import replace
import json,math,sys,unittest
from unittest.mock import Mock,patch
from governor import local_monitor as lm
from governor.monitor_html import render_monitor_html


def proc(pid=24,ppid=12,start=1000,utime=4,stime=6,rss=64,state=b'S',comm=b'fixture ((child) name'):
    fields=[b'0']*50;fields[0]=state;fields[1]=str(ppid).encode();fields[11]=str(utime).encode();fields[12]=str(stime).encode();fields[19]=str(start).encode();fields[21]=str(rss).encode()
    return str(pid).encode()+b' ('+comm+b') '+b' '.join(fields)+b'\n'


def snap(**kw):
    data=dict(sequence=1,sampled_from_ns=1_000_000_000,observed_at_ns=1_010_000_000,status='running_observed',
              reason='owned_proc_stat_observed',source='owned_linux_proc_stat',identity=lm.Identity(24,12,1000),
              rss_bytes=8*lm.MIB,cpu_ticks=10,ticks_per_second=100)
    data.update(kw);return lm.Snapshot(**data)


class MonitorTests(unittest.TestCase):
    def fake(self,*,poll=None):
        child=Mock();child.pid=24;child.poll.side_effect=poll if poll is not None else [None]*20
        with patch.object(lm.subprocess,'Popen',return_value=child) as create,patch.object(lm.os,'getpid',return_value=12),patch.object(lm,'_proc_config',return_value=(4096,100)):
            monitor=lm._OwnedFixture()
        args,=create.call_args.args
        self.assertEqual(args,(sys.executable,'-I','-S','-c',lm._FIXTURE_CODE))
        self.assertEqual(create.call_args.kwargs['stdin'],lm.subprocess.DEVNULL)
        self.assertEqual(create.call_args.kwargs['stdout'],lm.subprocess.DEVNULL)
        self.assertEqual(create.call_args.kwargs['stderr'],lm.subprocess.DEVNULL)
        self.assertTrue(create.call_args.kwargs['close_fds'])
        return monitor,child

    def test_linux_stat_parse_identity_start_rss_cpu_no_comm(self):
        r=lm.parse_proc_stat(proc(),expected_pid=24,expected_parent_pid=12)
        self.assertEqual(r.identity,lm.Identity(24,12,1000));self.assertEqual((r.state,r.rss_pages,r.cpu_ticks),('S',64,10))
        self.assertNotIn('fixture',repr(r))
        for raw in (b'',b'x'*4097,proc(rss=-1),proc(start=0),proc(pid=99),proc(ppid=99),proc(state=b'?'),proc(utime=1<<70),b'24 (x) S 12'):
            with self.assertRaises(lm.MonitorError):lm.parse_proc_stat(raw,expected_pid=24,expected_parent_pid=12)

    def test_partial_stat_record_or_truncated_rss_never_measured(self):
        raw=proc(rss=987654);end=raw.rfind(b')');fields=raw[end+1:].split()
        partial=raw[:end+1]+b' '+b' '.join(fields[:21]+[fields[21][:1]])
        for bad in (partial,partial+b'\n',raw.rstrip(b'\n'),raw+b'0\n'):
            with self.assertRaisesRegex(lm.MonitorError,'proc_stat_incomplete'):
                lm.parse_proc_stat(bad,expected_pid=24,expected_parent_pid=12)
        # Exact read loops through EOF, even if a procfs read is split.
        with patch.object(lm.sys,'platform','linux'),patch.object(lm.os,'open',return_value=7) as op,patch.object(lm.os,'read',side_effect=[raw[:18],raw[18:],b'']) as rd,patch.object(lm.os,'close') as close:
            self.assertEqual(lm._read_owned_stat(24),raw);self.assertEqual(rd.call_count,3)
            self.assertEqual(op.call_args.args[0],'/proc/24/stat');close.assert_called_once_with(7)
        with patch.object(lm.sys,'platform','linux'),patch.object(lm.os,'open',return_value=7),patch.object(lm.os,'read',side_effect=lambda fd,n:b'x'*n),patch.object(lm.os,'close') as close:
            with self.assertRaisesRegex(lm.MonitorError,'proc_stat_malformed'):lm._read_owned_stat(24)
            close.assert_called_once_with(7)

    def test_exact_freshness_and_budget_comparison(self):
        s=snap();now=1_020_000_000
        fit=lm.recommend(s,now,16);over=lm.recommend(s,now,4)
        self.assertEqual((fit.status,fit.remaining_budget_bytes,fit.sample_age_ms),('within_budget',8*lm.MIB,20.))
        self.assertEqual((over.status,over.remaining_budget_bytes),('over_budget',-4*lm.MIB))
        self.assertFalse(fit.authorized or fit.action_performed or over.authorized)
        self.assertEqual(lm.recommend(s,1_250_000_000,16).status,'within_budget')
        self.assertEqual(lm.recommend(s,1_250_000_001,16).reason,'snapshot_stale')
        self.assertEqual(lm.recommend(s,1_005_000_000,16).reason,'clock_rollback')
        self.assertEqual(lm.recommend(replace(s,rss_bytes=None),now,16).status,'unknown')
        for z in (replace(s,rss_bytes=True),replace(s,identity=lm.Identity(True,12,1000)),replace(s,sequence=True),replace(s,cpu_percent_one_core=math.nan)):
            self.assertEqual(lm.recommend(z,now,16).reason,'snapshot_invalid')
        for b in (0,513,True,1.0):
            with self.assertRaises(lm.MonitorError):lm.recommend(s,now,b)
        with self.assertRaises(lm.MonitorError):lm.recommend(s,now,16,ttl_ms=251)

    def test_no_read_after_owned_child_exit_and_race_discard(self):
        m,ch=self.fake(poll=[0])
        with patch.object(lm,'_read_owned_stat') as read:
            s=m.sample();self.assertEqual(s.status,'exited_observed');read.assert_not_called()
        m,ch=self.fake(poll=[None,0])
        with patch.object(lm.sys,'platform','linux'),patch.object(lm,'_read_owned_stat',return_value=proc()) as read:
            s=m.sample();self.assertEqual(s.status,'exited_observed');self.assertIsNone(s.rss_bytes);read.assert_called_once_with(24)
        ch.kill.assert_not_called();ch.terminate.assert_not_called();ch.send_signal.assert_not_called()

    def test_start_identity_change_latches_and_no_further_reads(self):
        m,ch=self.fake()
        with patch.object(lm.sys,'platform','linux'),patch.object(lm,'_read_owned_stat',side_effect=[proc(),proc(start=1001)]) as read:
            a=m.sample();b=m.sample();c=m.sample()
            self.assertTrue(a.identity==lm.Identity(24,12,1000));self.assertEqual((b.status,b.reason),('unknown','owned_identity_mismatch'))
            self.assertEqual((c.status,c.reason),('unknown','owned_identity_held'));self.assertEqual(read.call_count,2)
            self.assertTrue(all(call.args==(24,) for call in read.call_args_list))
        ch.kill.assert_not_called();ch.terminate.assert_not_called()

    def test_cpu_delta_and_missing_resource_units(self):
        m,ch=self.fake();m.clock_floor_ns=1_000_000_000
        with patch.object(lm.sys,'platform','linux'),patch.object(lm,'_read_owned_stat',side_effect=[proc(),proc(utime=5,stime=7)]),patch.object(lm.time,'monotonic_ns',side_effect=[1_000_000_000,1_010_000_000,1_100_000_000,1_110_000_000]):
            a=m.sample();b=m.sample()
        self.assertIsNone(a.cpu_percent_one_core);self.assertEqual(b.cpu_percent_one_core,20.);self.assertEqual(b.cpu_interval_ns,100_000_000)
        self.assertEqual(a.rss_bytes,64*4096)
        m,ch=self.fake();m.page_size=None;m.hz=None
        with patch.object(lm.sys,'platform','linux'),patch.object(lm,'_read_owned_stat',return_value=proc()):
            a=m.sample()
        self.assertEqual(a.status,'running_observed');self.assertIsNone(a.rss_bytes);self.assertIsNone(lm._public_snapshot(a)['cpu_total_ms'])
        self.assertEqual(lm.recommend(a,a.observed_at_ns,16).status,'unknown')

    def test_cpu_counter_rollback_and_clock_rollback_hold(self):
        m,ch=self.fake()
        with patch.object(lm.sys,'platform','linux'),patch.object(lm,'_read_owned_stat',side_effect=[proc(),proc(utime=1,stime=1)]) as read:
            m.sample();a=m.sample();b=m.sample()
        self.assertEqual(a.reason,'owned_counter_regression');self.assertEqual(b.reason,'owned_identity_held');self.assertEqual(read.call_count,2)
        m,ch=self.fake();m.clock_floor_ns=20
        with patch.object(lm.time,'monotonic_ns',side_effect=[19,20]),patch.object(lm,'_read_owned_stat') as read:
            a=m.sample();self.assertEqual(a.reason,'owned_clock_regression');read.assert_not_called()

    def test_cpu_high_water_survives_unavailable_gap(self):
        m,ch=self.fake()
        with patch.object(lm.sys,'platform','linux'),patch.object(lm,'_read_owned_stat',side_effect=[proc(utime=7,stime=3),lm.MonitorError('owned_proc_stat_unavailable'),proc(utime=1,stime=1)]) as read:
            a=m.sample();b=m.sample();c=m.sample();d=m.sample()
        self.assertEqual(a.cpu_ticks,10);self.assertEqual(b.status,'unknown')
        self.assertEqual((c.status,c.reason),('unknown','owned_counter_regression'));self.assertEqual(d.reason,'owned_identity_held')
        self.assertEqual(read.call_count,3);self.assertEqual(lm.recommend(c,c.observed_at_ns,16).status,'unknown')
        m,ch=self.fake()
        with patch.object(lm.sys,'platform','linux'),patch.object(lm,'_read_owned_stat',side_effect=[proc(),lm.MonitorError('owned_proc_stat_unavailable'),proc(utime=8,stime=6)]):
            m.sample();m.sample();a=m.sample()
        self.assertEqual((a.status,a.cpu_ticks,a.cpu_percent_one_core),('running_observed',14,None))

    def test_unavailable_proc_and_unsupported_no_host_fallback(self):
        m,ch=self.fake()
        with patch.object(lm.sys,'platform','darwin'),patch.object(lm,'_read_owned_stat') as read:
            a=m.sample();self.assertEqual(a.reason,'procfs_unsupported');read.assert_not_called()
        m,ch=self.fake()
        with patch.object(lm.sys,'platform','linux'),patch.object(lm,'_read_owned_stat',side_effect=lm.MonitorError('owned_proc_stat_unavailable')) as read:
            a=m.sample();self.assertEqual(a.reason,'owned_proc_stat_unavailable');read.assert_called_once_with(24)
        self.assertEqual(lm.recommend(a,a.observed_at_ns,16).status,'unknown')

    def test_wait_timeout_no_signals_sent(self):
        m,ch=self.fake();ch.wait.side_effect=lm.subprocess.TimeoutExpired('fixture',2)
        a=m.wait_for_exit();self.assertEqual((a.status,a.reason),('unknown','owned_wait_timeout'))
        ch.wait.assert_called_once_with(timeout=2.0);ch.kill.assert_not_called();ch.terminate.assert_not_called();ch.send_signal.assert_not_called()

    def test_no_user_pid_or_command_api(self):
        for kw in ({'pid':1},{'command':'arbitrary'},{'budget_mib':True}):
            with self.assertRaises((TypeError,lm.MonitorError)):lm.run_fixture_monitor(**kw)

    def test_actual_own_benign_child_smoke_and_synthetic_settlement(self):
        # Only this fixed short owned fixture; no system-wide metrics.
        r=lm.run_fixture_monitor(budget_mib=16);s=r['summary'];self.assertEqual(r['mode'],'owned_local_fixture_only')
        self.assertFalse(r['authorized'] or r['live_ready'] or r['signals_sent'] or r['actual_agent_processes_observed'] or r['other_processes_accessed'])
        self.assertEqual(r['host_wide_resources'],'unknown_not_measured');self.assertTrue(r['fixture']['child_launched'])
        self.assertTrue(s['exit_observed']);self.assertEqual(s['exit_code'],0);self.assertTrue(s['synthetic_settled']);self.assertEqual(s['final_synthetic_reserved_mib'],0)
        self.assertEqual(r['timeline'][0]['phase'],'synthetic_reserved');self.assertEqual(r['timeline'][0]['synthetic_accounting']['reserved_mib'],16)
        self.assertEqual(r['timeline'][-1]['phase'],'synthetic_settled_after_owned_exit')
        observed=[x for x in r['timeline'] if x['observation'] is not None];self.assertLessEqual(len(observed),lm.MAX_SAMPLES+1)
        earlier=[x for x in observed if x['observation']['status']=='running_observed']
        if earlier:
            self.assertTrue(all(x['observation']['identity_verified'] for x in earlier))
            starts={x['observation']['start_since_boot_ms'] for x in earlier};self.assertEqual(len(starts),1)
        self.assertTrue(any(x['observation']['status']=='exited_observed' for x in observed))
        serial=json.dumps(r);self.assertNotIn('"pid"',serial);self.assertNotIn('parent_pid',serial);self.assertNotIn('/proc/',serial)
        html=render_monitor_html(r);self.assertIn('Resource observation timeline',html);self.assertIn('Synthetic accounting',html);self.assertIn('No action authority',html)
        self.assertNotIn('<script',html.lower());self.assertNotIn('https://',html);self.assertNotIn('http://',html)
        for flag in ('authorized','actual_agent_processes_observed','other_processes_accessed'):
            with self.assertRaises(lm.MonitorError):render_monitor_html({**r,flag:True})

if __name__=='__main__':unittest.main()
