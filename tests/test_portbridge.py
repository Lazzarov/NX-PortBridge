import hashlib
import hmac
import json
from pathlib import Path
import struct
import tempfile
import unittest
from unittest.mock import patch

from portbridge import protocol as p
from portbridge import transport as usb
from portbridge import reports, workflow


def nro():
    raw = bytearray(3 * 4096)
    raw[16:20] = b"NRO0"
    struct.pack_into("<I", raw, 24, len(raw))
    struct.pack_into("<6I", raw, 32, 0, 4096, 4096, 4096, 8192, 4096)
    return bytes(raw)


class UsbModel:
    """Independent byte decoder for the PC side. This model does not emulate Horizon."""
    def __init__(self, key):
        self.key = key
        self.snapshot = dict(nonce="ab"*16, ack="-", launcher=True, run="-", phase="idle", chunk=0,
                             sha256="-", size=0, result="ready", sleep_rc=0)
        self.files = {}
        self.out = b""
        self.replies = []

    def accept(self, data):
        if not hmac.compare_digest(hmac.digest(self.key, data[:-32], "sha256"), data[-32:]):
            raise ValueError("Invalid MAC")
        if data[:8] != b"NXBR0001" or data[8:24].hex() != self.snapshot["nonce"]:
            raise ValueError("Stale challenge")
        tx = data[24:40].hex()
        op, arg = struct.unpack_from("<II", data, 40)
        project = data[48:80].rstrip(b"\0").decode()
        size, count = struct.unpack_from("<IQ", data, 80)
        path = data[92:92+size].decode()
        body = data[92+size:-32]
        if len(body) != count:
            raise ValueError("Bad size")
        self.snapshot.update(nonce=hashlib.sha256(data).hexdigest()[:32], ack=tx, result="ok")
        if op == 1:
            self.snapshot.update(run=tx, project=project, phase="running", launcher=False)
            self.files[project, "runs/"+tx+"/app.nro"] = body
        if op == 2:
            self.files[project, "data/"+path] = body
        if op == 3:
            raw = self.files.get((project, path))
            if raw is None:
                self.snapshot["result"] = "not_found"
                return
            self.out = raw[arg:arg+p.CHUNK]
            self.snapshot.update(size=len(raw), chunk=len(self.out), sha256=hashlib.sha256(self.out).hexdigest())
        if op == 6:
            self.snapshot["panel"] = ("on", "off")[arg]

    def packet(self):
        data = json.dumps(self.snapshot).encode().ljust(992, b"\0")
        return data + hmac.digest(self.key, data, "sha256")

    def __call__(self, action, path):
        if action == "data":
            result = Path(path) / "data.bin"
            result.write_bytes(self.out.ljust(p.CHUNK, b"\0"))
            return str(result)
        if action == "send":
            self.accept(Path(path).read_bytes())
            result = Path(path).parent / "ack.bin"
        else:
            result = Path(path) / "state.bin"
        result.write_bytes(self.packet())
        return str(result)


