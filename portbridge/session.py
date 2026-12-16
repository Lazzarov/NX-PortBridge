"""Recover a single known run without replaying commands."""
import codecs
import json
from pathlib import Path
import re

from . import reports, transport as usb
from .protocol import ID, PROJECT, inspect_nro, plan

LOGS = ("stdout.log", "stderr.log", "metrics.tsv", "game.log", "failure.txt")
STORAGE = ("preview", "pin", "unpin", "delete", "enable", "disable")


def check(project, run):
    if not PROJECT.fullmatch(project) or not ID.fullmatch(run):
        raise ValueError("Invalid project or run ID")
    req = reports.artifact(run, "request.json")
    if req.is_file() and json.loads(req.read_text(encoding="utf-8"))["project"] != project:
        raise ValueError("Project does not own this run")


def storage(action="preview", project="", run="", file=""):
    mode = STORAGE.index(action)
    if action in ("enable", "disable"):
        if project or run or file:
            raise ValueError("The storage policy applies to all projects")
    elif action != "preview" or project or run:
        check(project, run)
    if file and (action == "preview" or not re.fullmatch(
            r"(?:app\.nro|(?:stdout|stderr|game)\.log|metrics\.tsv|(?:stage|failure|latest|args|plan)\.txt|"
            r"(?:sdk|health)\.json|(?:frame|[0-9a-f]{32})\.ppm|frame\.tmp|stop)", file)):
        raise ValueError("Expected one managed test artifact filename")
    result = usb.command("storage", project or "default", run + ("/" + file if file else ""), arg=mode)
    if mode:
        return {**result, "action": action, "target": [project, run, file]}
    data, size = result
    if len(data) != size:
        raise ValueError("Incomplete storage listing")
    rows = []
    for line in data.decode().splitlines():
        p, rid, name, count, reclaim, reason = line.split("\t")
        rows.append(dict(project=p, run=rid, file=None if name == "-" else name,
                         size=int(count), reclaimable=int(reclaim), reason=reason))
    current = usb.state()
    return {k: current[k] for k in ("test_bytes", "storage_limit", "storage_warning", "warning",
            "reclaimable", "auto_clean", "scan_incomplete") if k in current} | {"items": rows}


def tail(project, run, name="stdout.log", offset=0, limit=8192):
    check(project, run)
    if name not in LOGS or not 0 <= offset < 2**32 or not 4 <= limit <= 65536:
        raise ValueError("Invalid log, byte offset or limit (4..65536)")
    path = f"runs/{run}/{name}"
    reset = False
    try:
        data, size = usb.command("get", project, path, arg=offset)
    except FileNotFoundError:
        if not offset:
            raise
        data, size = usb.command("get", project, path)
        offset, reset = 0, True
    block = data[:limit]
    decoder = codecs.getincrementaldecoder("utf-8")("replace")
    text = decoder.decode(block, final=False)
    next_offset = offset + len(block) - len(decoder.getstate()[0])
    return dict(project=project, run=run, name=name, offset=offset, next_offset=next_offset,
                size=size, more=next_offset < size, reset=reset, text=text)


def verify(project, run, nro=None):
    check(project, run)
    if nro:
        expected = inspect_nro(nro)
    else:
        expected = json.loads(reports.artifact(run, "request.json").read_text(encoding="utf-8"))["nro"]
    state = usb.command("hash", project, f"runs/{run}/app.nro")
    actual = {k: state[k] for k in ("size", "sha256", "build_id")}
    return dict(project=project, run=run, expected=expected, device=actual,
                passed=all(expected[k] == v for k, v in actual.items()))


def health_state(phase, now, sample):
    if phase != "running":
        return {"queued": "queued", "interrupted": "interrupted", "stopped": "stopped",
                "0": "exited"}.get(phase, "error")
    if not sample:
        return "running_uninstrumented"
    if now - sample["sample_ms"] > 10000:
        return "heartbeat_stale"
    if not sample["tick_ms"] and not sample["present_ms"]:
        return "loading_or_no_frame_hooks"
    if now - max(sample["tick_ms"], sample["present_ms"]) > 10000:
        return "loop_stalled_or_paused"
    if sample["present_ms"] and now - sample["present_ms"] > 10000:
        return "render_stalled_or_paused"
    return "running"


