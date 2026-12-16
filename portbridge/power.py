"""Independent Windows sleep guard. The worker never sends a command to Switch."""
from contextlib import contextmanager, ExitStack
import ctypes
import json
import os
from pathlib import Path
import subprocess
import sys
import time

from .toolchain import LOCAL, ROOT
from .transport import KEY, lock, mtp, state

STATUS = LOCAL / "guard.json"
MODE = LOCAL / "guard.mode"
POLL = 8.0
ABSENCE_GRACE = 90.0


@contextmanager
def prevent_pc_sleep():
    if os.name == "nt":
        set_state = ctypes.windll.kernel32.SetThreadExecutionState
        # ES_CONTINUOUS | ES_SYSTEM_REQUIRED. The monitor may still go dark.
        if not set_state(0x80000001):
            raise OSError("Windows rejected the power request")
    try:
        yield
    finally:
        if os.name == "nt":
            set_state(0x80000000)


def _save(path, value):
    LOCAL.mkdir(exist_ok=True)
    temp = path.with_suffix(f".{os.getpid()}.tmp")
    temp.write_text(value, encoding="utf-8")
    for attempt in range(5):
        try:
            temp.replace(path)
            return
        except PermissionError:
            if attempt == 4:
                raise
            time.sleep(.025)


def _mode():
    try:
        return MODE.read_text(encoding="utf-8").strip()
    except FileNotFoundError:
        return "auto"


def guard_status():
    if os.name != "nt" or not LOCAL.exists():
        return {"running": False, "pc_awake": False}
    try:
        # Windows releases the file lock even after a worker crash. Ignore stale JSON.
        with lock(wait=False, name="guard.lock"):
            return {"running": False, "pc_awake": False}
    except PermissionError:
        try:
            snapshot = json.loads(STATUS.read_text(encoding="utf-8"))
            snapshot["heartbeat_age_s"] = max(0, round(time.time() - snapshot["heartbeat"], 1))
            return snapshot
        except (OSError, KeyError, ValueError):
            return {"running": True, "pc_awake": False, "connection": "starting"}


def _publish(mode, active, link, **extra):
    info = dict(running=True, mode=mode, pc_awake=active, pid=os.getpid(),
                connection=link, heartbeat=time.time(), **extra)
    _save(STATUS, json.dumps(info))


def desired_power(mode, link, previously_active, elapsed):
    # A launcher handoff, a busy USB lock or an exception in a game must not release the guard.
    if mode == "stop":
        return False
    if mode == "hold" or link == "bridge":
        return True
    if link in ("dbi", "offline", "unpaired") and elapsed >= ABSENCE_GRACE:
        return False
    return previously_active


def _worker():
    active = False
    last_seen = 0.0
    verified = False
    link = "starting"
    last_check = 0.0
    sleep_rc = None
    with ExitStack() as power:
        while (mode := _mode()) != "stop":
            if time.monotonic() >= last_check:
                try:
                    with lock(wait=False):
                        link = mtp("detect") if KEY.is_file() else "unpaired"
                        if link != "bridge":
                            verified = False
                        elif not verified:
                            sleep_rc = state()["sleep_rc"]
                            verified = True
                    if link == "bridge":
                        last_seen = time.monotonic()
                except PermissionError:
                    link = "busy"
                except (OSError, ValueError, RuntimeError, KeyError, subprocess.SubprocessError):
                    verified = False
                    link = "retry"
                last_check = time.monotonic() + POLL
            needed = desired_power(mode, link, active, time.monotonic() - last_seen)
            if needed and not active:
                power.enter_context(prevent_pc_sleep())
                active = True
            elif not needed and active:
                power.close()
                active = False
            _publish(mode, active, link, paired_seen=verified, sleep_rc=sleep_rc if verified else None)
            for _ in range(8):
                if _mode() != mode:
                    break
                time.sleep(.25)


def guard(action="status"):
    if action == "status":
        return guard_status()
    if action not in ("auto", "start", "stop", "ensure"):
        raise ValueError("Invalid power guard action")
    if os.name != "nt":
        return {"running": False, "pc_awake": False, "reason": "Windows only"}
    if action == "ensure" and (not KEY.is_file() or os.getenv("NX_PORTBRIDGE_NO_GUARD") == "1"):
        return guard_status()
    current = guard_status()
    if current["running"] and action == "ensure":
        return current
    mode = {"start": "hold", "ensure": "auto"}.get(action, action)
    _save(MODE, mode)
    worker = None
    if mode != "stop" and not current["running"]:
        # Detach all three streams so a stdio client may exit without closing the guard.
        worker = subprocess.Popen(
            [sys.executable, "-m", "portbridge.power"], cwd=ROOT, stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, close_fds=True,
            creationflags=subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP,
        )
    for _ in range(60):
        current = guard_status()
        if mode == "stop" and not current["running"]:
            return current
        if mode != "stop" and current.get("mode") == mode:
            if mode != "hold" or current["pc_awake"]:
                return current
        if worker and worker.poll() is not None and not current["running"]:
            raise RuntimeError(f"Power guard exited with code {worker.returncode}")
        time.sleep(.1)
    if mode == "stop":
        return {**current, "stop_requested": True}
    raise RuntimeError("Power guard did not become ready. Check guard status.")


if __name__ == "__main__":
    try:
        with lock(wait=False, name="guard.lock"):
            STATUS.unlink(missing_ok=True)
            _worker()
    except PermissionError:
        # Another process already owns this installation's guard.
        sys.exit(0)
