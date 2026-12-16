"""Wire format shared with device/bridge.cpp. All integers are little endian."""
import hashlib
import hmac
import json
from pathlib import Path
import re
import secrets
import struct

HEADER = struct.Struct("<8s16s16sII32sIQ")
OPS = {"run": 1, "put": 2, "get": 3, "list": 4, "cancel": 5, "screen": 6, "stop": 7, "ping": 8,
       "hash": 9, "storage": 10, "transfer": 11}
CHUNK = 1 << 20
MAX_JOB = 512 << 20
ID = re.compile(r"[0-9a-f]{32}")
PROJECT = re.compile(r"[a-z0-9_-]{1,31}")


def sha(path):
    with open(path, "rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def inspect_nro(path):
    path = Path(path)
    size = path.stat().st_size
    with path.open("rb") as f:
        head = f.read(128)
    if len(head) != 128 or head[16:20] != b"NRO0":
        raise ValueError(f"{path.name} is not an NRO")
    length = struct.unpack_from("<I", head, 24)[0]
    segments = struct.unpack_from("<6I", head, 32)
    end = 0
    for start, count in zip(segments[::2], segments[1::2]):
        if start < end or not count or start + count > length or start % 4096:
            raise ValueError("Invalid NRO segment")
        end = start + count
    if length > size or length % 4096 or segments[0] != 0:
        raise ValueError("Invalid NRO length")
    # Only inspect the NRO read-only data segment, not a trailing asset or RomFS.
    signatures = {b"--portbridge\0", b"sdmc:/switch/NX-PortBridge/NX-PortBridge.nro\0",
                  b"sleep_result\0", b"input_events\0"}
    with path.open("rb") as f:
        f.seek(segments[2])
        remaining = segments[3]
        tail = b""
        while signatures and remaining:
            part = f.read(min(remaining, CHUNK))
            if not part:
                raise ValueError("NRO changed during inspection")
            remaining -= len(part)
            data = tail + part
            signatures = {sig for sig in signatures if sig not in data}
            tail = data[-64:]
    return dict(file=path.name, size=size, sha256=sha(path), build_id=head[64:96].hex(),
                portbridge_markers=not signatures)


def validate_path(path):
    if (len(path.encode()) > 200 or re.search(r'[\x00-\x1f:\\*?"<>|]', path) or
            any(not p or p[0] in " ." or p[-1] in " ." or len(p.encode()) > 96 for p in path.split("/"))):
        raise ValueError("Expected a relative project path without . or .. components")
    return path


def plan(seconds=0, events=(), args=(), stall_seconds=None):
    if not 0 <= seconds <= 86400 or len(events) > 128:
        raise ValueError("Invalid test budget or event count")
    rows = [str(int(seconds * 1000))]
    for start, end, mask in events:
        if not (0 <= start < end < 2**32 and 0 <= mask < 2**64):
            raise ValueError("Invalid input interval")
        rows.append(f"{start} {end} {mask:x}")
    if not isinstance(args, (tuple, list)) or len(args) > 32 or any(
            not isinstance(a, str) or not a or re.search(r"[\n\r\x00]", a) for a in args):
        raise ValueError("Supply up to 32 non-empty, single-line arguments")
    if stall_seconds is not None:
        if type(stall_seconds) is not int or (stall_seconds != 0 and not 5 <= stall_seconds <= 86400):
            raise ValueError("Stall timeout must be 0 (off) or 5..86400 seconds")
        rows.append(f"--watchdog {stall_seconds * 1000}")
    if args:
        rows.extend(["--args", *args])
    text = "\n".join(rows) + "\n"
    if len(text.encode()) > 4096:
        raise ValueError("Plan exceeds 4096 bytes")
    return text


def make_job(folder, key, nonce, op, project="default", path="", source=None, arg=0, tx=None):
    if len(key) != 32 or not ID.fullmatch(nonce) or not PROJECT.fullmatch(project):
        raise ValueError("Invalid pairing, nonce or project")
    if op in ("put", "get", "hash") or (op in ("list", "storage") and path):
        validate_path(path)
    if op == "cancel" and not ID.fullmatch(path):
        raise ValueError("Expected a run id")
    if op == "run":
        inspect_nro(source)
    if (op in ("run", "put") or (op == "transfer" and arg == 1)) != (source is not None):
        raise ValueError("Incorrect payload type")
    data = path.encode()
    size = Path(source).stat().st_size if source is not None else 0
    if len(data) > 4096 or len(data) + size + HEADER.size + 32 > MAX_JOB or not 0 <= arg < 2**32:
        raise ValueError("Request exceeds protocol limits")
    tx = tx or secrets.token_hex(16)
    if not ID.fullmatch(tx):
        raise ValueError("Invalid transaction id")
    header = HEADER.pack(b"NXBR0001", bytes.fromhex(nonce), bytes.fromhex(tx),
                         OPS[op], arg, project.encode(), len(data), size)
    file = Path(folder) / (tx + ".bin")
    mac = hmac.new(key, header + data, "sha256")
    with file.open("xb") as out:
        out.write(header + data)
        if source is not None:
            with open(source, "rb") as f:
                while chunk := f.read(CHUNK):
                    out.write(chunk)
                    mac.update(chunk)
        if out.tell() != len(header) + len(data) + size:
            raise ValueError("Source changed during packaging")
        out.write(mac.digest())
    return file


def unpack_state(raw, key):
    if len(raw) != 1024 or len(key) != 32 or not hmac.compare_digest(
            hmac.digest(key, raw[:992], "sha256"), raw[992:]):
        raise ValueError("Unverified USB state. Check pairing or reconnect the cable.")
    obj = json.loads(raw[:992].rstrip(b"\0"))
    if not ID.fullmatch(obj["nonce"]) or not 0 <= obj["chunk"] <= CHUNK:
        raise ValueError("Malformed status")
    return obj


def check_chunk(raw, state):
    data = raw[:state["chunk"]]
    if len(raw) != CHUNK or hashlib.sha256(data).hexdigest() != state["sha256"]:
        raise ValueError("USB data digest mismatch")
    return data
