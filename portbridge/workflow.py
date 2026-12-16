"""Build profiles are local programs. Only run profiles you own and have reviewed."""
import json
from pathlib import Path
import subprocess
import sys
import time

from . import actions
from .protocol import PROJECT, inspect_nro, plan
from .toolchain import BUILD, ROOT, kit_path
from .transport import REPORTS, run_test


def load_profile(filename):
    file = Path(filename).resolve(strict=True)
    spec = json.loads(file.read_text(encoding="utf-8-sig"))
    project = spec["project"]
    if not PROJECT.fullmatch(project):
        raise ValueError("Invalid project name")
    root = (file.parent / spec.get("root", ".")).resolve(strict=True)
    nro = (root / spec["nro"]).resolve()
    if not nro.is_relative_to(root) or not root.is_dir():
        raise ValueError("Expected an NRO inside the project")
    for step in spec.get("build", []):
        if not (isinstance(step, list) and step and all(isinstance(s, str) and s for s in step)):
            raise ValueError("Build steps must be nonempty argument arrays")
    plan(spec.get("seconds", 0), spec.get("events", []), spec.get("args", []), spec.get("stall_seconds"))
    return spec, root, nro


def pipeline(filename, build_only=False):
    spec, root, nro = load_profile(filename)
    project = spec["project"]
    folder = REPORTS / "builds" / project / str(time.time_ns())
    folder.mkdir(parents=True)
    log = folder / "build.log"
    with log.open("wb") as stream:
        for step in spec.get("build", []):
            command = [item.replace("{python}", sys.executable).replace("{bridge}", str(ROOT))
                       .replace("{sdk}", str(BUILD)) for item in step]
            rc = subprocess.run(command, cwd=root, stdout=stream, stderr=subprocess.STDOUT,
                                timeout=spec.get("build_timeout", 3600)).returncode
            if rc:
                raise RuntimeError(f"Build failed ({rc}), see {log}")
    info = inspect_nro(nro)
    info["build_log"] = str(log)
    (folder / "identity.json").write_text(json.dumps(info, indent=2), encoding="utf-8")
    if build_only:
        return info
    with actions.prevent_pc_sleep():
        for entry in spec.get("assets", []):
            source = (root / entry["source"]).resolve(strict=True)
            if not source.is_relative_to(root):
                raise ValueError("Asset outside project")
            if source.is_dir():
                actions.batch(project, source, entry.get("remote", ""), entry.get("verify", False))
            else:
                actions.sync_file(project, source, entry.get("remote"), entry.get("verify", False))
        result = run_test(project, nro, spec.get("seconds", 0), spec.get("events", []), spec.get("wait", 120),
                          spec.get("args", []), spec.get("stall_seconds"))
    if "phase" in result and "directory" in result:
        folder = Path(result["directory"])
        log = folder / "stdout.log"
        text = log.read_text(encoding="utf-8", errors="replace") if log.is_file() else ""
        missing = [line for line in spec.get("expect", []) if line not in text]
        result.update(missing=missing, passed=result["phase"] == "0" and not missing)
    return {"build": info, **result}


def symbolize(elf, offsets):
    """Decode module-relative offsets from the user's unstripped ELF."""
    path = Path(elf).resolve(strict=True)
    if path.suffix.lower() != ".elf" or not 1 <= len(offsets) <= 128:
        raise ValueError("Supply the matching ELF and one to 128 module offsets")
    numbers = [int(str(v), 0) for v in offsets]
    if not all(0 <= n < 2**64 for n in numbers):
        raise ValueError("Invalid module offset")
    tool = kit_path() / "devkitA64/bin/aarch64-none-elf-addr2line"
    return subprocess.check_output([str(tool), "-a", "-f", "-C", "-i", "-e", str(path),
                                    *(hex(n) for n in numbers)], timeout=15, text=True, errors="replace")
