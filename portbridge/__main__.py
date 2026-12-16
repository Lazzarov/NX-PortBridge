import argparse
import json
from pathlib import Path
import subprocess
import sys
from . import VERSION, actions, clients, power, reports, workflow
from .protocol import inspect_nro
from .transport import (BUILD, ROOT, collect, command, diagnostics, install, run_test, stage, state)
from .toolchain import build


def main():
    parser = argparse.ArgumentParser(prog="portbridge", description="USB development for Nintendo Switch homebrew")
    parser.add_argument("--version", action="version", version=VERSION)
    sub = parser.add_subparsers(dest="cmd", required=True)
    p = sub.add_parser("guard", help="control the independent Windows power request")
    p.add_argument("action", choices=("status", "auto", "start", "stop"), default="status", nargs="?")
    sub.add_parser("guide", help="print the bundled agent guide without connecting to USB")
    sub.add_parser("update-device", help="upgrade the paired 0.1.0 service and launcher, keeping backups on SD")
    p = sub.add_parser("config", help="generate local MCP stdio settings")
    mode = p.add_mutually_exclusive_group()
    mode.add_argument("--format", choices=clients.FORMATS, default="mcp")
    mode.add_argument("--export", action="store_true", help="save all formats under .local/clients/")
    p = sub.add_parser("report", help="read a cached run even when USB is offline")
    p.add_argument("run")
    p.add_argument("--tail-bytes", type=int, default=4096)
    for name in ("doctor", "status", "ping", "build", "install", "stage", "diagnostics", "watch", "watch-stop", "stop"):
        sub.add_parser(name)
    sub.add_parser("screen").add_argument("mode", choices=["on", "off"])
    sub.add_parser("cancel").add_argument("run")
    sub.add_parser("inspect").add_argument("nro", type=Path)
    sub.add_parser("probe").add_argument("--wait", type=int, default=60)
    p = sub.add_parser("step", help="send an optional button chord and fetch the resulting SDK frame")
    p.add_argument("project")
    p.add_argument("run")
    p.add_argument("buttons", nargs="*")
    p.add_argument("--frames", type=int, default=1)
    p = sub.add_parser("run")
    p.add_argument("project")
    p.add_argument("nro", type=Path)
    p.add_argument("--wait", type=int, default=0, help="host wait in seconds, 0 returns after acknowledgement")
    p.add_argument("--seconds", type=int, default=0, help="optional cooperative test budget, 0 = unlimited")
    p.add_argument("--events", type=Path, help="JSON array of [first frame, end frame, libnx button mask]")
    p = sub.add_parser("collect")
    p.add_argument("project")
    p.add_argument("run")
    for name in ("get", "list", "put", "sync"):
        p = sub.add_parser(name)
        p.add_argument("project")
        if name in ("put", "sync"):
            p.add_argument("source", type=Path)
            p.add_argument("--verify", action="store_true")
        p.add_argument("remote", nargs="?" if name!="get" else None, default="")
    p = sub.add_parser("pipeline")
    p.add_argument("profile", type=Path)
    p.add_argument("--build-only", action="store_true")
    p = sub.add_parser("symbolize")
    p.add_argument("elf", type=Path)
    p.add_argument("offsets", nargs="+")
    args = parser.parse_args()
    c = args.cmd
    if c == "guard": return power.guard(args.action)
    if c == "guide":
        print(clients.guide(), end="")
        return
    if c == "config": return clients.export_configs() if args.export else clients.config(args.format)
    if c == "report": return reports.report(args.run, args.tail_bytes)
    if c == "pipeline": return workflow.pipeline(args.profile, args.build_only)
    if c == "symbolize": return workflow.symbolize(args.elf, args.offsets)
    if c == "doctor": return actions.doctor()
    if c == "build": return build()
    if c == "update-device": return actions.update_device()
    if c == "stage": return str(stage(ROOT / "dist/sd"))
    if c == "install": return install()
    if c == "diagnostics": return diagnostics()
    if c == "status": return state()
    if c == "watch": return actions.watch()
    if c == "watch-stop": return actions.stop_watch()
    if c == "inspect": return inspect_nro(args.nro)
    if c in ("ping", "stop"):
        result = command(c)
        if c == "stop":
            actions.stop_watch()
            result["pc_guard"] = power.guard("stop")
        return result
    if c == "screen": return command("screen", arg=int(args.mode == "off"))
    if c == "cancel": return command("cancel", path=args.run)
    if c == "probe": return actions.probe(args.wait)
    if c == "step":
        from .interactive import step
        return step(args.project, args.run, args.buttons, args.frames)
    if c == "run":
        events = json.loads(args.events.read_text(encoding="utf-8-sig")) if args.events else []
        return run_test(args.project, args.nro, args.seconds, events, args.wait)
    if c == "collect": return collect(args.project, args.run)
    if c == "list": return actions.files(args.project, args.remote)
    if c == "get": return actions.pull(args.project, args.remote)
    if c == "put": return actions.push(args.project, args.source, args.remote, args.verify)
    if c == "sync": return actions.batch(args.project, args.source, args.remote, args.verify)


def entrypoint():
    for stream in (sys.stdout, sys.stderr):
        if stream is not None and not stream.isatty():
            stream.reconfigure(encoding="utf-8")
    try:
        response = main()
        if response is not None:
            print(json.dumps(response, ensure_ascii=False, indent=2))
        if isinstance(response,dict) and response.get("passed") is False:
            sys.exit(1)
    except KeyboardInterrupt:
        sys.exit(130)
    except (ValueError, KeyError, OSError, RuntimeError, subprocess.SubprocessError) as exc:
        print(json.dumps({"error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    entrypoint()
