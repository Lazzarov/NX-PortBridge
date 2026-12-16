from contextlib import nullcontext
import hashlib
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from portbridge import test_saves as saves, transport as usb


class SaveCard:
    """Model the signed protocol boundary, including exclusive profile creation."""
    def __init__(self):
        self.state = dict(project="demo", run="0"*32, phase="0", launcher=True, version="0.4.0")
        self.files = {"data/test-saves/base/slot 1/мир.dat": b"x" * (saves.CHUNK + 13),
                      "data/test-saves/base/options.ini": b"view=1", "data/test-saves/base/zero": b"",
                      "data/saves/real.bin": b"untouched"}
        self.calls = []
        self.bad_hash = False

    def command(self, op, project, path, source=None, arg=0):
        if project != "demo" or not (path == saves.BASE or path.startswith(
                "test-saves/" if op == "put" else saves.BASE + "/")):
            raise AssertionError((op, project, path))
        self.calls.append((op, path, arg))
        if op == "list":
            prefix = path + "/"
            items = set()
            for name in self.files:
                if name.startswith(prefix):
                    child, sep, _ = name[len(prefix):].partition("/")
                    items.add(("d" if sep else "f") + "\t" + child + "\n")
            if not items:
                raise FileNotFoundError(path)
            data = "".join(sorted(items)).encode()
            return data, len(data)
        if op == "put":
            dest = "data/" + path
            prefix = "/".join(dest.split("/")[:3]) + "/"
            if arg not in (1, 2) or dest in self.files or (
                    arg == 2 and any(name.startswith(prefix) for name in self.files)):
                raise FileExistsError(dest)
            self.files[dest] = source.read_bytes()
            return {"result": "ok"}
        data = self.files[path]
        if op == "get":
            return data[arg:arg+saves.CHUNK], len(data)
        if op == "hash":
            return dict(size=len(data), sha256="wrong" if self.bad_hash else hashlib.sha256(data).hexdigest())
        raise AssertionError(op)


