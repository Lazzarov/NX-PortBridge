"""Build in an ASCII staging directory, including on Windows with Cyrillic paths."""
import concurrent.futures
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import zipfile

from . import VERSION
from .protocol import inspect_nro

ROOT = Path(__file__).resolve().parents[1]
LOCAL = ROOT / ".local"
BUILD = ROOT / "build"
REV = "2016ad0db0d419840df7ea025c1fae4aa83f55ff"
ORIGIN = "https://github.com/retronx-team/mtp-server-nx.git"


def kit_path():
    options = [os.getenv("DEVKITPRO")]
    if (LOCAL / "sdk.txt").is_file():
        options.append((LOCAL / "sdk.txt").read_text(encoding="utf-8-sig").strip())
    options.extend(["C:/devkitPro", "/opt/devkitpro"])
    for value in options:
        if value and (Path(value) / "libnx/switch.specs").is_file():
            return Path(value).resolve()
    raise ValueError("Set DEVKITPRO to an SDK with devkitA64, libnx and switch-tools")


def sources(stage):
    upstream = LOCAL / "mtp"
    LOCAL.mkdir(exist_ok=True)
    if not upstream.exists():
        subprocess.run(["git", "clone", "--quiet", ORIGIN, str(upstream)], check=True)
    archive = stage / "source.zip"
    subprocess.run(["git", "-C", str(upstream), "archive", "--format=zip", "-o",
                    str(archive), REV, "include", "source", "LICENSE"], check=True)
    with zipfile.ZipFile(archive) as z:
        z.extractall(stage)
    with open(ROOT / "device/mtp.patch", "rb") as patch:
        subprocess.run(["git", "apply", "--whitespace=nowarn", "-"], cwd=stage, stdin=patch, check=True)
    for f in (ROOT / "device").iterdir():
        if f.suffix in {".cpp", ".h", ".c"}:
            shutil.copyfile(f, stage / f.name)


def build():
    sdk = kit_path()
    env = dict(os.environ, DEVKITPRO=sdk.as_posix())
    env["PATH"] = os.pathsep.join([str(sdk / "devkitA64/bin"), str(sdk / "tools/bin"), env["PATH"]])
    prefix = sdk / "devkitA64/bin/aarch64-none-elf-"
    flags = ["-D__SWITCH__", "-DWANT_APPLET", "-O2", "-fPIE", "-ffunction-sections",
             "-fdata-sections", "-march=armv8-a+crc+crypto", "-mtune=cortex-a57", "-mtp=soft",
             "-Iinclude", "-isystem", str(sdk / "libnx/include"), '-DPB_VERSION="' + VERSION + '"']
    BUILD.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="pb-") as work:
        stage = Path(work)
        sources(stage)

        def run(*cmd):
            result = subprocess.run([str(s) for s in cmd], cwd=stage, env=env, capture_output=True)
            if result.returncode:
                raise RuntimeError(result.stderr.decode(errors="replace")[-6000:] or str(cmd[:2]))

        def compile_one(src):
            cpp = src.endswith(".cpp")
            options = ["-std=gnu++17", "-fno-rtti"] if cpp else ["-std=gnu17"]
            if not src.startswith("source/"):
                options.extend(["-Wall", "-Wextra", "-Werror", "-Wno-unused-parameter",
                                "-Wno-sign-compare", "-Wno-unused-variable", "-Wno-missing-field-initializers"])
            run(str(prefix) + ("g++" if cpp else "gcc"), *options, *flags, "-c", src, "-o", Path(src).stem + ".o")

        units = sorted(s.relative_to(stage).as_posix() for s in (stage / "source").glob("*.cpp")
                       if s.stem not in ("main", "nxlink", "USBSerialInterface")) + ["source/usb.c"]
        with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
            list(pool.map(compile_one, [*units, "bridge.cpp", "launcher.c", "probe.c", "portbridge.c"]))
        run(str(prefix) + "ar", "rcs", "libportbridge.a", "portbridge.o")
        (stage / "exefs").mkdir()
        run(str(prefix) + "g++", *flags, "-specs=" + (sdk / "libnx/switch.specs").as_posix(),
            "bridge.o", *(Path(s).stem + ".o" for s in units), "-L" + str(sdk / "libnx/lib"),
            "-lnx", "-o", "service.elf")
        shutil.copyfile(ROOT / "device/service.json", stage / "service.json")
        run(sdk / "tools/bin/npdmtool", "service.json", "exefs/main.npdm")
        run(sdk / "tools/bin/elf2nso", "service.elf", "exefs/main")
        run(sdk / "tools/bin/build_pfs0", "exefs", "exefs.nsp")
        if (stage / "exefs.nsp").read_bytes()[:4] != b"PFS0":
            raise ValueError("Invalid sysmodule")
        for name, title, obj in [
            ("NX-PortBridge", "NX-PortBridge", ["launcher.o"]),
            ("probe", "PortBridge USB Test", ["probe.o", "-Wl,--wrap=main", "libportbridge.a"])
        ]:
            run(str(prefix) + "g++", *flags, "-specs=" + (sdk / "libnx/switch.specs").as_posix(),
                *obj, "-L" + str(sdk / "libnx/lib"), "-lnx", "-o", name + ".elf")
            run(sdk / "tools/bin/nacptool", "--create", title, "NX-PortBridge", VERSION, name + ".nacp")
            run(sdk / "tools/bin/elf2nro", name + ".elf", name + ".nro", "--nacp=" + name + ".nacp",
                "--icon=" + str(sdk / "libnx/default_icon.jpg"))
            inspect_nro(stage / (name + ".nro"))
        for f in ["NX-PortBridge.nro", "probe.nro", "NX-PortBridge.elf", "probe.elf",
                  "libportbridge.a", "portbridge.h", "exefs.nsp", "service.elf"]:
            shutil.copyfile(stage / f, BUILD / f)
    result = {n: inspect_nro(BUILD / n) for n in ("NX-PortBridge.nro", "probe.nro")}
    (BUILD / "identity.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
    return result
