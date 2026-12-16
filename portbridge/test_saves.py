"""Verified PC snapshots of isolated PortBridge test profiles only."""
import hashlib
import json
from pathlib import Path
import re
import tempfile
import time

from . import transport as usb
from .protocol import CHUNK, HEADER, ID, MAX_JOB, PROJECT, sha, validate_path

BASE = "data/test-saves"
MAX_ENTRIES = 8192
MAX_MANIFEST = 4 << 20


def _validate(project, profile):
    if not all(isinstance(s, str) and PROJECT.fullmatch(s) for s in (project, profile)):
        raise ValueError("Expected a project and test profile using 1..31 lowercase letters, digits, _ or -")


def _idle(expected=None, *, write=False):
    with usb.lock():
        state = usb.state()
    token = state["project"], state["run"]
    if (not state["launcher"] or state["phase"] in ("running", "queued") or
            (expected is not None and token != expected)):
        raise RuntimeError("Wait for an idle launcher. A test is active or the most recent run changed.")
    if write:
        version = state.get("version", "")
        if not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", version) or tuple(map(int, version.split("."))) < (0, 4, 0):
            raise RuntimeError("Restore requires create-only writes from NX-PortBridge 0.4.0 or newer.")
    return token


def _root():
    root = usb.REPORTS / "test-saves"
    for path in (usb.REPORTS, root):
        if path.is_symlink() or path.is_junction():
            raise ValueError("Backup directory links are not supported")
    return root


def _regular(path):
    if path.is_symlink() or path.is_junction() or not path.is_file() or path.stat().st_nlink != 1:
        raise ValueError("Expected a regular local backup file without links")
    return path


def _remote(profile, relative):
    if not isinstance(relative, str) or any(
            part.casefold() in ("pair.bin", "prod.keys", "title.keys") for part in relative.split("/")):
        raise ValueError("Invalid test save filename")
    return validate_path(f"{BASE}/{profile}/{relative}")


def _listing(project, directory):
    raw, size = usb.command("list", project, directory)
    if size != len(raw) or size >= CHUNK - 128 or (raw and not raw.endswith(b"\n")):
        raise ValueError("Incomplete test profile listing")
    seen = set()
    for row in raw.decode("utf-8").split("\n")[:-1]:
        kind, sep, name = row.partition("\t")
        if not sep or kind not in ("d", "f") or "/" in name or name.casefold() in seen:
            raise ValueError("Invalid or ambiguous test profile entry")
        seen.add(name.casefold())
        yield kind, validate_path(name)


def _inventory(project, profile):
    folders, files = [""], []
    count = 0
    while folders:
        prefix = folders.pop()
        directory = f"{BASE}/{profile}" + ("/" + prefix if prefix else "")
        for kind, name in _listing(project, directory):
            count += 1
            if count > MAX_ENTRIES:
                raise ValueError("Test profile has too many entries")
            relative = f"{prefix}/{name}" if prefix else name
            _remote(profile, relative)
            (folders if kind == "d" else files).append(relative)
    if not files:
        raise ValueError("No visible files in the selected test profile")
    return sorted(files)


def _verify(project, profile, records):
    if _inventory(project, profile) != [row["path"] for row in records]:
        raise ValueError("Test profile contents changed during transfer")
    for row in records:
        actual = usb.command("hash", project, _remote(profile, row["path"]))
        if actual["size"] != row["size"] or actual["sha256"] != row["sha256"]:
            raise ValueError(f"SD test save mismatch: {row['path']}")


def _download(project, remote, destination):
    offset = 0
    with destination.open("xb") as stream:
        while True:
            data, length = usb.command("get", project, remote, arg=offset)
            if not offset:
                size = length
                if size > MAX_JOB - HEADER.size - 32 - 200:
                    raise ValueError("Test save exceeds the create-only transfer limit")
            if length != size or len(data) != min(CHUNK, size - offset):
                raise ValueError("Test save changed size or returned a short read")
            stream.write(data)
            offset += len(data)
            if offset == size:
                return size


