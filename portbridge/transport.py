"""Windows MTP transport. The local pairing directory is never a release asset."""
import contextlib
import json
import os
from pathlib import Path
import secrets
import shutil
import subprocess
import sys
import tempfile
import time
from .protocol import CHUNK, ID, check_chunk, inspect_nro, make_job, plan, sha, unpack_state
from .toolchain import ROOT, BUILD, LOCAL, check_sysmodule

KEY = LOCAL / "pair.bin"
REPORTS = ROOT / "reports"
TITLE = "4200000050425247"


def mtp(action, path=None):
    if action in ("install", "diagnostics"):
        cmd = [shutil.which("pwsh") or "powershell.exe", "-NoProfile", "-NonInteractive", "-STA",
               "-File", str(ROOT / "scripts/mtp.ps1"), "-Action", action, "-Path", str(Path(path).resolve())]
    else:
        # WPD is stdlib-only. Bypass the venv redirector so timeouts also stop
        # the actual COM worker rather than leaving its child in a USB call.
        cmd = [getattr(sys, "_base_executable", sys.executable), "-I", str(ROOT / "portbridge/wpd.py"), action]
        if path:
            cmd.append(str(Path(path).resolve()))
    for attempt in range(2):
        try:
            done = subprocess.run(cmd, capture_output=True, stdin=subprocess.DEVNULL,
                                  timeout={"install": 220, "send": 220, "diagnostics": 48}.get(action, 8),
                                  cwd=ROOT, encoding="utf-8", errors="replace", env=dict(os.environ, NO_COLOR="1"),
                                  creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            break
        except subprocess.TimeoutExpired:
            if attempt or action not in ("detect", "state"):
                raise
            if action == "state":
                (Path(path) / "state.bin").unlink(missing_ok=True)
    if done.returncode:
        raise RuntimeError(done.stderr.strip()[-900:] or "USB transport error")
    return done.stdout.strip()


def pair():
    LOCAL.mkdir(exist_ok=True)
    if not KEY.exists():
        with KEY.open("xb") as f:
            f.write(secrets.token_bytes(32))
    key = KEY.read_bytes()
    if len(key) != 32:
        raise ValueError("Invalid local pair.bin")
    return key


def stage(folder):
    folder = Path(folder)
    title = folder / "atmosphere/contents" / TITLE
    app = folder / "switch/NX-PortBridge"
    title.mkdir(parents=True, exist_ok=True)
    app.mkdir(parents=True, exist_ok=True)
    inspect_nro(BUILD / "NX-PortBridge.nro")
    check_sysmodule(BUILD / "exefs.nsp")
    pair()
    shutil.copyfile(BUILD / "exefs.nsp", title / "exefs.nsp")
    shutil.copyfile(BUILD / "NX-PortBridge.nro", app / "NX-PortBridge.nro")
    shutil.copyfile(KEY, app / "pair.bin")
    return folder


def install():
    with tempfile.TemporaryDirectory(prefix="pb-install-") as temp:
        checked = mtp("install", stage(temp)).splitlines()
        if len(checked) != 3:
            raise RuntimeError("Readback of three files required")
        return {"verification": "SD_READBACK", "files": checked, "service_sha256": sha(BUILD / "exefs.nsp"),
                "launcher_sha256": sha(BUILD / "NX-PortBridge.nro")}


def diagnostics():
    with tempfile.TemporaryDirectory(prefix="pb-dbi-") as temp:
        mtp("diagnostics", temp)
        return {p.name: p.read_text(errors="replace") for p in Path(temp).iterdir() if p.is_file()}


@contextlib.contextmanager
def lock(wait=True, name="usb.lock"):
    LOCAL.mkdir(exist_ok=True)
    with (LOCAL / name).open("a+b") as f:
        f.seek(0)
        if os.name == "nt":
            import msvcrt
            msvcrt.locking(f.fileno(), msvcrt.LK_LOCK if wait else msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


def state():
    with tempfile.TemporaryDirectory(prefix="pb-status-") as t:
        return unpack_state(Path(mtp("state", t)).read_bytes(), KEY.read_bytes())


def command(op, project="default", path="", source=None, arg=0, tx=None):
    with lock(), tempfile.TemporaryDirectory(prefix="pb-send-") as t:
        before = state()
        if op == "screen" and arg and before.get("version") == "0.1.0":
            raise RuntimeError("Update NX-PortBridge first. Legacy screen-off can leave the display black.")
        if op == "run" and not before["launcher"]:
            raise RuntimeError("USB active, foreground launcher unavailable. Open NX-PortBridge in Application Mode.")
        key = KEY.read_bytes()
        job = make_job(t, key, before["nonce"], op, project, path, source, arg, tx)
        try:
            after = unpack_state(Path(mtp("send", job)).read_bytes(), key)
        except (RuntimeError, subprocess.TimeoutExpired, OSError) as exc:
            if op == "stop" and mtp("detect") == "offline":
                return {"result": "USB disconnected after stop, final acknowledgement unavailable"}
            try:
                after = state()
            except Exception:
                raise RuntimeError(f"Unknown delivery for {job.stem}. Check status before retrying.") from exc
        if after["ack"] != job.stem or after["nonce"] == before["nonce"]:
            raise RuntimeError(f"Missing authenticated acknowledgement for {job.stem}")
        if after["result"] == "not_found":
            raise FileNotFoundError(path)
        if after["result"] != "ok":
            raise RuntimeError(f"{op}: {after['result']}")
        if op in ("get", "list"):
            data = check_chunk(Path(mtp("data", t)).read_bytes(), after)
            return data, after["size"]
        return after


def read_remote(project, path, limit=32 << 20):
    data = bytearray()
    while True:
        chunk, length = command("get", project, path, arg=len(data))
        if length > limit:
            raise ValueError(f"{path} exceeds {limit} bytes")
        data.extend(chunk)
        if len(data) >= length:
            return bytes(data)
        if len(chunk) != CHUNK:
            raise ValueError("Short read")


def collect(project, run, live=False):
    if not ID.fullmatch(run):
        raise ValueError("Invalid run id")
    dest = REPORTS / run
    dest.mkdir(parents=True, exist_ok=True)
    stored = {}
    files = ("stdout.log", "stderr.log", "metrics.tsv", "frame.ppm", "exit.txt")
    for name in files:
        try:
            data = read_remote(project, f"runs/{run}/{name}")
        except FileNotFoundError:
            continue
        (dest / name).write_bytes(data)
        stored[name] = len(data)
    if not stored and not live:
        raise RuntimeError(f"No report for {run}. Check the launcher and the linked test library.")
    return {"run": run, "files": stored, "directory": str(dest)}


def run_test(project, source, seconds=0, events=(), wait=0):
    tx = secrets.token_hex(16)
    dest = REPORTS / tx
    dest.mkdir(parents=True)
    spec = {"project": project, "run": tx, "nro": inspect_nro(source), "plan": plan(seconds, events)}
    (dest / "request.json").write_text(json.dumps(spec, indent=2), encoding="utf-8")
    info = command("run", project, spec["plan"], source, tx=tx)
    if not wait:
        return info
    deadline = time.monotonic() + wait
    interrupted_since = None
    while time.monotonic() < deadline:
        if info["run"] != tx:
            raise RuntimeError(f"Run changed. Recover {tx} with collect.")
        # A fast WPD read can land between the launcher's queue rename and
        # publication of its owner PID. Recheck a transient interruption.
        if info["phase"] != "interrupted":
            interrupted_since = None
        elif interrupted_since is None:
            interrupted_since = time.monotonic()
        transient = interrupted_since is not None and time.monotonic() - interrupted_since < 2
        if not transient and info["phase"] not in ("queued", "running", "idle"):
            # The test publishes its exit just before hbloader starts the launcher.
            # Wait for the next ready signal before offering a second job.
            if not info["launcher"] and info["phase"] not in ("interrupted", "launch_error"):
                until = min(deadline, time.monotonic() + 12)
                while time.monotonic() < until and not info["launcher"]:
                    time.sleep(0.5)
                    info = state()
                    if info["run"] != tx:
                        raise RuntimeError(f"Run changed. Recover {tx} with collect.")
            result = collect(project, tx, live=True)
            result.update(phase=info["phase"], launcher=info["launcher"], sleep_rc=info["sleep_rc"])
            (dest / "result.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
            return result
        time.sleep(1)
        try:
            info = state()
        except (RuntimeError, OSError, subprocess.TimeoutExpired):
            continue
    raise TimeoutError(f"Wait expired for {tx}. USB service and test were not stopped.")
