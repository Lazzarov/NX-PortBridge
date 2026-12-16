"""Development commands shared by the CLI and local MCP clients."""
import os
from pathlib import Path
import shutil
import subprocess
import time
from . import VERSION, DEVICE_VERSION, transfers
from .protocol import PROJECT, sha, validate_path
from .power import guard_status, prevent_pc_sleep
from .toolchain import BUILD, LOCAL, check_launcher, kit_path
from .transport import KEY, REPORTS, collect, command, mtp, run_test, state, lock


def doctor():
    result = {"pc_guard": guard_status(), "host_version": VERSION, "device_build_version": DEVICE_VERSION,
              "connection": mtp("detect") if os.name == "nt" else "Windows MTP required",
              "paired_locally": KEY.is_file(), "build": {}, "powershell": shutil.which("pwsh") or shutil.which("powershell")}
    try:
        sdk = kit_path()
        result["sdk"] = str(sdk)
        result["compiler"] = subprocess.check_output(
            [str(sdk / "devkitA64/bin/aarch64-none-elf-gcc"), "--version"], text=True).splitlines()[0]
    except (OSError, ValueError, subprocess.CalledProcessError) as err:
        result["sdk_error"] = str(err)
    for name in ("probe.nro", "NX-PortBridge.nro", "exefs.nsp", "libportbridge.a"):
        path = BUILD / name
        if path.exists():
            result["build"][name] = sha(path)
    if result["connection"] == "bridge":
        with lock():
            result["switch"] = state()
    return result


def update_device():
    """Migrate only recognized PortBridge releases, then verify the device readback."""
    launcher = BUILD / "NX-PortBridge.nro"
    updater = BUILD / "update-device.nro"
    metadata = check_launcher(launcher)
    digest = sha(launcher)
    service = BUILD / "exefs.nsp"
    service_digest = sha(service)
    binary = updater.read_bytes()
    if launcher.read_bytes() not in binary or service.read_bytes() not in binary:
        raise ValueError("Updater mismatch. Use files from the same release.")
    with lock():
        current = state()
    if not current["launcher"] or current["phase"] in ("running", "queued"):
        raise RuntimeError("Wait for the foreground launcher to be ready and idle.")
    if current["free"] < 8 * 1024**2:
        raise RuntimeError("At least 8 MiB of free SD space required.")
    pending = run_test("launcher_update", updater)
    run = pending["run"]
    # An intentional module restart temporarily removes the WPD device.
    deadline = time.monotonic() + 85
    while time.monotonic() < deadline:
        time.sleep(2)
        try:
            with lock():
                info = state()
        except (RuntimeError, ValueError, OSError, subprocess.SubprocessError):
            continue
        if info["run"] != run:
            raise RuntimeError(f"Run changed. Recover update {run} with collect.")
        if info["phase"] not in ("queued", "running", "idle") and info["launcher"]:
            break
    else:
        raise RuntimeError(f"Reconnect and check update {run} with status and collect.")
    result = collect("launcher_update", run)
    result.update(phase=info["phase"], launcher=info["launcher"], service_version=info["version"])
    folder = Path(result["directory"])
    log = folder / "stdout.log"
    lines = log.read_text(encoding="utf-8").splitlines() if log.exists() else []
    if (result["phase"] != "0" or info["version"] != DEVICE_VERSION or
            f"Verified launcher SHA-256 {digest}" not in lines or
            f"Verified service SHA-256 {service_digest}" not in lines):
        raise RuntimeError(f"Device update unconfirmed. Inspect report {run} before retrying.")
    return {**result, **metadata, "verified_launcher_sha256": digest, "verified_service_sha256": service_digest}


def probe(wait=60):
    response = run_test("selftest", BUILD / "probe.nro", 15, [(2, 6, 1)], wait)
    if not wait:
        return response
    folder = Path(response["directory"])
    results = (folder / "metrics.tsv").read_text().splitlines() if (folder / "metrics.tsv").exists() else []
    values = {row.split("\t")[1]: row.split("\t")[2] for row in results if row.count("\t") == 2}
    response["metrics"] = values
    response["passed"] = (response["phase"] == "0" and response["sleep_rc"] == 0 and
                          values.get("buttons_seen") == "1" and values.get("iterations") == "240" and
                          values.get("sleep_result") == "0" and state()["launcher"])
    return response


def files(project, remote=""):
    data, _ = command("list", project, remote)
    return data.decode("utf-8", errors="replace").splitlines()


