"""Read-only, run-scoped Windows observer. Never start, cancel or replay a test."""
import json
import os
import subprocess
import sys
import time

from . import diagnostics, reports, transport as usb
from .protocol import ID, PROJECT


def launch(project, run):
    try:
        worker = subprocess.Popen([sys.executable, "-m", "portbridge.observer", project, run],
            cwd=usb.ROOT, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            close_fds=True, creationflags=subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP)
        return {"pid": worker.pid, "run": run}
    except OSError as exc:
        # The NRO was already accepted. Never turn a local helper error into a retry.
        return {"started": False, "error": str(exc)}


def decision(info, project, run, previous, captured):
    if (info["project"], info["run"]) != (project, run):
        return "changed"
    phase = info["phase"]
    if phase in ("0", "stopped") and not info.get("failure_saved"):
        return "done"
    if phase in ("running", "queued", "idle"):
        return "snapshot" if info.get("failure_saved") and not captured else "wait"
    if phase == "interrupted" and previous != "interrupted":
        return "wait"
    return "collect"


def observe(project, run):
    if not PROJECT.fullmatch(project) or not ID.fullmatch(run):
        raise ValueError("Invalid run")
    request = reports.artifact(run, "request.json")
    spec = json.loads(request.read_text(encoding="utf-8"))
    if (spec.get("project"), spec.get("run")) != (project, run):
        raise ValueError("Request mismatch")
    with usb.lock(wait=False, name=f"observe-{run}.lock"):
        previous = None
        captured = False
        last_seen = time.monotonic()
        failures = 0
        incomplete = 0
        while True:
            time.sleep(4)
            try:
                with usb.lock(wait=False):
                    info = usb.state()
                last_seen = time.monotonic()
                action = decision(info, project, run, previous, captured)
                previous = info["phase"]
                if action == "done":
                    return
                if action == "wait":
                    failures = 0
                    continue
                # A fast next launch may have started before this sample. Read
                # only the original run's own files, never act on the new game.
                failure = reports.artifact(run, "failure.txt")
                needs_failure = action != "changed" and info.get("failure_saved")
                if (reports.artifact(run, "result.json").exists() and reports.artifact(run, "diagnostics.json").exists()
                        and (not needs_failure or (failure.is_file() and failure.stat().st_size))):
                    return
                result = usb.collect(project, run, live=True)
                if needs_failure and not result["files"].get("failure.txt") and incomplete < 3:
                    incomplete += 1
                    continue
                incomplete = 0
                if action == "changed":
                    phase = "unknown"
                    if "exit.txt" in result["files"]:
                        phase = reports.artifact(run, "exit.txt").read_text(encoding="ascii").strip()
                    if phase in ("0", "stopped") and not result["files"].get("failure.txt"):
                        return
                else:
                    phase = info["phase"]
                diagnostics.record(run, "recovery", phase=phase, project=project, reason="auto_collect")
                if action == "collect":
                    result.update(phase=phase, launcher=info["launcher"], sleep_rc=info["sleep_rc"])
                    usb.save_result(run, result, background=True)
                diagnostics.bundle(run)
                if action != "snapshot":
                    return
                captured = True
            except PermissionError:
                # A large upload can hold usb.lock. Give the foreground client priority.
                continue
            except (OSError, RuntimeError, ValueError, subprocess.SubprocessError):
                failures += 1
                if time.monotonic() - last_seen >= 300 or failures >= 75:
                    return


if __name__ == "__main__" and os.name == "nt":
    observe(*sys.argv[1:])