class TestPortBridge(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.root = Path(t.name)
        self.key = bytes(range(32))
        self.model = UsbModel(self.key)
        key_path = self.root / "pair.bin"
        key_path.write_bytes(self.key)
        self.program = self.root / "test.nro"
        self.program.write_bytes(nro())
        self.enterContext(patch.object(reports, "REPORTS", self.root / "reports"))
        for var, value in (("KEY",key_path), ("LOCAL",self.root), ("mtp",self.model), ("REPORTS",self.root/"reports")):
            ctx = patch.object(usb, var, value)
            ctx.start()
            self.addCleanup(ctx.stop)

    def test_sdk_markers_are_only_detected_in_rodata(self):
        signatures = (b"--portbridge\0sdmc:/switch/NX-PortBridge/NX-PortBridge.nro\0"
                      b"sleep_result\0input_events\0")
        self.program.write_bytes(nro() + signatures)
        self.assertFalse(p.inspect_nro(self.program)["portbridge_markers"])
        image = bytearray(nro())
        image[4100:4100+len(signatures)] = signatures
        self.program.write_bytes(image)
        with patch.object(p, "CHUNK", 32):
            self.assertTrue(p.inspect_nro(self.program)["portbridge_markers"])
        image[4100+len(signatures)-1] = 65
        self.program.write_bytes(image)
        self.assertFalse(p.inspect_nro(self.program)["portbridge_markers"])

    def test_wire_shape_and_replay(self):
        self.assertEqual(p.HEADER.size, 92)
        file = p.make_job(self.root, self.key, self.model.snapshot["nonce"], "ping")
        data = file.read_bytes()
        self.assertEqual(len(data),124)
        self.model.accept(data)
        with self.assertRaisesRegex(ValueError, "Stale"):
            self.model.accept(data)

    def test_tampering(self):
        raw = bytearray(p.make_job(self.root, self.key, self.model.snapshot["nonce"], "run",
                                   "probe",p.plan(),self.program).read_bytes())
        raw[-75] ^= 1
        with self.assertRaisesRegex(ValueError, "MAC"):
            self.model.accept(raw)
        pkt = self.model.packet()
        with self.assertRaises(ValueError):
            p.unpack_state(pkt[:-1] + bytes([pkt[-1]^1]),self.key)
        with self.assertRaises(ValueError):
            p.unpack_state(pkt,b"X"*32)

    def test_paths(self):
        for bad in ("", "a/../b", "/x", "a//b", "C:/x", "a\\b", "a /b", "a./b",
                    "sdmc:/", "a\0b", "/.git/config", "x"*97, ".ssh/name"):
            with self.subTest(path=bad), self.assertRaises(ValueError):
                p.validate_path(bad)
        self.assertEqual(p.validate_path("assets/тест 01.cfg"), "assets/тест 01.cfg")

    def test_invalid_project_and_id(self):
        for project in ("X", "a.b", "extra/dir", "a"*32, ""):
            with self.assertRaises(ValueError):
                p.make_job(self.root,self.key,"12"*16,"ping",project)
        with self.assertRaises(ValueError):
            usb.collect("xyz", "../db")

    def test_bad_segment(self):
        valid = p.inspect_nro(self.program)
        self.assertEqual(valid["size"], 12288)
        for offset, value in [(16,0),(24,1234),(32,4096),(36,0),(40,0),(52,65536)]:
            data = bytearray(nro())
            struct.pack_into("<I",data,offset,value)
            self.program.write_bytes(data)
            with self.assertRaises(ValueError):
                p.inspect_nro(self.program)

    def test_legacy_panel_off_disabled_but_recovery_allowed(self):
        self.model.snapshot["version"] = "0.1.0"
        with self.assertRaisesRegex(RuntimeError, "Legacy screen-off"):
            usb.command("screen", arg=1)
        self.assertEqual(self.model.snapshot["ack"], "-")
        self.assertEqual(usb.command("screen", arg=0)["panel"], "on")

    def test_immediate_ack_may_precede_owner_publication(self):
        run = "52"*16
        first = dict(run=run, phase="interrupted", launcher=True, sleep_rc=0)
        running = dict(first, phase="running", launcher=False)
        done = dict(first, phase="0")
        with patch.object(usb.secrets, "token_hex", return_value=run), \
                patch.object(usb, "command", return_value=first), \
                patch.object(usb, "state", side_effect=[running, done]), \
                patch.object(usb, "collect", return_value={}), patch.object(usb.time, "sleep"):
            result = usb.run_test("test", self.program, wait=30)
            self.assertEqual(result["phase"], "0")

    def test_run_active_and_interrupted(self):
        run = usb.run_test("demo",self.program,10,[(0,1,1)])["run"]
        self.assertEqual(usb.state()["phase"], "running")
        with self.assertRaisesRegex(RuntimeError, "foreground"):
            usb.run_test("demo",self.program)
        self.assertEqual(usb.command("screen",arg=1)["panel"],"off")
        self.model.files["demo",f"runs/{run}/stderr.log"] = b"boot"
        self.assertEqual(usb.collect("demo",run,True)["files"], {"stderr.log":4})
        self.model.snapshot["phase"]="interrupted"
        self.assertEqual(usb.command("ping")["phase"], "interrupted")
        self.assertEqual(usb.command("screen",arg=0)["panel"],"on")

    def test_chunking_and_empty(self):
        for data in (b"", b"x"*(p.CHUNK+89)):
            path = self.root/"asset"
            path.write_bytes(data)
            usb.command("put","demo","folder/name",path)
            self.assertEqual(usb.read_remote("demo","data/folder/name"),data)
        with self.assertRaises(FileNotFoundError):
            usb.read_remote("demo","missing")
        with self.assertRaises(ValueError):
            usb.read_remote("demo","data/folder/name",3)

    def test_corrupt_chunk(self):
        with self.assertRaises(ValueError):
            p.check_chunk(b"x"*p.CHUNK, {"chunk":1,"sha256":"0"*64})

    def test_plan(self):
        self.assertEqual(p.plan(15, [(2,6,1),(10,12,16)]), "15000\n2 6 1\n10 12 10\n")
        for events in ([(3,3,1)], [(-1,4,0)], [(1,4,-1)], [(1,5,1)]*129):
            with self.assertRaises(ValueError):
                p.plan(1,events)

    def test_unsigned_state_does_not_send(self):
        with patch.object(usb, "state", side_effect=ValueError("Invalid response")):
            with self.assertRaises(ValueError):
                usb.command("screen",arg=1)
        self.assertEqual(self.model.snapshot["ack"], "-")

    def test_failed_build_never_deployed(self):
        spec = {"build":[["{python}","-c","raise SystemExit(4)"]],"nro":"test.nro","project":"probe"}
        profile = self.root/"demo.json"
        profile.write_text(json.dumps(spec))
        with patch.object(workflow,"REPORTS",self.root/"reports"), patch.object(workflow, "run_test") as run:
            with self.assertRaisesRegex(RuntimeError, "Build failed"):
                workflow.pipeline(profile)
            run.assert_not_called()

    def test_bad_profile(self):
        file = self.root/"profile.json"
        for fields in ({"nro":"../foreign.nro"},{"build":["run me"]}):
            file.write_text(json.dumps({"project":"a","nro":"test.nro",**fields}))
            with self.assertRaises(ValueError):
                workflow.load_profile(file)


if __name__ == "__main__":
    unittest.main()
