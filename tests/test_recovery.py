import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from portbridge import diagnostics, interactive, observer, protocol, reports, session, transport as usb


class RecoveryTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name).resolve()
        for module, name, value in ((reports,"REPORTS",root), (usb,"REPORTS",root), (usb,"LOCAL",root/"local")):
            ctx = patch.object(module, name, value)
            ctx.start()
            self.addCleanup(ctx.stop)
        self.old = "10"*16
        self.new = "20"*16
        self.snap = "ab"*16
        self.status = dict(run=self.new, project="demo", launcher=False, phase="running", sleep_rc=0)
        for run in (self.old,self.new):
            (root/run).mkdir()
            (root/run/"request.json").write_text(json.dumps({"project":"demo","run":run,"nro":{}}))

    def test_watchdog_plan_legacy_and_limits(self):
        self.assertEqual(protocol.plan(), "0\n")
        self.assertEqual(protocol.plan(10, [(2,5,1)], ["--file","abc"], 6),
                         "10000\n2 5 1\n--watchdog 6000\n--args\n--file\nabc\n")
        self.assertIn("--watchdog 0\n",protocol.plan(stall_seconds=0))
        for value in (True,4,-1,86401,1.5):
            with self.assertRaises(ValueError):
                protocol.plan(stall_seconds=value)

    def test_health_distinguishes_stalls_and_unavailable_sensors(self):
        data = dict(sample_ms=1000,tick_ms=850,present_ms=860,frames=4,fps_x100=5377,used=20,
                    peak=30,total=60,focused=1,paused=1,battery_pct=95,soc_mc=37500,gpu_pct_x100=-1)
        health = session.decode_health(json.dumps(data))
        self.assertNotIn("gpu_pct_x100",health)
        self.assertEqual(health["soc_mc"],37500)
        self.assertEqual(session.health_state("running",12000,health),"paused_or_background")
        self.assertEqual(session.health_state("running",12000,dict(health,paused=0,stalls=1)),
                         "watchdog_stop_requested")
        self.assertEqual(session.health_state("exception",12000,health),"exception")

    def test_auto_collect_interruption_needs_two_samples(self):
        info = dict(self.status,phase="interrupted")
        with patch.object(observer.time,"sleep"), patch.object(usb,"state",side_effect=[info,info]), \
                patch.object(usb,"collect",return_value={"run":self.new,"files":{}}) as collect, \
                patch.object(usb,"command") as write:
            observer.observe("demo",self.new)
            collect.assert_called_once_with("demo",self.new,live=True)
            write.assert_not_called()
        self.assertEqual(diagnostics.bundle(self.new)["phase"],"interrupted")

    def test_observer_ignores_short_transition(self):
        with patch.object(observer.time,"sleep"), patch.object(usb,"state",side_effect=[
                dict(self.status, phase="interrupted"), self.status, dict(self.status,phase="0")]), \
                patch.object(usb,"collect") as collect:
            observer.observe("demo",self.new)
            collect.assert_not_called()

    def test_observer_only_reads_original_after_run_change(self):
        with patch.object(observer.time,"sleep"), patch.object(usb,"state",return_value=self.status), \
                patch.object(usb,"collect",return_value={"files":{}}) as collect, patch.object(usb,"command") as write:
            observer.observe("demo",self.old)
            collect.assert_called_once_with("demo",self.old,live=True)
            write.assert_not_called()
        self.assertEqual(diagnostics.bundle(self.old)["phase"],"unknown")

    def test_stalled_snapshot_once_then_exit(self):
        with patch.object(observer.time,"sleep"), patch.object(usb,"state",side_effect=[
                dict(self.status,failure_saved=True),dict(self.status,failure_saved=True),
                dict(self.status,phase="stalled",launcher=True)]), \
                patch.object(usb,"collect",return_value={"run":self.new,"files":{"failure.txt":32}}) as collect:
            observer.observe("demo",self.new)
            self.assertEqual(collect.call_count,2)
            self.assertEqual(diagnostics.bundle(self.new)["phase"],"stalled")

    def test_wait_does_not_count_an_offline_sample_as_interrupted(self):
        first = dict(self.status, phase="interrupted")
        clock = [0]
        def delay(seconds):
            clock[0] += 3
        with patch.object(usb.time, "monotonic", side_effect=lambda: clock[0]), \
                patch.object(usb.time, "sleep", side_effect=delay), \
                patch.object(usb, "state", side_effect=[OSError(), dict(first, phase="0", launcher=True)]), \
                patch.object(usb, "collect", return_value={"run":self.new,"files":{}}):
            self.assertEqual(usb.wait_run("demo", self.new, 20, first)["phase"], "0")

    def test_observer_retries_missing_failure_after_usb_error(self):
        info = dict(self.status, phase="exception", failure_saved=True)
        with patch.object(observer.time, "sleep"), patch.object(usb, "state", return_value=info), \
                patch.object(usb, "collect", side_effect=[ValueError("temporary bad block"),
                    {"run":self.new,"files":{}}, {"run":self.new,"files":{"failure.txt":10}}]) as collect:
            observer.observe("demo", self.new)
            self.assertEqual(collect.call_count, 3)
        self.assertEqual(diagnostics.bundle(self.new)["phase"], "exception")

    def test_torn_frame_preserves_exception(self):
        def read(op, project, name, **kwargs):
            if name.endswith("/failure.txt"):
                return b"error", 5
            if name.endswith("/frame.ppm"):
                return b"partial", 7
            raise FileNotFoundError(name)
        with patch.object(usb, "command", side_effect=read):
            result = usb.collect("demo", self.new)
        self.assertIn("frame_error", result)
        self.assertEqual(diagnostics.bundle(self.new)["failure"]["exception"], "error")

    def test_background_result_respects_foreground_wait(self):
        usb.save_result(self.new, dict(run=self.new,phase="37",launcher=True))
        usb.save_result(self.new, dict(run=self.new,phase="37",launcher=False), background=True)
        self.assertTrue(json.loads(reports.artifact(self.new, "result.json").read_bytes())["launcher"])

    def test_replay_correlated_steps_only(self):
        diagnostics.record(self.old,"step",buttons=["A"],frames=3,snapshot=self.snap)
        diagnostics.record(self.old,"frame",snapshot=self.snap)
        diagnostics.record(self.old,"step",buttons=["B"],frames=1,snapshot="de"*16)
        with patch.object(interactive,"step",return_value={"snapshot":"ef"*16}) as step:
            result = interactive.replay("demo",self.new,self.old)
            self.assertEqual(result["confirmed"],1)
            step.assert_called_once_with("demo", self.new, buttons=["A"],frames=3)
            for args in (("other",self.new,self.old),("demo",self.old,self.old)):
                with self.assertRaises(ValueError):
                    interactive.replay(*args)

    def test_create_only_rejects_legacy_before_any_write(self):
        with patch.object(usb,"state",return_value={"version":"0.3.0"}), patch.object(usb,"mtp") as send:
            with self.assertRaisesRegex(RuntimeError, "0.4.0"):
                usb.command("put","demo","test-saves/new/save",Path("save"),arg=2)
            send.assert_not_called()
