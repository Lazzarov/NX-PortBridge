"""Offline, bounded diagnostics for one cached SDK run. Never send or replay input."""
from collections import deque
import hashlib
import json
import math
import re
import time

from . import reports, transport
from .protocol import ID, PROJECT

_HISTORY = 512 * 1024
_METRICS = 512 * 1024
_LOGS = ("stdout.log", "stderr.log", "game.log")
_ACTIONS = {"step", "frame", "run", "cancel", "health", "exit", "recovery", "restart", "watchdog", "wait"}
_SENSORS = {"battery_pct": "battery_pct", "battery_mc": "battery_mc", "soc_mc": "soc_mc",
            "main_cpu_pct_x100": "main_cpu_pct", "gpu_pct_x100": "gpu_pct"}
_HEALTH = ("sample_ms", "tick_ms", "present_ms", "progress_ms", "frames", "fps_x100", "used", "peak", "total",
           "focused", "paused", "watchdog_ms", "stalls", *_SENSORS)
_PRIMARY = ("fps", "frame_ms", "memory_used", "memory_peak", "tps", "elapsed_ms", "stalls", *_SENSORS.values())
_TAG = re.compile(r"[a-z0-9_-]{1,48}")


def _cached(run, name):
    path = reports.artifact(run, name)
    if path.exists() and (not path.is_file() or path.stat().st_nlink != 1):
        raise ValueError("Expected a regular, unlinked report file")
    return path


def _read(run, name, cap, *, tail=False):
    path = _cached(run, name)
    if not path.is_file():
        return b"", False
    with path.open("rb") as stream:
        size = stream.seek(0, 2)
        stream.seek(max(0, size - cap) if tail else 0)
        return stream.read(cap), size > cap


def _json(run, name, cap=4096):
    raw, clipped = _read(run, name, cap)
    if not raw or clipped:
        return {}
    try:
        obj = json.loads(raw)
    except (ValueError, RecursionError):
        return {}
    return obj if isinstance(obj, dict) else {}


def _sample(obj):
    if not isinstance(obj, dict):
        return {}
    return {k: obj[k] for k in _HEALTH if type(obj.get(k)) in (int, bool) and 0 <= obj[k] < 1 << 64}


def _event(action, raw):
    if not isinstance(action, str) or action not in _ACTIONS:
        raise ValueError("Unknown diagnostic action")
    item = {"action": action}
    for field in ("project", "phase", "state", "reason"):
        value = raw.get(field)
        if isinstance(value, str) and (PROJECT if field == "project" else _TAG).fullmatch(value):
            item[field] = value
    if type(raw.get("launcher")) is bool:
        item["launcher"] = raw["launcher"]
    if type(raw.get("seconds")) is int and 0 <= raw["seconds"] <= 86400:
        item["seconds"] = raw["seconds"]
    if health := _sample(raw.get("health")):
        item["health"] = health
    if action in ("step", "frame"):
        token = raw.get("snapshot")
        if not isinstance(token, str) or not ID.fullmatch(token):
            raise ValueError("Missing or invalid step snapshot")
        item["snapshot"] = token
    if action == "step":
        from .interactive import axes, mask_for
        buttons, frames = raw.get("buttons", []), raw.get("frames", 1)
        if (type(frames) is not int or not 1 <= frames <= 600 or not isinstance(buttons, (list, tuple))
                or len(buttons) > 32 or not all(isinstance(s, str) for s in buttons)):
            raise ValueError("Invalid recorded input")
        mask_for(buttons)
        item.update(buttons=[s.upper() for s in buttons], frames=frames)
        for key in ("left", "right", "touch", "to"):
            if raw.get(key) is not None:
                axes(raw[key], key in ("touch", "to"))
                item[key] = list(raw[key])
        if "to" in item and ("touch" not in item or frames < 2):
            raise ValueError("Invalid recorded swipe")
    return item


