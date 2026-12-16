"""Keep Windows awake only for a paired USB session, never change power-plan settings."""
from contextlib import contextmanager, ExitStack
import ctypes
import os
import subprocess
import threading
import time
from .transport import KEY, lock, mtp, state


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


def follow(cancel, verbose=False):
    """Used by the stdio server and interactive watcher. Never sends a device command."""
    if os.name != "nt":
        return
    active = False
    last_seen = 0.0
    previous = None
    with ExitStack() as power:
        while not cancel.is_set():
            try:
                link = "offline"
                if KEY.is_file():
                    with lock(wait=False):
                        link = mtp("detect")
                        if link == "bridge":
                            result = state()
                            link = (link, result["phase"], result["run"], result["panel"])
                            last_seen = time.monotonic()
                            if not active:
                                power.enter_context(prevent_pc_sleep())
                                active = True
                if active and link in ("offline", "dbi") and time.monotonic() - last_seen > 30:
                    power.close()
                    active = False
                if verbose and previous != link:
                    print(time.strftime("%H:%M:%S"), link, "PC guard", active, flush=True)
                previous = link
            except (OSError, RuntimeError, ValueError, subprocess.SubprocessError):
                # The foreground command owns the transport or the device is reconnecting.
                pass
            cancel.wait(12 if active else 8)


def monitor_thread():
    stop = threading.Event()
    thread = threading.Thread(target=follow, args=(stop,), name="PortBridge power", daemon=True)
    thread.start()
    return stop, thread
