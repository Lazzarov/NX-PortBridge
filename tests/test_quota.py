"""Run the actual device policy against a tiny disposable host filesystem."""
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import time
import unittest


class TestQuota(unittest.TestCase):
    def test_device_policy(self):
        src = Path(__file__).with_name("retention.cpp").resolve()
        with tempfile.TemporaryDirectory() as work:
            exe = Path(work) / "quota.exe"
            if os.name == "nt":
                base = Path(os.environ["ProgramFiles(x86)"]) / "Microsoft Visual Studio/2022"
                candidates = [*base.glob("*/Common7/Tools/VsDevCmd.bat"),
                              *(Path(os.environ["ProgramFiles"]) / "Microsoft Visual Studio").glob(
                                  "*/*/Common7/Tools/VsDevCmd.bat")]
                if not candidates:
                    self.skipTest("MSVC unavailable")
                command = f'call "{candidates[0]}" -arch=x64 -no_logo && cl /nologo /EHsc /std:c++17 /D_CRT_SECURE_NO_WARNINGS "{src}" /Fe:quota.exe'
                subprocess.run(command, cwd=work, shell=True, check=True)
            elif shutil.which("c++"):
                subprocess.run(["c++", "-std=c++17", str(src), "-o", str(exe)], cwd=work, check=True)
            else:
                self.skipTest("No host C++ compiler")
            subprocess.run([exe], cwd=work, check=True, timeout=15)
            if os.name == "nt":
                time.sleep(.5)  # MSVC may briefly retain the working directory.