def record(run, action, **details):
    """Append one known event. Never persist game arguments, paths or raw USB responses."""
    path = _cached(run, "actions.jsonl")
    item = _event(action, details)
    item.update(run=run, at=time.time())
    line = json.dumps(item, allow_nan=False, separators=(",", ":")).encode() + b"\n"
    path.parent.mkdir(parents=True, exist_ok=True)
    with transport.lock(name="diagnostics.lock"):
        if path.exists() and path.stat().st_size + len(line) > _HISTORY:
            tail, _ = _read(run, "actions.jsonl", _HISTORY // 2, tail=True)
            reports.publish(path, tail.partition(b"\n")[2] + line)
        else:
            with path.open("ab") as stream:
                stream.write(line)


def _events(run):
    raw, clipped = _read(run, "actions.jsonl", _HISTORY, tail=True)
    if clipped:
        raw = raw.partition(b"\n")[2]
    for line in raw.splitlines():
        if len(line) > 2048:
            continue
        try:
            row = json.loads(line)
            if not isinstance(row, dict) or row.get("run") != run:
                continue
            item = _event(row.get("action"), row)
            if type(row.get("at")) in (float, int) and 0 <= row["at"] < 1e12:
                item["at"] = row["at"]
            yield item
        except (ValueError, OverflowError, TypeError, RecursionError):
            continue


def steps(run):
    """Return only inputs with a later matching frame, in their original request order."""
    pending = {}
    confirmed = set()
    for event in _events(run):
        token = event.get("snapshot")
        if event["action"] == "step":
            pending.setdefault(token, {k: event[k] for k in ("buttons", "frames", "left", "right", "touch", "to")
                                       if k in event})
        elif event["action"] == "frame" and token in pending:
            confirmed.add(token)
    return [step for token, step in pending.items() if token in confirmed]


def _identity(run):
    request = _json(run, "request.json", 32768)
    if request and request.get("run") != run:
        raise ValueError("Run ID mismatch in local request")
    data = {"run": run}
    if isinstance(request.get("project"), str) and PROJECT.fullmatch(request["project"]):
        data["project"] = request["project"]
    nro = request.get("nro")
    if isinstance(nro, dict):
        data["nro"] = {k: nro[k] for k in ("build_id", "sha256") if isinstance(nro.get(k), str)
                       and re.fullmatch(r"[a-f0-9]{64}", nro[k])}
        if type(nro.get("size")) is int and 0 < nro["size"] < 1 << 63:
            data["nro"]["size"] = nro["size"]
    return data


def _summary(run):
    raw, clipped = _read(run, "metrics.tsv", _METRICS, tail=True)
    series = {}
    if clipped:
        raw = raw.partition(b"\n")[2]
    for line in raw.splitlines():
        row = line.split(b"\t")
        if len(row) != 3 or not row[0].isdigit() or not re.fullmatch(rb"[A-Za-z0-9_.-]{1,64}", row[1]):
            continue
        name = row[1].decode()
        if name not in series and name not in _PRIMARY and len(series) >= 48:
            continue
        try:
            value = float(row[2])
        except ValueError:
            continue
        if value < 0 and (name in _PRIMARY or name in _SENSORS):
            continue
        if math.isfinite(value) and abs(value) <= 1e100:
            series.setdefault(name, []).append(value)
    health = _sample(_json(run, "health.json"))
    fallback = {}
    fields = {"fps_x100": "fps", "used": "memory_used", "peak": "memory_peak", "stalls": "stalls", **_SENSORS}
    for key, name in fields.items():
        if key in health and name not in series and (name != "fps" or health.get("frames", 0) > 0):
            fallback[name] = [health[key] / 100 if key.endswith("_x100") else health[key]]
    metrics = {}
    for name, values in (series | fallback).items():
        metrics[name] = dict(count=len(values), mean=math.fsum(values) / len(values), min=min(values),
                             max=max(values), last=values[-1], source="health.json" if name in fallback else "metrics.tsv")
    partial = _json(run, "partial.json")
    return dict(**_identity(run), metrics=metrics, health=health, metrics_truncated=clipped or "metrics.tsv" in partial)


def _frame(run):
    info = _json(run, "frame.json", 1024)
    token = info.get("snapshot", "frame")
    if not isinstance(token, str) or (token != "frame" and not ID.fullmatch(token)):
        return None
    data, clipped = _read(run, token + ".ppm", 1920 * 1080 * 3 + 128)
    if not data or clipped:
        return None
    digest = hashlib.sha256(data).hexdigest()
    if "sha256" in info and info["sha256"] != digest:
        return None
    try:
        reports.encode_png(data)
    except ValueError:
        return None
    frame = dict(snapshot=token, file=token + ".ppm", size=len(data), sha256=digest)
    if type(info.get("received_at")) in (float, int) and 0 <= info["received_at"] < 1e12:
        frame["received_at"] = info["received_at"]
    return frame


def bundle(run):
    """Publish a compact local report even when the SDK could not finish writing all files."""
    path = _cached(run, "diagnostics.json")
    if not path.parent.is_dir():
        raise FileNotFoundError("Run not cached. Collect this project and run first.")
    data = _summary(run)
    phase = _read(run, "exit.txt", 64)[0].decode("ascii", "replace").strip()
    if not phase:
        result = _json(run, "result.json", 32768)
        if result.get("run") == run:
            phase = result.get("phase")
    if not isinstance(phase, str) or not _TAG.fullmatch(phase):
        phase = "unknown"
    stage = _read(run, "stage.txt", 512)[0].decode("utf-8", "replace").strip()
    failure, clipped = _read(run, "failure.txt", 2048 + 16384 + 2)
    exception, _, stack = failure.decode("utf-8", "replace").replace("\r\n", "\n").partition("\n")
    logs = {}
    partial = _json(run, "partial.json")
    for name in _LOGS:
        if _cached(run, name).is_file():
            raw, cut = _read(run, name, 4096, tail=True)
            logs[name] = dict(tail=raw.decode("utf-8", "replace"), truncated=cut or name in partial)
    data.update(source="local_cache", created=time.time(), phase=phase, stage=stage or None, logs=logs,
                failure=dict(exception=exception.strip(), stack=stack.rstrip(), truncated=clipped) if failure else None,
                frame=_frame(run), actions=list(deque(_events(run), maxlen=32)), file=path.name)
    reports.publish(path, json.dumps(data, ensure_ascii=False, indent=2, allow_nan=False).encode("utf-8"))
    return data


def compare(before, after):
    """Compare the same project's measured values. Never infer a missing reading from a zero."""
    a, b = _summary(before), _summary(after)
    if not a.get("project") or not b.get("project") or a["project"] != b["project"]:
        raise ValueError("Both runs need cached requests for the same project")
    differences = {}
    for name in sorted(a["metrics"].keys() & b["metrics"].keys()):
        baseline, candidate = a["metrics"][name], b["metrics"][name]
        statistic = "max" if name == "memory_peak" else "last" if name in ("stalls", "elapsed_ms") else "mean"
        x, y = baseline[statistic], candidate[statistic]
        pct = (y - x) / abs(x) * 100 if x else None
        differences[name] = dict(statistic=statistic, before=x, after=y, delta=y-x,
                                 percent=pct if pct is not None and math.isfinite(pct) else None)
    return dict(source="local_cache", project=a["project"], before=a, after=b, changes=differences)
