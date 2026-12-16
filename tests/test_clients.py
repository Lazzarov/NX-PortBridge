import json
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import zlib

from portbridge import clients, reports
from portbridge.toolchain import ROOT


class ClientTests(unittest.TestCase):
    def test_formats(self):
        python = r"C:\Порты и тесты\.venv\Scripts\python.exe"
        base = {"command": python, "args": [str(ROOT / "server.py")]}
        self.assertEqual(clients.config("mcp", python), {"mcpServers": {"nx-portbridge": base}})
        self.assertEqual(clients.config("stdio", python), {"type": "stdio", **base})
        self.assertEqual(clients.config("vscode", python)["servers"]["nx-portbridge"], {"type": "stdio", **base})
        self.assertEqual(clients.config("opencode", python)["mcp"]["servers"]["nx-portbridge"],
                         {"type": "local", "command": [python, *base["args"]]})
        with self.assertRaises(ValueError):
            clients.config("unknown", python)

    def test_export_is_private_and_contains_no_keys(self):
        with tempfile.TemporaryDirectory() as temp, patch.object(clients, "LOCAL", Path(temp)), \
                patch.object(clients, "interpreter", return_value=Path(sys.executable)):
            (Path(temp) / "pair.bin").write_bytes(b"A"*32)
            files = clients.export_configs()
            self.assertEqual(set(files), set(clients.FORMATS))
            for name, file in files.items():
                target = Path(file)
                self.assertEqual(target.parent, Path(temp) / "clients")
                raw = target.read_text(encoding="utf-8")
                self.assertNotIn("A"*32, raw)
                self.assertNotIn("pair.bin", raw)
                self.assertEqual(json.loads(raw), clients.config(name))

    def test_guide_without_mcp_from_another_directory(self):
        with tempfile.TemporaryDirectory() as temp:
            cli = [sys.executable, "-S", str(ROOT / "nxbridge.py")]
            output = subprocess.check_output([*cli, "guide"], cwd=temp, encoding="utf-8")
            self.assertEqual(output, clients.guide())
            self.assertIn("switch_guide", output)
            self.assertIn("switch_cancel_test", output)
            result = subprocess.run([*cli, "report", "../other"], cwd=temp, capture_output=True, encoding="utf-8")
            self.assertEqual(result.returncode, 1)
            self.assertIn("error", json.loads(result.stderr))


class ReportTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.run_id = "02" * 16
        self.root = Path(temp.name)
        self.folder = self.root / self.run_id
        self.folder.mkdir()
        ctx = patch.object(reports, "REPORTS", self.root)
        ctx.start()
        self.addCleanup(ctx.stop)

    def test_bounded_text(self):
        (self.folder / "stdout.log").write_bytes(b"old bytes" + b"\x00\xfftail")
        (self.folder / "exit.txt").write_bytes(b"0")
        (self.folder / "private.txt").write_bytes(b"NEVER READ")
        output = reports.report(self.run_id, 4)
        self.assertEqual(output["source"], "local_cache")
        self.assertEqual(output["files"]["stdout.log"]["tail"], "tail")
        self.assertTrue(output["files"]["stdout.log"]["truncated"])
        self.assertEqual(output["files"]["exit.txt"]["tail"], "0")
        self.assertNotIn("NEVER READ", str(output))
        self.assertFalse(output["frame_available"])

    def test_reject_bad_id_missing_and_oversized_inputs(self):
        for run in ("../file", "A"*32, "01", self.run_id + "/"):
            with self.assertRaises(ValueError):
                reports.report(run)
            with self.assertRaises(ValueError):
                reports.frame_png(run)
        with self.assertRaises(FileNotFoundError):
            reports.report(self.run_id)
        for limit in (0, 16385):
            with self.assertRaises(ValueError):
                reports.report(self.run_id, limit)
        (self.folder / "request.json").write_text('{"run": "wrong"}')
        with self.assertRaises(ValueError):
            reports.report(self.run_id)

    def test_frame_pixels_and_truncation(self):
        frame = self.folder / "frame.ppm"
        pixels = bytes([0, 127, 255, 42, 0, 3])
        frame.write_bytes(b"P6\n1 2\n255\n" + pixels)
        blob = reports.frame_png(self.run_id)
        self.assertEqual(blob[:8], b"\x89PNG\r\n\x1a\n")
        self.assertEqual(struct.unpack_from(">II", blob, 16), (1, 2))
        length = struct.unpack_from(">I", blob, 33)[0]
        self.assertEqual(zlib.decompress(blob[41:41 + length]), b"\0"+pixels[:3]+b"\0"+pixels[3:])
        for bad in (b"P6\n1921 1\n255\n", b"P6\n1 2\n255\npartial", b"P6\n1 2\n255\nx", b"P3\n"):
            frame.write_bytes(bad)
            with self.assertRaises(ValueError):
                reports.frame_png(self.run_id)
