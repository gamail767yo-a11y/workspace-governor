"""One direct trusted local job; no attachment, authority, or external provider."""
import json
import os
import subprocess
import sys
import unittest
from unittest.mock import patch, Mock

from governor import job_profile as jp
from governor import local_monitor as lm


@unittest.skipUnless(sys.platform.startswith('linux'), 'Linux procfs profile')
class JobProfileTests(unittest.TestCase):
    def test_bad_arguments_dont_start(self):
        cases = [([], True, 64, 100, 4), (['relative'], True, 64, 100, 4),
                 ([sys.executable], False, 64, 100, 4), ([sys.executable], True, True, 100, 4),
                 ([sys.executable], True, 64, 0, 4), ([sys.executable], True, 64, 200, 2000),
                 ([sys.executable, '\x00'], True, 64, 100, 4)]
        with patch.object(jp.subprocess, 'Popen') as launch:
            for argv, trusted, budget, interval, samples in cases:
                with self.subTest(argv=argv, trusted=trusted, budget=budget, interval=interval, samples=samples), self.assertRaises(lm.MonitorError):
                    jp.profile_job(argv, trusted_local_job=trusted,budget_mib=budget,interval_ms=interval,max_samples=samples)
            launch.assert_not_called()

    def test_non_linux_refuses_before_launch(self):
        with patch.object(jp.sys,'platform','darwin'),patch.object(jp.subprocess,'Popen') as launch:
            with self.assertRaisesRegex(lm.MonitorError,'job_profile_linux_only'):
                jp.profile_job([sys.executable],trusted_local_job=True)
            launch.assert_not_called()

    def test_popen_explicit_argv_and_no_secret_environment(self):
        child = Mock()
        selected = [sys.executable, '-I', '-S', '-c', 'print("hello")']
        with patch.dict(os.environ, {'GOVERNOR_TEST_SECRET': 'fake-value'}),patch.object(jp.subprocess,'Popen',return_value=child) as launch:
            monitor=jp._JobMonitor(selected,4)
        self.assertIs(monitor.child,child)
        self.assertEqual(launch.call_args.args,(tuple(selected),))
        self.assertIs(launch.call_args.kwargs['shell'],False)
        self.assertEqual(launch.call_args.kwargs['stdin'],subprocess.DEVNULL)
        self.assertTrue(launch.call_args.kwargs['close_fds'])
        self.assertEqual(launch.call_args.kwargs['env'],{'PATH':os.defpath,'LANG':'C'})

    def test_real_owned_job_report_is_useful_and_redacted(self):
        result=jp.profile_job([sys.executable,'-I','-S','-c','import time; data=bytearray(4*1024*1024); time.sleep(.42)'],
                              budget_mib=1,interval_ms=80,max_samples=20,trusted_local_job=True)
        s=result['summary'];self.assertTrue(s['exit_observed']);self.assertEqual(s['exit_code'],0)
        self.assertGreater(s['rss_measurements'],0);self.assertGreater(s['over_threshold_observations'],0)
        self.assertEqual(s['result'],'over_threshold_observed')
        self.assertFalse(s['sampling_window_exhausted']);self.assertFalse(result['authorization_granted'])
        self.assertFalse(result['signals_sent_by_governor']);self.assertFalse(result['descendants_measured'])
        self.assertFalse(result['host_resources_measured']);self.assertFalse(result['arbitrary_pid_attach'])
        self.assertFalse(result['command_recorded']);self.assertFalse(result['child_output_captured'])
        self.assertNotIn(sys.executable,json.dumps(result));self.assertNotIn('"pid"',json.dumps(result))
        self.assertNotIn('bytearray',json.dumps(result))
        html=jp.render_job_html(result);self.assertIn('Above threshold observed',html)
        self.assertIn('No signal or automatic retry',html);self.assertNotIn('<script',html.lower());self.assertNotIn('https://',html)
        with self.assertRaises(lm.MonitorError):jp.render_job_html({**result,'authorization_granted':True})

    def test_sampling_limit_waits_for_natural_exit(self):
        start=jp.time.monotonic_ns()
        r=jp.profile_job([sys.executable,'-I','-S','-c','import time; time.sleep(.3)'],
                         budget_mib=1024,interval_ms=50,max_samples=1,trusted_local_job=True)
        self.assertGreaterEqual((jp.time.monotonic_ns()-start)/1e9,.25)
        self.assertTrue(r['summary']['sampling_window_exhausted']);self.assertEqual(r['summary']['exit_code'],0)
        self.assertEqual(r['summary']['result'],'incomplete_observation');self.assertLessEqual(len(r['readings']),1)

    def test_unknown_when_resource_unavailable(self):
        with patch.object(lm,'_read_owned_stat',side_effect=lm.MonitorError('owned_proc_stat_unavailable')):
            r=jp.profile_job([sys.executable,'-I','-S','-c','import time; time.sleep(.15)'],
                             budget_mib=64,interval_ms=50,max_samples=10,trusted_local_job=True)
        self.assertIsNone(r['summary']['largest_sampled_rss_bytes']);self.assertEqual(r['summary']['result'],'incomplete_observation')
        self.assertTrue(all(x['threshold']=='unknown' for x in r['readings']))

    def test_exit_discards_raced_resource_read(self):
        monitor=object.__new__(jp._JobMonitor);monitor._init_tracking(4);monitor.parent=12
        child=Mock();child.pid=24;child.poll.side_effect=[None,0];monitor.child=child
        from test_local_monitor import proc
        with patch.object(lm,'_read_owned_stat',return_value=proc()):
            snapshot=monitor.sample()
        self.assertEqual(snapshot.status,'exited_observed');self.assertIsNone(snapshot.rss_bytes)
        child.send_signal.assert_not_called();child.kill.assert_not_called();child.terminate.assert_not_called()

    def test_cli_separates_stdout_and_preserves_exit_code(self):
        args=[sys.executable,'-m','governor','profile-job','--trusted-local-job','--budget-mib','64','--max-samples','8','--',sys.executable,'-I','-S','-c','import sys; print("fixture-output"); sys.exit(7)']
        result=subprocess.run(args,capture_output=True,text=True,timeout=10)
        self.assertEqual(result.returncode,7);self.assertEqual(json.loads(result.stdout)['summary']['exit_code'],7)
        self.assertIn('fixture-output',result.stderr);self.assertNotIn('fixture-output',result.stdout)
        no_separator=subprocess.run([sys.executable,'-m','governor','profile-job','--trusted-local-job',sys.executable],capture_output=True,text=True,timeout=10)
        self.assertEqual(no_separator.returncode,2);self.assertIn('explicit_command_separator_required',no_separator.stderr)

    def test_failed_launch_does_not_disclose_path(self):
        with self.assertRaisesRegex(lm.MonitorError,'selected_job_launch_failed') as result:
            jp.profile_job(['/does-not-exist/governor-disposable'],trusted_local_job=True)
        self.assertNotIn('governor-disposable',str(result.exception))
