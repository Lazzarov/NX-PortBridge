"""Use a disposable SD model. Never call WPD or read a pairing key."""
from contextlib import nullcontext
import hashlib
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from portbridge import actions, protocol, transfers, transport as usb


def digest(data):
    return hashlib.sha256(data).hexdigest()


class Card:
    def __init__(self):
        self.staged = b""
        self.asset = b"earlier version"
        self.backups = []
        self.offsets = []
        self.reads = []
        self.fail = None
        self.resets = 0
        self.free = 20 << 30

    def interrupt(self, point):
        if self.fail == point:
            self.fail = None
            raise OSError("USB disconnected")

    def __call__(self, op, project, path, source=None, arg=0, **kwargs):
        if project != "demo":
            raise AssertionError(project)
        if op == "hash":
            return dict(size=len(self.asset), sha256=digest(self.asset))
        if op == "get":
            self.interrupt(("get", arg))
            self.reads.append(arg)
            return self.asset[arg:arg+transfers.CHUNK], len(self.asset)
        if op != "transfer":
            raise AssertionError(op)
        sha, size, offset, name = path.split("\n")
        offset, size = int(offset), int(size)
        if name != "pack.bin" or (arg and offset != len(self.staged)):
            raise AssertionError((name, offset, len(self.staged)))
        if arg == 1:
            self.interrupt(("before", offset))
            part = source.read_bytes()
            self.offsets.append(offset)
            self.staged += part
            self.interrupt(("after", offset))
        elif arg == 2:
            if self.fail == "corrupt":
                self.staged += b"x"
            if digest(self.staged) != sha or len(self.staged) != size:
                raise RuntimeError("transfer: transfer_digest_mismatch")
            self.backups.append(self.asset)
            self.asset, self.staged = self.staged, b""
            self.interrupt("commit")
            return dict(size=size, sha256=sha, ack="ab"*16, free=self.free)
        elif arg == 3:
            self.staged = b""
            self.resets += 1
        elif arg:
            raise AssertionError(arg)
        return dict(size=len(self.staged), sha256=digest(self.staged), free=self.free)


class TransferTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.file = self.root / "pack.bin"
        self.payload = b"0123456789abcdefghijklmno"
        self.file.write_bytes(self.payload)
        self.card = Card()
        for context in (patch.object(usb, "command", side_effect=self.card),
                        patch.object(actions, "command", side_effect=self.card),
                        patch.object(usb, "reconnect", return_value={}),
                        patch.object(usb, "lock", side_effect=lambda **kw: nullcontext()),
                        patch.object(actions, "REPORTS", self.root / "reports"),
                        patch.object(transfers, "BLOCK_SIZE", 8),
                        patch.object(transfers, "CHUNK", 5)):
            context.start()
            self.addCleanup(context.stop)

    def test_disconnect_before_or_after_block_does_not_duplicate_bytes(self):
        for point in (("after", 8), ("before", 8)):
            with self.subTest(point=point):
                self.card.offsets.clear()
                self.card.fail = point
                result = actions.push("demo", self.file, verify=True)
                self.assertEqual(self.card.offsets, [0, 8, 16, 24])
                self.assertEqual(result["resumed_bytes"], 16 if point[0] == "after" else 8)
                self.assertTrue(result["readback"])
                self.assertEqual(self.card.asset, self.payload)
        self.assertEqual(self.card.backups[0], b"earlier version")

    def test_resume_from_verified_partial_block_and_skip_matching_tree(self):
        self.card.staged = self.payload[:11]
        result = actions.batch("demo", self.root)[0]
        self.assertEqual(result["resumed_bytes"], 11)
        self.assertEqual(self.card.offsets, [11,19])
        self.assertTrue(actions.batch("demo", self.root)[0]["skipped"])
        self.assertEqual(len(self.card.backups), 1)

    def test_changed_prefix_restarts_only_the_staging_file(self):
        self.card.staged = b"obsolete"
        actions.push("demo", self.file)
        self.assertEqual(self.card.resets, 1)
        self.assertEqual(self.card.offsets[0], 0)
        self.assertEqual(self.card.backups, [b"earlier version"])

    def test_reconcile_commit_without_replacing_twice(self):
        self.card.fail = "commit"
        result = actions.push("demo", self.file)
        self.assertTrue(result["reconciled"])
        self.assertEqual(self.card.backups, [b"earlier version"])
        self.assertEqual(self.card.asset, self.payload)

    def test_corruption_and_low_space_preserve_original(self):
        self.card.free = 0
        with self.assertRaisesRegex(OSError, "Insufficient SD"):
            actions.push("demo", self.file)
        self.assertFalse(self.card.offsets)
        self.card.free = 20 << 30
        self.card.fail = "corrupt"
        with self.assertRaisesRegex(RuntimeError, "transfer_digest_mismatch"):
            actions.push("demo", self.file)
        self.assertEqual(self.card.asset, b"earlier version")
        self.assertFalse(self.card.backups)

    def test_download_resumes_after_client_restart(self):
        self.card.asset = self.payload
        self.card.fail = ("get", 10)
        with self.assertRaises(OSError):
            actions.pull("demo", "data/pack.bin")
        target = self.root / "reports/downloads/demo/data/pack.bin"
        self.assertFalse(target.exists())
        result = actions.pull("demo", "data/pack.bin")
        self.assertEqual(result["resumed_bytes"], 10)
        self.assertEqual(target.read_bytes(), self.payload)
        self.assertEqual(self.card.reads, [0, 5, 10, 15, 20])
        self.assertTrue(actions.pull("demo", "data/pack.bin")["skipped"])

    def test_bad_partial_download_never_replaces_old_copy(self):
        self.card.asset = self.payload
        target = self.root / "reports/downloads/demo/data/pack.bin"
        target.parent.mkdir(parents=True)
        target.write_bytes(b"old")
        self.card.fail = ("get", 10)
        with self.assertRaises(OSError):
            actions.pull("demo", "data/pack.bin")
        part = next((target.parent / ".portbridge-parts").glob("*.part"))
        part.write_bytes(b"incorrect")
        with self.assertRaisesRegex(ValueError, "digest mismatch"):
            actions.pull("demo", "data/pack.bin")
        self.assertEqual(target.read_bytes(), b"old")
        self.assertFalse(part.exists())

    def test_wire_includes_large_offset_and_only_current_block(self):
        source = self.root / "block"
        source.write_bytes(b"chunk")
        spec = f"{'a'*64}\n{transfers.MAX_FILE}\n{3 << 30}\npack.bin"
        for mode in range(4):
            packet = protocol.make_job(self.root, bytes(32), "12"*16, "transfer", "demo", spec,
                                       source if mode == 1 else None, mode)
            raw = packet.read_bytes()
            fields = protocol.HEADER.unpack_from(raw)
            self.assertEqual(fields[3:5], (11, mode))
            self.assertEqual(raw[protocol.HEADER.size:-32], spec.encode() + (b"chunk" if mode == 1 else b""))
        with self.assertRaises(ValueError):
            protocol.make_job(self.root, bytes(32), "12"*16, "transfer", "demo", spec, source, 2)

    def test_fat32_boundaries(self):
        transfers._validate("demo", "pack.bin", (1 << 32)-1)
        with self.assertRaises(ValueError):
            transfers._validate("demo", "pack.bin", 1 << 32)
        for name in ("../file", "a//b", "a\nb", "/x"):
            with self.assertRaises(ValueError):
                actions.push("demo", self.file, name)
        self.assertFalse(self.card.offsets)
