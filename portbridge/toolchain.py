"""Build in an ASCII staging directory, including on Windows with Cyrillic paths."""
import concurrent.futures
import json
import os
from pathlib import Path
import shutil
import struct
import hashlib
import subprocess
import tempfile
import zipfile

from . import AUTHOR, DEVICE_VERSION, VERSION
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


def check_sysmodule(path):
    raw = Path(path).read_bytes()
    if raw[:4] != b"PFS0" or len(raw) < 64:
        raise ValueError("Invalid sysmodule container")
    count, strings = struct.unpack_from("<II", raw, 4)
    if count != 2 or not 1 <= strings <= 512:
        raise ValueError("Expected main and main.npdm")
    entries = {}
    for i in range(count):
        offset, length, name = struct.unpack_from("<QQI", raw, 16 + i * 24)
        begin = 64 + strings + offset
        if name >= strings or begin + length > len(raw):
            raise ValueError("Truncated sysmodule")
        filename = raw[64+name:64+strings].split(b"\x00")[0]
        entries[filename] = raw[begin:begin+length]
    meta = entries.get(b"main.npdm", b"")
    if (entries.get(b"main", b"")[:4] != b"NSO0" or meta[:4] != b"META" or
            not all(item in meta for item in (b"usb:ds", b"lbl", b"idle:sys", b"fsp-srv",
                                             struct.pack("<Q", 0x4200000050425247)))):
        raise ValueError("Invalid NSO or module metadata")
    return {"size": len(raw), "sha256": hashlib.sha256(raw).hexdigest()}


def check_launcher(path):
    """Verify the actual hbmenu metadata and image embedded by elf2nro."""
    raw = Path(path).read_bytes()
    offset = struct.unpack_from("<I", raw, 24)[0]
    asset = raw[offset:]
    if len(asset) < 56 or asset[:4] != b"ASET":
        raise ValueError("Missing NRO assets")
    image_at, image_size, nacp_at, nacp_size = struct.unpack_from("<4Q", asset, 8)
    icon = asset[image_at:image_at+image_size]
    nacp = asset[nacp_at:nacp_at+nacp_size]
    if (image_size != len(icon) or icon != (ROOT / "assets/icon.jpg").read_bytes()
            or nacp_size != 0x4000 or len(nacp) != nacp_size):
        raise ValueError("Incorrect launcher icon or NACP")
    def field(start, length):
        return nacp[start:start+length].split(b"\0", 1)[0].decode("utf-8")
    title, author, version = field(0, 512), field(512, 256), field(0x3060, 16)
    if (title, author, version) != ("NX-PortBridge", AUTHOR, VERSION):
        raise ValueError("Wrong launcher title, author or version")
    return dict(title=title, author=author, version=version, icon_sha256=hashlib.sha256(icon).hexdigest())


