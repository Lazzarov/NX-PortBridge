"""Read only fixed, bounded outputs from a previous local collection."""
import json
import re
import struct
import zlib
import hashlib
from pathlib import Path
import tempfile
import time
from .protocol import ID
from .transport import REPORTS


def artifact(run, name):
    if not ID.fullmatch(run):
        raise ValueError("Expected a 32-character lowercase hex run ID")
    root = REPORTS.resolve()
    folder = root / run
    file = folder / name
    if folder.resolve() != folder or file.resolve() != file:
        raise ValueError("Report links are not supported")
    return file


def publish(path, data):
    """Replace a complete file in one operation, including across client processes."""
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as tmp:
        temp = Path(tmp.name)
    try:
        temp.write_bytes(data)
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)


def report(run, tail_bytes=4096):
    if not 1 <= tail_bytes <= 16384:
        raise ValueError("tail_bytes must be in 1..16384 per file")
    request = artifact(run, "request.json")
    info = {"run": run, "source": "local_cache", "files": {}}
    partial = artifact(run, "partial.json")
    if partial.is_file() and partial.stat().st_size <= 4096:
        info["tails_only"] = json.loads(partial.read_text(encoding="utf-8"))
    if request.is_file() and request.stat().st_size <= 32768:
        spec = json.loads(request.read_text(encoding="utf-8"))
        if spec.get("run") != run:
            raise ValueError("Run ID mismatch in local request")
        info.update(project=spec["project"], nro=spec["nro"])
    for name in ("exit.txt", "metrics.tsv", "stderr.log", "stdout.log", "game.log", "failure.txt",
                 "stage.txt", "health.json"):
        file = artifact(run, name)
        if file.is_file():
            with file.open("rb") as stream:
                size = stream.seek(0, 2)
                stream.seek(max(0, size - tail_bytes))
                data = stream.read(tail_bytes)
            info["files"][name] = {"size": size, "truncated": size > tail_bytes,
                                   "tail": data.decode("utf-8", errors="replace")}
    latest = latest_frame(run)
    info["frame_available"] = artifact(run, latest["snapshot"] + ".ppm").is_file()
    if info["frame_available"]:
        info["frame"] = latest
    if not request.exists() and not info["files"] and not info["frame_available"]:
        raise FileNotFoundError("Run not cached. Collect this project and run first.")
    return info


def latest_frame(run):
    path = artifact(run, "frame.json")
    if path.is_file() and path.stat().st_size <= 1024:
        data = json.loads(path.read_text(encoding="utf-8"))
        tag = data["snapshot"]
        if tag == "frame" or ID.fullmatch(tag):
            return data
        raise ValueError("Invalid cached frame ID")
    return {"snapshot": "frame", "source": "legacy_cache"}


def save_frame(run, token, data, source):
    if token != "frame" and not ID.fullmatch(token):
        raise ValueError("Invalid snapshot ID")
    target = artifact(run, token + ".ppm")
    target.parent.mkdir(parents=True, exist_ok=True)
    png = encode_png(data)
    for ext, raw in ((".ppm", data), (".png", png), (".json", json.dumps({
            "snapshot": token, "received_at": time.time(), "source": source, "size": len(data),
            "sha256": hashlib.sha256(data).hexdigest()}).encode())):
        path = artifact(run, ("frame" if ext == ".json" else token) + ext)
        publish(path, raw)
    return target.with_suffix(".png")


def frame_png(run, snapshot=None):
    """Losslessly package the SDK's P6 RGB pixels for MCP clients that accept PNG."""
    if snapshot is None:
        snapshot = latest_frame(run)["snapshot"]
    if snapshot != "frame" and not ID.fullmatch(snapshot):
        raise ValueError("Invalid snapshot ID")
    with artifact(run, snapshot + ".ppm").open("rb") as stream:
        return encode_png(stream.read(1920*1080*3+129))


def encode_png(raw):
    import io
    with io.BytesIO(raw) as stream:
        if stream.readline(4) != b"P6\n":
            raise ValueError("Expected a PortBridge RGB frame")
        match = re.fullmatch(rb"([0-9]{1,4}) ([0-9]{1,4})\n", stream.readline(16))
        if not match or stream.readline(5) != b"255\n":
            raise ValueError("Invalid frame header")
        w, h = map(int, match.groups())
        if not 1 <= w <= 1920 or not 1 <= h <= 1080:
            raise ValueError("Invalid frame dimensions")
        row = w * 3
        data = stream.read(row * h + 1)
        if len(data) != row * h:
            raise ValueError("Frame incomplete. Collect the run again after capture.")

    def chunk(tag, body):
        return struct.pack(">I", len(body)) + tag + body + struct.pack(">I", zlib.crc32(tag + body))

    pixels = b"".join(b"\0" + data[i:i+row] for i in range(0, len(data), row))
    header = struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header)
            + chunk(b"IDAT", zlib.compress(pixels, 3)) + chunk(b"IEND", b""))
