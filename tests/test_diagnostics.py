import hashlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from portbridge import diagnostics as diag, reports, transport


class TestDiagnostics(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.before, self.after, self.token = "01" * 16, "02" * 16, "ab" * 16
        for mod, key, path in ((reports, "REPORTS", self.root), (transport, "LOCAL", self.root / "private")):
            p = patch.object(mod, key, path)
            p.start()
            self.addCleanup(p.stop)
        self.folder = self.root / self.before
        self.request(self.before)
        self.request(self.after)

    def request(self, run, project="demo"):
        path = self.root / run
        path.mkdir(exist_ok=True)
        req = {"project": project, "run": run, "plan": "--args\nPRIVATE_ARG",
               "nro": {"sha256": run * 2, "build_id": "fc" * 32, "file": "C:/PRIVATE_PATH/game.nro"}}
        (path / "request.json").write_text(json.dumps(req))

    def test_failure_and_latest_verified_frame_only(self):
        frame = b"P6\n1 1\n255\nrgb"
        reports.save_frame(self.before, self.token, frame, "step")
        (self.folder / "stage.txt").write_text("loading")
        (self.folder / "stderr.log").write_bytes(b"old-line\n" + b"x" * 4150 + b"\nlast line")
        (self.folder / "failure.txt").write_text("Missing asset\nLoader.cpp:27\nmain\n")
        (self.folder / "exit.txt").write_text("exception")
        (self.folder / "game.log").write_bytes("Ошибка ресурса".encode())
        (self.folder / "private.log").write_text("PRIVATE_LOG")
        diag.record(self.before, "health", health={"stalls": 2, "sample_ms": 3, "other": "PRIVATE_SAMPLE"})
        data = diag.bundle(self.before)
        self.assertEqual(data["source"], "local_cache")
        self.assertEqual(data["phase"], "exception")
        self.assertEqual(data["stage"], "loading")
        self.assertEqual(data["failure"]["exception"], "Missing asset")
        self.assertEqual(data["failure"]["stack"], "Loader.cpp:27\nmain")
        self.assertTrue(data["logs"]["stderr.log"]["truncated"])
        self.assertEqual(len(data["logs"]["stderr.log"]["tail"]), 4096)
        self.assertEqual(data["logs"]["game.log"]["tail"], "Ошибка ресурса")
        self.assertEqual(data["frame"]["snapshot"], self.token)
        self.assertEqual(data["frame"]["sha256"], hashlib.sha256(frame).hexdigest())
        self.assertEqual(data["nro"]["sha256"], self.before * 2)
        text = (self.folder / "diagnostics.json").read_text(encoding="utf-8")
        self.assertEqual(json.loads(text), data)
        self.assertNotIn("PRIVATE_", text)
        self.assertEqual(data["actions"][-1]["health"], {"sample_ms": 3, "stalls": 2})

    def test_incomplete_files_do_not_invent_exception_or_frame(self):
        (self.folder / "health.json").write_text("{")
        (self.folder / "result.json").write_text(json.dumps({"run": self.before, "phase": "interrupted"}))
        (self.folder / "frame.json").write_text(json.dumps({"snapshot": "../outside"}))
        data = diag.bundle(self.before)
        self.assertEqual(data["phase"], "interrupted")
        self.assertIsNone(data["frame"])
        self.assertIsNone(data["failure"])
        self.assertEqual(data["health"], {})
        self.assertEqual(data["metrics"], {})
        reports.save_frame(self.before, self.token, b"P6\n1 1\n255\nrgb", "step")
        (self.folder / (self.token + ".ppm")).write_bytes(b"P6\n1 1\n255\nnew")
        self.assertIsNone(diag.bundle(self.before)["frame"])
        (self.folder / "result.json").write_text(json.dumps({"run": self.after, "phase": "0"}))
        self.assertEqual(diag.bundle(self.before)["phase"], "unknown")

    def test_steps_require_matching_later_confirmation_and_revalidate(self):
        diag.record(self.before, "frame", snapshot=self.token)
        diag.record(self.before, "step", snapshot=self.token, buttons=["a", "Right"], frames=3,
                    left=[1, 0], right=[0.1, -0.5], touch=[0, 0], to=[1, 1], path="PRIVATE_PATH")
        self.assertEqual(diag.steps(self.before), [])
        diag.record(self.before, "frame", snapshot=self.token)
        diag.record(self.before, "frame", snapshot=self.token)
        diag.record(self.before, "step", snapshot=self.after, buttons=["B"])
        diag.record(self.before, "cancel")
        path = self.folder / "actions.jsonl"
        with path.open("ab") as stream:
            for kw in (dict(run=self.after, action="frame", snapshot=self.after),
                       dict(run=self.before, action="step", snapshot=self.before, buttons=["HOME"]),
                       dict(run=self.before, action="frame", snapshot=self.before)):
                stream.write(json.dumps(kw).encode() + b"\n")
            stream.write(b'{"unfinished":')
        self.assertEqual(diag.steps(self.before), [dict(buttons=["A", "RIGHT"], frames=3, left=[1, 0],
                         right=[0.1, -0.5], touch=[0, 0], to=[1, 1])])
        self.assertNotIn("PRIVATE_PATH", path.read_text())
        self.assertEqual(diag.bundle(self.before)["actions"][-1]["action"], "frame")

    def test_history_is_bounded_and_preserves_latest_events(self):
        with patch.object(diag, "_HISTORY", 8192):
            for i in range(100):
                diag.record(self.before, "health", health={"frames": i})
        self.assertLessEqual((self.folder / "actions.jsonl").stat().st_size, 8192)
        events = diag.bundle(self.before)["actions"]
        self.assertEqual(len(events), 32)
        self.assertEqual(events[-1]["health"]["frames"], 99)

    def test_compare_distributions_zero_baseline_and_distinct_builds(self):
        (self.folder / "metrics.tsv").write_text("0\tfps\t30\n10\tfps\t40\n5\tfps\tnan\n"
                                                   "8\tframe_ms\tinf\n6\tstalls\t0\n7\tmemory_peak\t100\n")
        (self.root / self.after / "metrics.tsv").write_text("0\tfps\t42\n6\tstalls\t1\n"
                                                            "1\tmemory_peak\t140\n2\tmemory_peak\t105\n")
        (self.folder / "partial.json").write_text('{"metrics.tsv":{"from_byte":100}}')
        result = diag.compare(self.before, self.after)
        self.assertTrue(result["before"]["metrics_truncated"])
        self.assertEqual(result["before"]["metrics"]["fps"]["count"], 2)
        self.assertEqual(result["changes"]["fps"]["delta"], 7)
        self.assertEqual(result["changes"]["fps"]["percent"], 20)
        self.assertEqual(result["changes"]["memory_peak"]["after"], 140)
        self.assertIsNone(result["changes"]["stalls"]["percent"])
        self.assertNotIn("frame_ms", result["before"]["metrics"])
        self.assertNotEqual(result["before"]["nro"]["sha256"], result["after"]["nro"]["sha256"])
        json.dumps(result, allow_nan=False)
        self.request(self.after, "other")
        with self.assertRaises(ValueError):
            diag.compare(self.before, self.after)

    def test_health_fallback_distinguishes_no_frame_hook(self):
        sample = dict(used=200, peak=220, frames=0, fps_x100=0, focused=True, main_cpu_pct_x100=1210,
                      progress_ms=2200, battery_pct=33, battery_mc=31500, soc_mc=-1, gpu_pct_x100=-1, bad=73)
        (self.folder / "health.json").write_text(json.dumps(sample))
        (self.folder / "metrics.tsv").write_text("1\tgpu_pct\t-1\n1\tbattery_pct\t-1\n")
        data = diag.bundle(self.before)
        self.assertEqual(data["metrics"]["main_cpu_pct"]["mean"], 12.1)
        self.assertEqual(data["metrics"]["battery_pct"]["mean"], 33)
        self.assertNotIn("soc_mc", data["health"])
        self.assertNotIn("gpu_pct", data["metrics"])
        self.assertNotIn("fps", data["metrics"])
        self.assertNotIn("bad", data["health"])
        sample.update(frames=1, fps_x100=5980, gpu_pct_x100=1620, soc_mc=44000, paused=False)
        (self.folder / "health.json").write_text(json.dumps(sample))
        info = diag.bundle(self.before)
        self.assertEqual(info["metrics"]["fps"]["mean"], 59.8)
        self.assertEqual(info["metrics"]["gpu_pct"]["mean"], 16.2)
        self.assertEqual(info["metrics"]["soc_mc"]["mean"], 44000)
        self.assertFalse(info["health"]["paused"])

    def test_scope_and_invalid_input(self):
        with self.assertRaises(ValueError):
            diag.bundle("../not-a-run")
        with self.assertRaises(FileNotFoundError):
            diag.bundle("ce" * 16)
        with self.assertRaises(ValueError):
            diag.record(self.before, "step", snapshot=self.token, frames=1, touch=[0, 1], to=[1, 1])
        with self.assertRaises(ValueError):
            diag.record(self.before, "step", snapshot=self.token, right=[0, float("nan")])
        (self.folder / "request.json").write_text(json.dumps(dict(run=self.after)))
        with self.assertRaises(ValueError):
            diag.bundle(self.before)

    def test_no_linked_artifacts(self):
        real = self.root / "another.txt"
        real.write_text("outside report")
        try:
            (self.folder / "stdout.log").hardlink_to(real)
        except OSError as err:
            self.skipTest(str(err))
        with self.assertRaises(ValueError):
            diag.bundle(self.before)
        self.assertFalse((self.folder / "diagnostics.json").exists())