class TestSaves(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.card = SaveCard()
        self.root = Path(tmp.name)
        for context in (patch.object(usb, "REPORTS", self.root),
                        patch.object(usb, "lock", side_effect=lambda **kw: nullcontext()),
                        patch.object(usb, "state", side_effect=lambda: dict(self.card.state)),
                        patch.object(usb, "command", side_effect=self.card.command)):
            context.start()
            self.addCleanup(context.stop)

    def backup(self):
        return saves.backup("demo", "base")

    def test_roundtrip_nested_empty_and_chunked(self):
        snapshot = self.backup()
        self.assertEqual(snapshot["files"], 3)
        self.assertTrue(snapshot["verified"])
        self.assertTrue(any(op == "get" and arg == saves.CHUNK for op, _, arg in self.card.calls))
        result = saves.restore("demo", snapshot["backup_id"], "copy")
        self.assertTrue(result["verified"])
        self.assertEqual([arg for op, _, arg in self.card.calls if op == "put"], [2, 1, 1])
        self.assertEqual(self.card.files["data/saves/real.bin"], b"untouched")
        for name, data in self.card.files.items():
            if "/base/" in name:
                self.assertEqual(self.card.files[name.replace("/base/", "/copy/")], data)

    def test_reject_active_or_changed_runs(self):
        for phase in ("running", "queued"):
            self.card.state.update(phase=phase)
            with self.assertRaises(RuntimeError):
                self.backup()
        self.assertFalse(self.card.calls)
        self.card.state.update(phase="0")
        with patch.object(usb, "state", side_effect=[self.card.state, dict(self.card.state, run="1"*32)]):
            with self.assertRaises(RuntimeError):
                self.backup()
        self.assertEqual(list(self.root.rglob("manifest.json")), [])

    def test_bad_sd_hash_never_publishes(self):
        self.card.bad_hash = True
        with self.assertRaisesRegex(ValueError, "SD test save mismatch"):
            self.backup()
        self.assertEqual(list(self.root.rglob("*.blob")), [])
        self.assertEqual(list(self.root.rglob("manifest.json")), [])

    def test_bad_local_blob_is_detected_before_first_upload(self):
        snapshot = self.backup()
        (Path(snapshot["directory"])/"0002.blob").write_bytes(b"tamper")
        self.card.calls.clear()
        with self.assertRaisesRegex(ValueError, "Local test save mismatch"):
            saves.restore("demo", snapshot["backup_id"], "copy")
        self.assertFalse(self.card.calls)

    def test_manifest_digest_project_and_original(self):
        snapshot = self.backup()
        self.card.calls.clear()
        for project, profile in (("other", "copy"), ("demo", "base")):
            with self.assertRaises(ValueError):
                saves.restore(project, snapshot["backup_id"], profile)
        (Path(snapshot["directory"])/"manifest.json").write_text("{}")
        with self.assertRaisesRegex(ValueError, "manifest digest"):
            saves.restore("demo", snapshot["backup_id"], "copy")
        self.assertFalse(self.card.calls)

    def test_new_profile_only_and_legacy_refused(self):
        snapshot = self.backup()
        self.card.files["data/test-saves/COPY/other.dat"] = b"keep"
        with self.assertRaises(FileExistsError):
            saves.restore("demo", snapshot["backup_id"], "copy")
        self.card.state.update(version="0.3.0")
        with self.assertRaisesRegex(RuntimeError, "create-only"):
            saves.restore("demo", snapshot["backup_id"], "other")
        self.assertFalse(any(op == "put" for op, _, _ in self.card.calls))

    def test_device_refuses_folder_created_after_check(self):
        snapshot = self.backup()
        def race(op, project, path, *args, **kw):
            if op == "put":
                self.card.files["data/test-saves/copy/options.ini"] = b"keep"
            return self.card.command(op, project, path, *args, **kw)
        with patch.object(usb, "command", side_effect=race), self.assertRaises(FileExistsError):
            saves.restore("demo", snapshot["backup_id"], "copy")
        self.assertEqual(self.card.files["data/test-saves/copy/options.ini"], b"keep")

    def test_no_traversal_through_input_or_card(self):
        for name in ("../base", ".hidden", "a/b", "a:b", "a"*32, "BASE"):
            with self.assertRaises(ValueError):
                saves.backup("demo", name)
        with self.assertRaises(ValueError):
            saves.restore("demo", "../other", "new")
        self.assertFalse(self.card.calls)
        for raw in (b"f\t../save\n", b"f\t..\\save\n", b"f\tfile\nf\tFILE\n", b"f\tprod.keys\n",
                    b"d\t..\n", b"f\tbroken", b"f\ta\n" + b"x"*saves.CHUNK):
            with patch.object(usb, "command", return_value=(raw, len(raw))), self.assertRaises(ValueError):
                self.backup()

    def test_manifest_paths_and_hardlinks_rejected(self):
        snapshot = self.backup()
        folder = Path(snapshot["directory"])
        path = folder / "manifest.json"
        data = json.loads(path.read_text(encoding="utf-8"))
        data["files"][0]["path"] = "../outside"
        raw = json.dumps(data).encode()
        new_id = hashlib.sha256(raw).hexdigest()[:32]
        bad = folder.parent / new_id
        bad.mkdir()
        (bad / "manifest.json").write_bytes(raw)
        with self.assertRaises(ValueError):
            saves.restore("demo", new_id, "copy")
        try:
            os.link(folder / "0000.blob", self.root / "hardlink")
        except OSError:
            self.skipTest("Hard links unavailable")
        with self.assertRaisesRegex(ValueError, "without links"):
            saves.restore("demo", snapshot["backup_id"], "copy")

    def test_sd_mismatch_never_reports_successful_restore(self):
        snapshot = self.backup()
        self.card.bad_hash = True
        with self.assertRaisesRegex(ValueError, "SD test save mismatch"):
            saves.restore("demo", snapshot["backup_id"], "copy")
        with self.assertRaises(FileExistsError):
            saves.restore("demo", snapshot["backup_id"], "copy")