def pull(project, remote):
    if not PROJECT.fullmatch(project):
        raise ValueError("Invalid project")
    validate_path(remote)
    target = (REPORTS / "downloads").resolve() / project / remote
    if target.resolve() != target:
        raise ValueError("Invalid download path")
    return transfers.download(project, remote, target)


def push(project, source, remote=None, verify=False):
    source = Path(source).resolve(strict=True)
    if source.is_relative_to(LOCAL.resolve()) or source.name.lower() in ("pair.bin", "prod.keys", "title.keys"):
        raise ValueError("Pairing and system files are not project assets")
    name = validate_path(remote or source.name)
    if source.stat().st_size > transfers.MAX_FILE:
        raise ValueError("Asset exceeds 4 GiB minus 1 byte. Split it into game-supported files.")
    digest = sha(source)
    if source.stat().st_size > transfers.BLOCK_SIZE:
        return transfers.upload(project, source, name, digest, verify)
    result = command("put", project, name, source)
    if verify:
        import hashlib
        check = hashlib.sha256()
        offset = 0
        while True:
            data, length = command("get", project, "data/" + name, arg=offset)
            check.update(data)
            offset += len(data)
            if offset >= length:
                break
            if not data:
                raise ValueError("Short read")
        if check.hexdigest() != digest:
            raise ValueError("Readback mismatch")
    return {"project": project, "path": "data/" + name, "sha256": digest,
            "transaction": result["ack"], "readback": verify}


def batch(project, folder, prefix="", verify=False):
    """Upload a selected asset tree. No remote deletion or implicit mirroring."""
    root = Path(folder).resolve(strict=True)
    if not root.is_dir():
        raise ValueError("Expected an asset folder")
    paths = []
    for p in sorted(root.rglob("*")):
        if p.is_symlink() or not p.resolve().is_relative_to(root):
            raise ValueError("Links are not accepted")
        if p.is_file():
            rel = p.relative_to(root).as_posix()
            remote = validate_path(f"{prefix}/{rel}" if prefix else rel)
            paths.append((p, remote))
    return [sync_file(project, p, name, verify) for p, name in paths]


def sync_file(project, source, remote=None, verify=False):
    source = Path(source).resolve(strict=True)
    name = validate_path(remote or source.name)
    if source.is_relative_to(LOCAL.resolve()) or source.name.lower() in ("pair.bin", "prod.keys", "title.keys"):
        raise ValueError("Pairing and system files are not project assets")
    if source.stat().st_size > transfers.MAX_FILE:
        raise ValueError("Asset exceeds 4 GiB minus 1 byte. Split it into game-supported files.")
    digest = sha(source)
    try:
        info = command("hash", project, "data/" + name)
    except FileNotFoundError:
        info = None
    if info and info["sha256"] == digest and info["size"] == source.stat().st_size:
        return {"project": project, "path": "data/" + name, "sha256": digest, "skipped": True}
    if source.stat().st_size > transfers.BLOCK_SIZE:
        return {**transfers.upload(project, source, name, digest, verify), "skipped": False}
    try:
        return {**push(project, source, name, verify), "skipped": False}
    except (RuntimeError, OSError, subprocess.TimeoutExpired):
        # An acknowledgement can be lost after a successful transfer.
        from .transport import reconnect
        reconnect()
        if command("hash", project, "data/" + name)["sha256"] != digest:
            raise
        return {"project": project, "path": "data/" + name, "sha256": digest, "reconciled": True, "skipped": False}


def watch():
    """Power request lives only as long as this process. No changes to the power plan."""
    LOCAL.mkdir(exist_ok=True)
    stop = LOCAL / "stop-watch"
    stop.unlink(missing_ok=True)
    print("NX-PortBridge | PC awake | Ctrl+C or 'watch-stop' to release", flush=True)
    with prevent_pc_sleep():
        previous = None
        while not stop.exists():
            try:
                with lock(wait=False):
                    link = mtp("detect")
                    if link == "bridge":
                        current = state()
                        link = (link, current["launcher"], current["phase"], current["run"], current["sleep_rc"])
            except (OSError, RuntimeError, ValueError, subprocess.TimeoutExpired) as exc:
                link = str(exc)
            if link != previous:
                print(time.strftime("%H:%M:%S"), link, flush=True)
                previous = link
            for _ in range(50):
                if stop.exists():
                    break
                time.sleep(.2)


def stop_watch():
    LOCAL.mkdir(exist_ok=True)
    (LOCAL / "stop-watch").touch()
    return {"watch": "stop requested"}
