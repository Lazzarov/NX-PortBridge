"""Bounded transfers. Never expose a partial file under the destination name."""
import hashlib
from pathlib import Path
import subprocess
import tempfile

from . import transport as usb
from .protocol import CHUNK, PROJECT, sha, validate_path

BLOCK_SIZE = 16 << 20
MAX_FILE = (1 << 32) - 1
RETRIES = 3


def _validate(project, name, size):
    if not PROJECT.fullmatch(project):
        raise ValueError("Invalid project")
    validate_path(name)
    if not 0 <= size <= MAX_FILE:
        raise ValueError("Asset exceeds 4 GiB minus 1 byte. Split it into game-supported files.")


def _prefix(stream, size):
    stream.seek(0)
    h = hashlib.sha256()
    while size:
        data = stream.read(min(size, CHUNK))
        if not data:
            raise ValueError("Source truncated during upload")
        h.update(data)
        size -= len(data)
    return h.hexdigest()


def upload(project, source, name, digest, verify=False):
    """Resume using authenticated SD size and prefix SHA, even across host restarts."""
    source = Path(source)
    initial = source.stat()
    total = initial.st_size
    _validate(project, name, total)
    validate_path("data/" + name)
    if not total or not 1 <= BLOCK_SIZE <= 16 << 20:
        raise ValueError("Invalid transfer size")

    def request(mode, offset, part=None):
        spec = f"{digest}\n{total}\n{offset}\n{name}"
        return usb.command("transfer", project, spec, part, arg=mode)

    uploaded = 0
    resumed = 0
    committed = False
    with usb.lock(wait=False, name="asset-upload.lock"), source.open("rb") as stream, \
            tempfile.TemporaryDirectory(prefix="pb-block-") as work:
        part = Path(work) / "block"
        for attempt in range(RETRIES + 1):
            try:
                # If only the final reply went missing, do not publish or back up twice.
                if committed:
                    try:
                        result = usb.command("hash", project, "data/" + name)
                    except FileNotFoundError:
                        pass
                    else:
                        if result["size"] == total and result["sha256"] == digest:
                            return dict(project=project, path="data/" + name, size=total, sha256=digest,
                                        reconciled=True, readback=True, resumed_bytes=resumed,
                                        uploaded_bytes=uploaded)
                    committed = False
                status = request(0, 0)
                offset = status["size"]
                if not 0 <= offset <= MAX_FILE:
                    raise ValueError("Invalid SD transfer position")
                if offset > total or (offset and _prefix(stream, offset) != status["sha256"]):
                    status = request(3, offset)
                    if status["size"] != 0:
                        raise ValueError("Could not reset stale staging file")
                    offset = 0
                resumed = max(resumed, offset)
                remaining = total - offset
                # MTP incoming.bin temporarily coexists with the staged copy.
                if remaining + min(BLOCK_SIZE, remaining) + CHUNK > status["free"]:
                    raise OSError("Insufficient SD space for staged file and transfer buffer")
                stream.seek(offset)
                while offset < total:
                    n = min(total - offset, BLOCK_SIZE)
                    data = stream.read(n)
                    if len(data) != n:
                        raise ValueError("Source truncated during upload")
                    part.write_bytes(data)
                    uploaded += n
                    reply = request(1, offset, part)
                    if reply["size"] != offset + n:
                        raise ValueError("Wrong SD position after block")
                    offset += n
                now = source.stat()
                if (now.st_size, now.st_mtime_ns) != (initial.st_size, initial.st_mtime_ns):
                    raise ValueError("Source changed during upload. Re-run put or sync.")
                committed = True
                result = request(2, total)
                if result["size"] != total or result["sha256"] != digest:
                    raise ValueError("Published file digest mismatch")
                if verify:
                    check = usb.command("hash", project, "data/" + name)
                    if check["size"] != total or check["sha256"] != digest:
                        raise ValueError("SD readback mismatch")
                return dict(project=project, path="data/" + name, transaction=result["ack"], sha256=digest,
                            size=total, readback=verify, resumed_bytes=resumed, uploaded_bytes=uploaded)
            except (RuntimeError, OSError, subprocess.TimeoutExpired) as exc:
                if (attempt == RETRIES or str(exc).startswith(("transfer:", "Update the paired",
                                                              "Insufficient SD space"))):
                    raise
                # Every retry starts with a fresh query. Never replay a block blindly.
                usb.reconnect()


def download(project, remote, target):
    """Stream signed 1 MiB reads to a private cache, checking the final SD digest."""
    _validate(project, remote, 0)
    with usb.lock(wait=False, name="asset-download.lock"):
        info = usb.command("hash", project, remote)
        total, digest = info["size"], info["sha256"]
        _validate(project, remote, total)
        if target.is_file() and target.stat().st_size == total and sha(target) == digest:
            return dict(file=str(target), size=total, sha256=digest, skipped=True)
        target.parent.mkdir(parents=True, exist_ok=True)
        # A leading dot is forbidden in remote paths, keeping scratch space private.
        key = hashlib.sha256(f"{project}\n{remote}\n{digest}".encode()).hexdigest()
        part = target.parent / ".portbridge-parts" / (key + ".part")
        if part.resolve() != part:
            raise ValueError("Download staging links are not supported")
        part.parent.mkdir(exist_ok=True)
        offset = part.stat().st_size if part.exists() else 0
        if offset > total:
            part.unlink()
            offset = 0
        resumed = offset
        with part.open("ab") as out:
            while offset < total:
                block, length = usb.command("get", project, remote, arg=offset)
                if length != total or len(block) != min(CHUNK, total - offset):
                    raise ValueError("Remote file changed or short read. Retry the download.")
                if out.write(block) != len(block):
                    raise OSError("Short write to download cache")
                offset += len(block)
        if sha(part) != digest:
            part.unlink()
            raise ValueError("Download digest mismatch. Original file retained. Retry the download.")
        part.replace(target)
        return dict(file=str(target), size=total, sha256=digest, skipped=False, resumed_bytes=resumed)
