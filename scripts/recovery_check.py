"""Run one controlled SDK failure at a time on an idle, paired Switch."""
import argparse
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from portbridge import diagnostics, transport, workflow

EXPECTED = {"pause": "0", "stall": "stalled", "exit": "37", "exception": "exception"}


def check(mode):
    s = transport.state()
    if not s["launcher"] or s["phase"] in ("running", "queued"):
        raise RuntimeError("Wait for an idle launcher")
    info = transport.run_test("recovery", ROOT / "build/recovery.nro", 25, wait=55,
                              args=[mode], stall_seconds=5)
    report = diagnostics.bundle(info["run"])
    state = transport.state()
    ok = info["phase"] == EXPECTED[mode] and state["launcher"] and state["run"] == info["run"]
    extra = {}
    if mode == "exception":
        exc = report.get("failure") or {}
        ok = (ok and "PortBridge test exception" in exc.get("exception", "") and bool(exc.get("stack"))
              and bool(report.get("frame")) and "open failed" in report["logs"].get("game.log", {}).get("tail", ""))
        if exc.get("stack") and (ROOT / "build/recovery.elf").exists():
            import re
            offsets = re.findall(r"^#\d+ (0x[a-fA-F0-9]+)$", exc["stack"], re.MULTILINE)
            if offsets:
                extra["symbols"] = workflow.symbolize(ROOT / "build/recovery.elf", offsets)
    if mode in ("stall", "pause"):
        ok = ok and report["metrics"]["notifications"]["last"] == int(mode == "stall")
    return dict(mode=mode, passed=bool(ok), phase=info["phase"], launcher=state["launcher"],
                sleep_rc=state["sleep_rc"], run=info["run"], failure=report.get("failure"),
                health=report.get("health"), files=info["files"], **extra)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("modes", nargs="+", choices=list(EXPECTED))
    for mode in parser.parse_args().modes:
        result = check(mode)
        print(json.dumps(result, indent=2), flush=True)
        if not result["passed"]:
            sys.exit(1)
