from contextlib import nullcontext
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from portbridge import interactive, reports, transport, wpd


class TestInteractive(unittest.TestCase):
    def test_named_buttons(self):
        self.assertEqual(interactive.mask_for([]), 0)
        self.assertEqual(interactive.mask_for(["a", "Right", "A"]), 1 | (1 << 14))
        with self.assertRaises(ValueError):
            interactive.mask_for(["home"])

    def test_no_input_sent_to_a_different_run(self):
        with patch.object(transport, "lock", side_effect=lambda **k: nullcontext()), \
                patch.object(transport, "state", return_value={"project": "demo", "phase": "running", "run": "0"*32}), \
                patch.object(transport, "command") as send:
            with self.assertRaisesRegex(RuntimeError, "must be active"):
                interactive.step("demo", "1"*32, ["A"])
            send.assert_not_called()

    def test_step_matches_screenshot_to_single_request(self):
        run, token = "ab"*16, "73"*16
        meta = dict(project="demo", run=run, phase="running")
        sent = []

        def accept(op, project, dest, path):
            sent.append((op, project, dest, path.read_text()))

        with tempfile.TemporaryDirectory() as tmp, patch.object(reports, "REPORTS", Path(tmp)), \
                patch.object(transport, "lock", side_effect=lambda **k: nullcontext()), \
                patch.object(transport, "state", return_value=meta), patch.object(transport, "command", accept), \
                patch.object(interactive.secrets, "token_hex", return_value=token), \
                patch.object(transport, "read_remote", side_effect=[FileNotFoundError(),b"P6\n1 1\n255\nrgb"]) as get:
            result = interactive.step("demo", run, ["B"], 3)
            self.assertEqual(sent, [("put", "demo", f"pb-{run}.cmd", f"{token} 3 2\n")])
            self.assertEqual(get.call_count, 2)
            self.assertEqual(get.call_args.args[1], f"runs/{run}/{token}.ppm")
            self.assertTrue(Path(result["png"]).read_bytes().startswith(b"\x89PNG"))
            with self.assertRaises(ValueError):
                reports.frame_png(run, "../escape")


class TestTransport(unittest.TestCase):
    def test_runtime_never_invokes_explorer_or_powershell(self):
        with patch.object(subprocess, "run", return_value=subprocess.CompletedProcess([], 0, "ok", "")) as start:
            for action in ("detect", "send", "state", "data"):
                transport.mtp(action, None if action == "detect" else Path("test"))
                cmd = start.call_args.args[0]
                self.assertIn("wpd.py", Path(cmd[2]).name)
                self.assertEqual(start.call_args.kwargs["stdin"], subprocess.DEVNULL)

    def test_timeout_never_resends_a_job(self):
        with patch.object(subprocess, "run", side_effect=subprocess.TimeoutExpired("wpd", 3)) as start:
            with self.assertRaises(subprocess.TimeoutExpired):
                transport.mtp("send", Path("test"))
            self.assertEqual(start.call_count, 1)

    def test_wpd_hresult(self):
        with self.assertRaisesRegex(wpd.WpdError, "0x80042009"):
            wpd.check(0x80042009 - 2**32, "GetValues")
        wpd.check(1, "Next")
