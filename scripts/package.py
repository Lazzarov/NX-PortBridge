"""Create a redistributable private preview from an explicit file list. Never zip the SD staging tree."""
from pathlib import Path
import hashlib
import io
import subprocess
import sys
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))
from portbridge import VERSION
from portbridge.toolchain import BUILD, LOCAL, REV, check_launcher, check_sysmodule
from portbridge.protocol import inspect_nro, sha


def main():
    dist = ROOT/"dist"
    dist.mkdir(exist_ok=True)
    target = dist/f"NX-PortBridge-{VERSION}.zip"
    check_sysmodule(BUILD/"exefs.nsp")
    check_launcher(BUILD/"NX-PortBridge.nro")
    for nro in ("NX-PortBridge.nro","probe.nro","controls.nro","recovery.nro","update-device.nro"):
        inspect_nro(BUILD/nro)
    updater = (BUILD/"update-device.nro").read_bytes()
    if any((BUILD/name).read_bytes() not in updater for name in ("NX-PortBridge.nro","exefs.nsp")):
        raise ValueError("Updater contains a different launcher or service")
    members = ["README.md","Start-PortBridge.cmd","requirements.txt","server.py","nxbridge.py","AGENTS.md","HANDOFF.md",
               "assets/icon.jpg","assets/icon.png","scripts/mtp.ps1","scripts/setup.ps1","scripts/package.py",
               "scripts/recovery_check.py",
               "build/NX-PortBridge.nro","build/exefs.nsp","build/identity.json","build/probe.nro",
               "build/portbridge.h","build/libportbridge.a","build/update-device.nro","build/controls.nro",
               "build/recovery.nro"]
    for folder, pattern in (("portbridge","*.py"),("device","*"),("docs","**/*"),("examples","*"),("tests","*")):
        members.extend(p.relative_to(ROOT).as_posix() for p in (ROOT/folder).glob(pattern)
                       if p.is_file() and p.suffix in {".py",".c",".cpp",".cs",".h",".json",".cmake",".md",".txt",".patch"})
    if any(n.lower().endswith((".bin",".keys",".key",".log",".env")) or ".local" in n for n in members):
        raise ValueError("Unexpected local data")
    pinned = subprocess.check_output(["git","-C",str(LOCAL/"mtp"),"archive","--format=zip",REV,
                                      "source","include","LICENSE","README.md"])
    with zipfile.ZipFile(target,"w",compression=zipfile.ZIP_DEFLATED) as z:
        for name in sorted(set(members)):
            z.write(ROOT/name,name)
        with zipfile.ZipFile(io.BytesIO(pinned)) as src:
            for name in src.namelist():
                if not name.endswith("/"):
                    z.writestr(f"third_party/mtp-server-nx-{REV}/{name}",src.read(name))
    with zipfile.ZipFile(target) as z:
        assert not z.testzip()
        if (LOCAL/"pair.bin").is_file():
            secret = (LOCAL/"pair.bin").read_bytes()
            assert len(secret)==32 and not any(secret in z.read(n) for n in z.namelist())
    (dist/"SHA256SUMS.txt").write_text(f"{sha(target)}  {target.name}\n",encoding="ascii")
    print(f"{target.name}  {sha(target)}")


if __name__ == "__main__":
    main()