def health(project, run):
    """Fetch only the current watchdog sample. No large images or logs."""
    check(project, run)
    sample = {}
    try:
        raw = usb.read_remote(project, f"runs/{run}/health.json", limit=1024)
        obj = json.loads(raw)
        sample = {k: int(obj[k]) for k in ("sample_ms", "tick_ms", "present_ms", "frames",
                                          "fps_x100", "used", "peak", "total")}
    except (FileNotFoundError, json.JSONDecodeError, KeyError, TypeError):
        pass
    status = usb.state()
    if (status["project"], status["run"]) != (project, run):
        raise RuntimeError("Run changed. Use resume for an earlier test.")
    return dict(project=project, run=run, phase=status["phase"], health=sample,
                state=health_state(status["phase"], status["uptime_ms"], sample),
                free_sd=status["free"], warning=status.get("warning"))


def resume(project, run):
    check(project, run)
    info = usb.reconnect()
    current = (info["project"], info["run"]) == (project, run)
    collected = usb.collect(project, run, live=True)
    report = reports.report(run)
    phase = report["files"].get("exit.txt", {}).get("tail", "unknown").strip()
    if current:
        info = usb.state()
        current = (info["project"], info["run"]) == (project, run)
        if current:
            phase = info["phase"]
    sample = {}
    if "health.json" in collected["files"]:
        try:
            health = json.loads(report["files"]["health.json"]["tail"])
            sample = {k: int(health[k]) for k in ("sample_ms", "tick_ms", "present_ms", "frames",
                                                  "fps_x100", "used", "peak", "total")}
        except (ValueError, KeyError, TypeError):
            pass
    return dict(current=current, phase=phase, launcher=info["launcher"], health=sample,
                state=health_state(phase, info["uptime_ms"], sample), report=report,
                refreshed=list(collected["files"]), warning=info.get("warning"))


def restart(project, run, nro, seconds=0, args=(), wait=30):
    check(project, run)
    if not 1 <= wait <= 600:
        raise ValueError("Invalid exit timeout")
    plan(seconds, args=args)
    if not inspect_nro(nro)["portbridge_markers"]:
        raise ValueError("Use an SDK build for an autonomous restart")
    with usb.lock(wait=False, name="restart.lock"):
        info = usb.state()
        if (info["project"], info["run"]) != (project, run):
            raise RuntimeError("Run changed. Refusing to restart.")
        if info["phase"] == "running":
            usb.command("cancel", path=run)
        elif info["phase"] == "queued":
            raise RuntimeError("Wait until the queued run has started")
        previous = usb.wait_run(project, run, wait)
        current = usb.state()
        if (not previous["launcher"] or not current["launcher"] or
                (current["project"], current["run"]) != (project, run)):
            raise RuntimeError("Old run collected, launcher not ready or run changed. No new build sent.")
        return {"previous": previous, "next": usb.run_test(project, Path(nro), seconds, args=args)}


def history(project, limit=20):
    if not PROJECT.fullmatch(project) or not 1 <= limit <= 100:
        raise ValueError("Invalid project or history limit")
    rows = []
    for req in usb.REPORTS.glob("*/request.json"):
        if not ID.fullmatch(req.parent.name) or req.stat().st_size > 32768:
            continue
        try:
            data = json.loads(reports.artifact(req.parent.name, "request.json").read_text(encoding="utf-8"))
            if data["project"] == project and data["run"] == req.parent.name:
                rows.append(dict(run=data["run"], nro=data["nro"], created=data.get("created", req.stat().st_mtime)))
        except (OSError, KeyError, ValueError):
            continue
    return sorted(rows, key=lambda x: x["created"], reverse=True)[:limit]
