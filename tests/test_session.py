from contextlib import nullcontext
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from portbridge import actions, interactive, protocol, reports, session, transport as usb


class TestSession(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.run_id = "12"*16
        for module in (usb, reports):
            ctx = patch.object(module, "REPORTS", self.root)
            ctx.start()
            self.addCleanup(ctx.stop)
        self.current = dict(project="demo", run=self.run_id, phase="running", uptime_ms=12345)

    def test_bad_analog_gestures_never_connect(self):
        with patch.object(usb, "state") as state:
            for kw in (dict(left=[-1.1, 0]), dict(right=[0, float("nan")]), dict(touch=[.1, -.2]),
                       dict(to=[.4, .4]), dict(touch=[0,0], to=[1,1]), dict(left=[1]), dict(left=[True,0])):
                with self.assertRaises(ValueError):
                    interactive.step("demo", self.run_id, **kw)
            state.assert_not_called()

    def test_old_build_rejects_gesture(self):
        with patch.object(usb, "lock", side_effect=lambda **k: nullcontext()), \
                patch.object(usb, "state", return_value=self.current), \
                patch.object(usb, "read_remote", side_effect=FileNotFoundError), patch.object(usb, "command") as send:
            with self.assertRaisesRegex(RuntimeError, "pb_input"):
                interactive.step("demo", self.run_id, touch=[0,1])
            send.assert_not_called()

    def test_full_gesture_and_cached_frame(self):
        sent = []
        def accept(op, project, dest, path):
            sent.append(path.read_bytes().decode().split())
        frame = b"P6\n1 1\n255\nrgb"
        with patch.object(usb, "lock", side_effect=lambda **k: nullcontext()), \
                patch.object(usb, "state", return_value=self.current), patch.object(usb, "command", accept), \
                patch.object(usb, "read_remote", side_effect=[b'{"input":2}', frame]):
            result = interactive.step("demo", self.run_id, ["A","B"], 20, left=[1,-1], right=[0,.5],
                                      touch=[0,1], to=[1,0])
        self.assertEqual(list(map(int, sent[0][1:])), [20,3,32767,-32767,0,16384,1,0,719,1279,0,42345])
        self.assertEqual(reports.frame_png(self.run_id), Path(result["png"]).read_bytes())
        self.assertEqual(reports.report(self.run_id)["frame"]["snapshot"], result["snapshot"])
        with self.assertRaises(ValueError):
            reports.save_frame(self.run_id, "45"*16, b"partial", "test")
        self.assertEqual(reports.latest_frame(self.run_id)["snapshot"], result["snapshot"])

    def test_live_utf8_cursor_and_truncation(self):
        text = "abcёж".encode()
        with patch.object(usb, "command", side_effect=[(text,7), (text[3:],7), FileNotFoundError(), (b"x",1)]):
            a = session.tail("demo", self.run_id, limit=4)
            self.assertEqual((a["text"], a["next_offset"]), ("abc",3))
            b = session.tail("demo", self.run_id, offset=a["next_offset"])
            self.assertEqual((b["text"], b["next_offset"]), ("ёж",7))
            c = session.tail("demo", self.run_id, offset=7)
            self.assertTrue(c["reset"])
            self.assertEqual(c["text"],"x")

    def test_quota_limits_and_guards(self):
        info = usb.warnings(dict(test_bytes=15<<30, storage_limit=15<<30, auto_clean=True,
                                 storage_warning=True, reclaimable=123))
        self.assertIn("13.5 GiB", info["warning"])
        self.assertIn("15 GiB", info["warning"])
        with patch.object(usb, "command") as send:
            for file in ("../app.nro", "saves.dat", "exit.txt", "assets/title.keys", "a.ppm", "order.txt"):
                with self.assertRaises(ValueError):
                    session.storage("delete","demo",self.run_id,file)
            with self.assertRaises(ValueError):
                session.storage("delete")
            send.assert_not_called()
            send.return_value = {"result":"ok"}
            session.storage("pin","demo",self.run_id,"ab"*16+".ppm")
            send.assert_called_once_with("storage","demo",self.run_id+"/"+"ab"*16+".ppm",arg=1)

    def test_incremental_tree_does_not_send_matching_assets(self):
        (self.root/"a").write_bytes(b"same")
        (self.root/"b").write_bytes(b"changed")
        digest = protocol.sha(self.root/"a")
        with patch.object(actions,"command",return_value=dict(size=4,sha256=digest)), \
                patch.object(actions,"push",return_value={}) as push:
            rows = actions.batch("demo",self.root)
            self.assertEqual([x["skipped"] for x in rows],[True,False])
            self.assertEqual(push.call_count,1)
            self.assertEqual(push.call_args.args[2],"b")

    def test_read_retry_never_replays_writes(self):
        with patch.object(usb, "reconnect"), patch.object(usb, "_command",
                side_effect=[OSError(),(b"log",100),OSError()]) as call:
            self.assertEqual(usb.command("get","demo","log",arg=40),(b"log",100))
            self.assertEqual(call.call_args_list[0],call.call_args_list[1])
            with self.assertRaises(OSError):
                usb.command("put","demo","asset")
            self.assertEqual(call.call_count,3)

    def test_wrong_run_never_restarted(self):
        with patch.object(session,"inspect_nro",return_value={"portbridge_markers":True}), \
                patch.object(usb,"lock",return_value=nullcontext()), patch.object(usb,"state",return_value=self.current), \
                patch.object(usb,"run_test") as launch, patch.object(usb,"command") as send:
            with self.assertRaisesRegex(RuntimeError,"Run changed"):
                session.restart("demo","23"*16,"build.nro")
            send.assert_not_called()
            launch.assert_not_called()

    def test_short_handoff_is_rechecked_without_resending(self):
        with patch.object(usb, "inspect_nro", return_value={}), patch.object(usb.time, "sleep"), \
                patch.object(usb.secrets, "token_hex", return_value=self.run_id), \
                patch.object(usb, "command", return_value=dict(self.current,phase="interrupted")) as send, \
                patch.object(usb, "state", return_value=dict(self.current,launcher=False)):
            self.assertEqual(usb.run_test("demo","demo.nro")["phase"],"running")
            send.assert_called_once()

    def test_identity_from_card(self):
        meta = dict(size=3,sha256="aa",build_id="bb")
        with patch.object(session,"inspect_nro",return_value=meta), \
                patch.object(usb,"command",side_effect=[meta,dict(meta,build_id="cc")]):
            self.assertTrue(session.verify("demo",self.run_id,"demo.nro")["passed"])
            self.assertFalse(session.verify("demo",self.run_id,"demo.nro")["passed"])

    def test_health_never_claims_crash_from_stale_render(self):
        sample = dict(sample_ms=15000,tick_ms=14999,present_ms=1)
        self.assertEqual(session.health_state("running",15100,sample),"render_stalled_or_paused")
        self.assertEqual(session.health_state("running",26000,sample),"heartbeat_stale")
        self.assertEqual(session.health_state("interrupted",26000,sample),"interrupted")
        self.assertEqual(session.health_state("running",26000,{}),"running_uninstrumented")

    def test_arguments_and_history(self):
        self.assertEqual(protocol.plan(0,[],["--map","new world"]), "0\n--args\n--map\nnew world\n")
        for args in (["bad\n"],["a\0"],["x"*4096],["a"]*33):
            with self.assertRaises(ValueError):
                protocol.plan(args=args)
        folder = self.root/self.run_id
        folder.mkdir()
        (folder/"request.json").write_text(json.dumps(dict(self.current,nro={"file":"demo.nro"})))
        self.assertEqual(session.history("demo")[0]["run"], self.run_id)
        self.assertFalse(session.history("other"))
        with self.assertRaises(ValueError):
            session.check("other",self.run_id)
