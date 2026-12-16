"""Read only fixed, bounded outputs from a previous local collection."""
import json
import re
import struct
import zlib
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


def report(run, tail_bytes=4096):
    if not 1 <= tail_bytes <= 16384:
        raise ValueError("tail_bytes must be in 1..16384 per file")
    request = artifact(run, "request.json")
    info = {"run": run, "source": "local_cache", "files": {}}
    if request.is_file() and request.stat().st_size <= 32768:
        spec = json.loads(request.read_text(encoding="utf-8"))
        if spec.get("run") != run:
            raise ValueError("Run ID mismatch in local request")
        info.update(project=spec["project"], nro=spec["nro"])
    for name in ("exit.txt", "metrics.tsv", "stderr.log", "stdout.log"):
        file = artifact(run, name)
        if file.is_file():
            with file.open("rb") as stream:
                size = stream.seek(0, 2)
                stream.seek(max(0, size - tail_bytes))
                data = stream.read(tail_bytes)
            info["files"][name] = {"size": size, "truncated": size > tail_bytes,
                                   "tail": data.decode("utf-8", errors="replace")}
    info["frame_available"] = artifact(run, "frame.ppm").is_file()
    if not request.exists() and not info["files"] and not info["frame_available"]:
        raise FileNotFoundError("Run not cached. Collect this project and run first.")
    return info


def frame_png(run, snapshot=None):
    """Losslessly package the SDK's P6 RGB pixels for MCP clients that accept PNG."""
    if snapshot is not None and not ID.fullmatch(snapshot):
        raise ValueError("Invalid snapshot ID")
    with artifact(run, (snapshot or "frame") + ".ppm").open("rb") as stream:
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