def backup(project, profile):
    """Publish a snapshot only after verifying all files and the final SD inventory."""
    _validate(project, profile)
    with usb.lock(wait=False, name="test-saves.lock"):
        session = _idle()
        paths = _inventory(project, profile)
        root = _root()
        root.mkdir(parents=True, exist_ok=True)
        records = []
        with tempfile.TemporaryDirectory(dir=root) as tmp:
            stage = Path(tmp) / "snapshot"
            stage.mkdir()
            for index, name in enumerate(paths):
                _idle(session)
                target = stage / f"{index:04d}.blob"
                size = _download(project, _remote(profile, name), target)
                records.append(dict(path=name, size=size, sha256=sha(target)))
            _verify(project, profile, records)
            _idle(session)
            manifest = dict(format=1, project=project, profile=profile, created_ns=time.time_ns(), files=records)
            raw = json.dumps(manifest, ensure_ascii=False, indent=2).encode("utf-8")
            if len(raw) > MAX_MANIFEST:
                raise ValueError("Test save manifest too large")
            backup_id = hashlib.sha256(raw).hexdigest()[:32]
            (stage / "manifest.json").write_bytes(raw)
            folder = root / backup_id
            if folder.exists() or folder.is_symlink() or folder.is_junction():
                raise FileExistsError("Backup already exists")
            stage.rename(folder)
    return dict(project=project, profile=profile, backup_id=backup_id, directory=str(folder),
                files=len(records), size=sum(row["size"] for row in records), verified=True)


def _load(project, backup_id, profile):
    if not isinstance(backup_id, str) or not ID.fullmatch(backup_id):
        raise ValueError("Expected a 32-character lowercase hex backup ID")
    folder = _root() / backup_id
    if folder.is_symlink() or folder.is_junction() or not folder.is_dir():
        raise ValueError("Missing or linked backup directory")
    path = _regular(folder / "manifest.json")
    if path.stat().st_size > MAX_MANIFEST:
        raise ValueError("Test save manifest too large")
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest()[:32] != backup_id:
        raise ValueError("Backup manifest digest mismatch")
    manifest = json.loads(raw)
    if not isinstance(manifest, dict) or manifest.get("format") != 1 or manifest.get("project") != project:
        raise ValueError("Wrong backup format or project")
    _validate(project, manifest.get("profile"))
    if manifest["profile"] == profile:
        raise ValueError("Choose a new profile distinct from the original")
    records = manifest.get("files")
    if not isinstance(records, list) or not 1 <= len(records) <= MAX_ENTRIES:
        raise ValueError("Invalid test save manifest entries")
    names, parents = set(), set()
    previous = ""
    for index, row in enumerate(records):
        if not isinstance(row, dict) or set(row) != {"path", "size", "sha256"}:
            raise ValueError("Invalid test save entry")
        name = row["path"]
        _remote(profile, name)
        parts = name.casefold().split("/")
        parents.update("/".join(parts[:end]) for end in range(1, len(parts)))
        if name <= previous or name.casefold() in names:
            raise ValueError("Duplicate or unordered test save path")
        names.add(name.casefold())
        previous = name
        blob = _regular(folder / f"{index:04d}.blob")
        if (type(row["size"]) is not int or row["size"] > MAX_JOB - HEADER.size - 32 - 200 or
                blob.stat().st_size != row["size"] or sha(blob) != row["sha256"]):
            raise ValueError(f"Local test save mismatch: {name}")
    if names & parents:
        raise ValueError("A test save file conflicts with a directory")
    return folder, records


def restore(project, backup_id, profile):
    """Create a fresh profile. Never retry a write, overwrite or remove existing files."""
    _validate(project, profile)
    folder, records = _load(project, backup_id, profile)
    with usb.lock(wait=False, name="test-saves.lock"):
        session = _idle(write=True)
        try:
            if any(name.casefold() == profile for _, name in _listing(project, BASE)):
                raise FileExistsError("Choose an unused test profile name")
        except FileNotFoundError:
            # First restore on a fresh card. The device exclusively creates the profile.
            pass
        for index, row in enumerate(records):
            _idle(session, write=True)
            remote = _remote(profile, row["path"]).removeprefix("data/")
            source = _regular(folder / f"{index:04d}.blob")
            if sha(source) != row["sha256"]:
                raise ValueError("Local test save changed during restore")
            usb.command("put", project, remote, source, arg=2 if index == 0 else 1)
        _verify(project, profile, records)
        _idle(session, write=True)
    return dict(project=project, profile=profile, backup_id=backup_id, remote=f"{BASE}/{profile}",
                files=len(records), size=sum(row["size"] for row in records), verified=True)
