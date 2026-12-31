import base64
import copy
import hashlib
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

from governor.dashboard import demo_snapshot,normalize,render_dashboard,STATIC,SCHEMA


def model(html):
    return json.loads(html.split('<script id="governor-model" type="application/json">',1)[1].split("</script>",1)[0])


KEY=bytes(range(32))


class Dashboard(unittest.TestCase):
    def test_counts_and_advisory_facts(self):
        m=normalize(demo_snapshot())
        self.assertEqual(m["schema"],SCHEMA)
        self.assertEqual(m["freshness"],"unknown")
        self.assertIsNone(m["actual_processes"])
        self.assertIsNone(m["actual_ram_mib"])
        self.assertEqual(len(m["sessions"]),85)
        self.assertEqual(sum(t["state"]=="pending" for t in m["sessions"]),79)
        self.assertEqual(sum(h["reserved_slots"] for h in m["hosts"]),5)
        self.assertEqual(sum(h["pending_interactive"] for h in m["hosts"]),1)
        # Same workspace on a second host is independent identity.
        a,b=m["sessions"][0],m["sessions"][4]
        self.assertNotEqual(a["workspace_id"],b["workspace_id"])
        self.assertNotEqual(a["session_id"],b["session_id"])
        self.assertNotEqual(a["host_id"],b["host_id"])

    def test_only_offline_and_no_injection_in_unknown_fields(self):
        for change in ({"mode":"live"},{"live_ready":True},{"authorized":True},{"schema":"unknown"},{"authorized":None}):
            s=demo_snapshot();s.update(change)
            with self.assertRaises(ValueError): normalize(s)
        s=demo_snapshot()
        s["api_key"]="Bearer-secret-avoid"
        s["sessions"][0]["logs"]="Private trace"
        s["sessions"][0]["reason"]="</script><script>alert(1)</script>"
        html=render_dashboard(s)
        self.assertNotIn("Bearer-secret-avoid",html)
        self.assertNotIn("Private trace",html)
        self.assertNotIn("alert(1)",html)
        self.assertEqual(model(html)["sessions"][0]["reason"],"unknown")

    def test_identity_alias_privacy_and_stability(self):
        s=demo_snapshot()
        # Canonical ID syntax can resemble credentials; these are deliberately
        # synthetic values. Nothing raw must reach browser data or HTML.
        replacements={
            "studio-01":"123456:fixtureHostSecret_42",
            "landing-kit":"123456:fixtureRepoSecret_43",
            "web-a":"123456:fixtureWorkspaceSecret_44",
            "codex-a":"123456:fixtureSessionSecret_45",
            "request-001":"123456:fixtureRequestSecret_46",
            "reservation-001":"123456:fixtureReservationSecret_47",
        }
        unknown_provider="123456:fixtureProviderSecret_48"
        for host in s["hosts"]:
            host["host_id"]=replacements.get(host["host_id"],host["host_id"])
        for row in s["sessions"]:
            for field in ("host_id","repo_id","workspace_id","session_id","request_id","reservation_id"):
                row[field]=replacements.get(row[field],row[field])
        s["sessions"][0]["provider"]=unknown_provider
        # Historical record of same exact scope retains same alias. Second
        # host with same path-like IDs receives distinct scoped aliases.
        previous=copy.deepcopy(s["sessions"][0])
        previous.update(request_id="new-history-49",reservation_id="res-history-50",
                        enqueue_seq=86,state="completed",reason="fixture_completed")
        s["sessions"].append(previous)
        page=render_dashboard(s,alias_key=KEY)
        public=model(page)
        for raw in [*replacements.values(),unknown_provider,"new-history-49","res-history-50"]:
            self.assertNotIn(raw,page)
        self.assertNotIn(KEY.hex(),page)
        self.assertNotIn(base64.b64encode(KEY).decode(),page)
        a,b=public["sessions"][0],public["sessions"][4]
        old=public["sessions"][-1]
        self.assertEqual(a["provider"],"Unknown")
        for field in ("host_id","repo_id","workspace_id","session_id"):
            self.assertNotEqual(a[field],b[field],field)
            self.assertEqual(a[field],old[field],field)
        self.assertNotEqual(a["request_id"],old["request_id"])
        self.assertNotEqual(a["reservation_id"],old["reservation_id"])
        self.assertEqual(a["host_id"],public["hosts"][0]["host_id"])
        self.assertEqual(public["identity_mode"],"opaque_per_view")
        self.assertEqual(public,normalize(s,alias_key=KEY))
        self.assertNotEqual(public,normalize(s,alias_key=bytes(reversed(range(32)))))
        self.assertNotEqual(normalize(s),normalize(s))
        for f in ("host_id","repo_id","workspace_id","session_id","request_id","reservation_id"):
            self.assertRegex(a[f],r"^[HRWSQV]-[0-9a-f]{20}$")
        for raw in ("~/home/private/file","/tmp/secret-path","C:\\Users\\private"):
            malformed=demo_snapshot();malformed["sessions"][0]["workspace_id"]=raw
            with self.assertRaises(ValueError): render_dashboard(malformed)

    def test_id_consistency(self):
        for key,bad in (("request_id","x y"),("host_id","other"),("repo_id","bad/repo"),("provider",""),("session_id",'">'),("state","real"),("priority","urgent")):
            s=demo_snapshot();s["sessions"][0][key]=bad
            with self.assertRaises(ValueError,msg=key):normalize(s)
        s=demo_snapshot();s["sessions"].append(copy.deepcopy(s["sessions"][0]))
        with self.assertRaises(ValueError):normalize(s)

    def test_historical_scope_and_active_uniqueness(self):
        s=demo_snapshot()
        old=copy.deepcopy(s["sessions"][0])
        old.update(state="completed",request_id="historical-01",enqueue_seq=86,reservation_id="history-res",reason="fixture_completed")
        s["sessions"].append(old)
        m=normalize(s)
        self.assertEqual(m["sessions"][-1]["state"],"completed")
        changed=copy.deepcopy(s);changed["sessions"][-1]["provider"]="other"
        with self.assertRaises(ValueError):normalize(changed)
        changed=copy.deepcopy(s);changed["sessions"][-1].update(state="pending",reservation_id=None)
        with self.assertRaises(ValueError):normalize(changed)

    @unittest.skipUnless(shutil.which("node"),"Node required for deterministic DOM execution")
    def test_workspace_owner_ambiguity_visible(self):
        s=demo_snapshot()
        # The core binds repository per session scope, not globally per
        # worktree; separate active sessions can name different repo IDs.
        s["sessions"][1]["repo_id"]="other-repo"
        m=normalize(s,alias_key=KEY)
        a,b=m["sessions"][:2]
        self.assertEqual(a["host_id"],b["host_id"])
        self.assertEqual(a["workspace_id"],b["workspace_id"])
        self.assertNotEqual(a["repo_id"],b["repo_id"])
        self.assertNotEqual(a["session_id"],b["session_id"])
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/"model.json";p.write_text(json.dumps(m))
            result=subprocess.run(["node",str(Path(__file__).with_name("governor_dom_harness.js")),str(p),str(STATIC/"governor.js"),"ambiguity"],capture_output=True,text=True)
            self.assertEqual(result.returncode,0,result.stderr)
            self.assertIn("DOM PASS",result.stdout)

    def test_reservations_match_state_and_budget(self):
        for mutate in (
            lambda s:s["hosts"][0].update(reserved_mib=1),
            lambda s:s["hosts"][0].update(starting_slots=1),
            lambda s:s["hosts"][0].update(reserved_slots=0),
            lambda s:s["hosts"][0].update(capacity_mib=True),
            lambda s:s["hosts"][0].update(interactive_streak=4),
            lambda s:s["sessions"][0].update(reservation_id=None),
            lambda s:s["sessions"][5].update(reservation_id="fake"),
            lambda s:s["sessions"][1].update(reservation_id=s["sessions"][0]["reservation_id"]),
        ):
            s=demo_snapshot();mutate(s)
            with self.assertRaises(ValueError):normalize(s)

    def test_standalone_csp_and_immutability(self):
        s=demo_snapshot();source=copy.deepcopy(s)
        page=render_dashboard(s)
        self.assertEqual(s,source)
        self.assertNotEqual(page,render_dashboard(s))
        self.assertEqual(render_dashboard(s,alias_key=KEY),render_dashboard(s,alias_key=KEY))
        js=(STATIC/"governor.js").read_bytes()
        digest=base64.b64encode(hashlib.sha256(js).digest()).decode()
        self.assertIn("script-src 'sha256-"+digest+"'",page)
        self.assertIn("connect-src 'none'",page)
        self.assertIn("form-action 'none'",page)
        self.assertNotIn('src="http',page)
        self.assertIn("Freshness unknown",page)
        self.assertIn("No timestamp or live host connection",page)

    def test_cli_status_and_no_overwrite(self):
        with tempfile.TemporaryDirectory() as d:
            path=Path(d);source=path/"status.json";source.write_text(json.dumps(demo_snapshot()))
            dest=path/"preview.html";cmd=[sys.executable,"-B","-m","governor.dashboard","--status",str(source),"--output",str(dest)]
            result=subprocess.run(cmd,capture_output=True,text=True)
            self.assertEqual(result.returncode,0,result.stderr)
            initial=dest.read_bytes()
            self.assertEqual(model(dest.read_text())["sequence"],90)
            result=subprocess.run(cmd,capture_output=True,text=True)
            self.assertNotEqual(result.returncode,0)
            self.assertEqual(dest.read_bytes(),initial)
            source.write_text('{"mode":"live"}')
            result=subprocess.run(cmd[:-1]+[str(path/"invalid.html")],capture_output=True,text=True)
            self.assertNotEqual(result.returncode,0)
            self.assertFalse((path/"invalid.html").exists())

    @unittest.skipUnless(shutil.which("node"),"Node required for deterministic DOM execution")
    def test_production_dom_execution(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/"model.json";p.write_text(json.dumps(normalize(demo_snapshot())))
            res=subprocess.run(["node",str(Path(__file__).with_name("governor_dom_harness.js")),str(p),str(STATIC/"governor.js")],capture_output=True,text=True)
            self.assertEqual(res.returncode,0,res.stderr)
            self.assertIn("DOM PASS",res.stdout)


if __name__=="__main__":unittest.main()