def build():
    sdk = kit_path()
    env = dict(os.environ, DEVKITPRO=sdk.as_posix())
    env["PATH"] = os.pathsep.join([str(sdk / "devkitA64/bin"), str(sdk / "tools/bin"), env["PATH"]])
    prefix = sdk / "devkitA64/bin/aarch64-none-elf-"
    flags = ["-D__SWITCH__", "-DWANT_APPLET", "-O2", "-fPIE", "-ffunction-sections",
             "-fdata-sections", "-march=armv8-a+crc+crypto", "-mtune=cortex-a57", "-mtp=soft",
             "-Iinclude", "-isystem", str(sdk / "libnx/include"), '-DPB_VERSION="' + DEVICE_VERSION + '"']
    BUILD.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="pb-") as work:
        stage = Path(work)
        sources(stage)
        shutil.copyfile(ROOT / "assets/icon.jpg", stage / "icon.jpg")

        def run(*cmd):
            result = subprocess.run([str(s) for s in cmd], cwd=stage, env=env, capture_output=True)
            if result.returncode:
                raise RuntimeError(result.stderr.decode(errors="replace")[-6000:] or str(cmd[:2]))

        def compile_one(src):
            cpp = src.endswith(".cpp")
            options = ["-std=gnu++17", "-fno-rtti"] if cpp else ["-std=gnu17"]
            if src == "launcher.c":
                options.extend([f'-DPB_LAUNCHER_VERSION="{VERSION}"', f'-DPB_AUTHOR="{AUTHOR}"'])
            if src in ("guard.cpp", "recovery.cpp"):
                options.extend(["-g", "-fexceptions", "-funwind-tables"])
            if not src.startswith("source/"):
                options.extend(["-Wall", "-Wextra", "-Werror", "-Wno-unused-parameter",
                                "-Wno-sign-compare", "-Wno-unused-variable", "-Wno-missing-field-initializers"])
            run(str(prefix) + ("g++" if cpp else "gcc"), *options, *flags, "-c", src, "-o", Path(src).stem + ".o")

        units = sorted(s.relative_to(stage).as_posix() for s in (stage / "source").glob("*.cpp")
                       if s.stem not in ("main", "nxlink", "USBSerialInterface")) + ["source/usb.c"]
        with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
            list(pool.map(compile_one, [*units, "bridge.cpp", "launcher.c", "probe.c", "controls.c",
                                        "portbridge.c", "guard.cpp", "recovery.cpp", "filetrace.c"]))
        run(str(prefix) + "ar", "rcsD", "libportbridge.a", "portbridge.o", "guard.o", "filetrace.o")
        (stage / "exefs").mkdir()
        run(str(prefix) + "g++", *flags, "-specs=" + (sdk / "libnx/switch.specs").as_posix(),
            "bridge.o", *(Path(s).stem + ".o" for s in units), "-L" + str(sdk / "libnx/lib"),
            "-lnx", "-o", "service.elf")
        shutil.copyfile(ROOT / "device/service.json", stage / "service.json")
        run(sdk / "tools/bin/npdmtool", "service.json", "exefs/main.npdm")
        run(sdk / "tools/bin/elf2nso", "service.elf", "exefs/main")
        run(sdk / "tools/bin/build_pfs0", "exefs", "exefs.nsp")
        check_sysmodule(stage / "exefs.nsp")
        for name, title, obj in [
            ("NX-PortBridge", "NX-PortBridge", ["launcher.o"]),
            ("probe", "PortBridge USB Test", ["probe.o", "-Wl,--wrap=main", "libportbridge.a"]),
            ("controls", "PortBridge Input Test", ["controls.o", "-Wl,--wrap=main", "libportbridge.a"]),
            ("recovery", "PortBridge Recovery Test", ["recovery.o", "-Wl,--wrap=main,--wrap=__cxa_throw",
               "-Wl,-u,pb_run_guarded,--wrap=fopen", "libportbridge.a"]),
            ("update-device", "PortBridge Device Update", ["update.o", "-Wl,--wrap=main", "libportbridge.a"])
        ]:
            if name == "update-device":
                check_launcher(stage / "NX-PortBridge.nro")
                # Only embed our own two fixed release files. No SD-provided paths or payloads.
                with (stage / "launcher_image.h").open("w", encoding="ascii") as header:
                    for key, file in (("launcher", "NX-PortBridge.nro"), ("service", "exefs.nsp")):
                        data = (stage / file).read_bytes()
                        header.write(f'#define {key.upper()}_SHA "{hashlib.sha256(data).hexdigest()}"\n')
                        header.write(f"static const unsigned char {key}_image[] = {{\n")
                        for start in range(0, len(data), 32):
                            header.write(",".join(map(str, data[start:start+32])) + ",\n")
                        header.write("};\n")
                compile_one("update.c")
            run(str(prefix) + "g++", *flags, "-specs=" + (sdk / "libnx/switch.specs").as_posix(),
                *obj, "-L" + str(sdk / "libnx/lib"), "-lnx", "-o", name + ".elf")
            run(sdk / "tools/bin/nacptool", "--create", title, AUTHOR, VERSION, name + ".nacp")
            run(sdk / "tools/bin/elf2nro", name + ".elf", name + ".nro", "--nacp=" + name + ".nacp",
                "--icon=icon.jpg")
            inspect_nro(stage / (name + ".nro"))
        for f in ["NX-PortBridge.nro", "probe.nro", "controls.nro", "update-device.nro", "NX-PortBridge.elf", "probe.elf",
                  "libportbridge.a", "portbridge.h", "exefs.nsp", "service.elf", "recovery.nro", "recovery.elf"]:
            shutil.copyfile(stage / f, BUILD / f)
    result = {n: inspect_nro(BUILD / n) for n in ("NX-PortBridge.nro", "probe.nro", "controls.nro",
                                                 "recovery.nro", "update-device.nro")}
    result["NX-PortBridge.nro"].update(check_launcher(BUILD / "NX-PortBridge.nro"))
    result["exefs.nsp"] = check_sysmodule(BUILD / "exefs.nsp")
    (BUILD / "identity.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
    return result
