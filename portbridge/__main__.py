import argparse
import json
from pathlib import Path
import subprocess
import sys
from . import VERSION, actions, clients, power, reports, workflow, session
from . import diagnostics as diag, interactive, test_saves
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
    sub.add_parser("update-device", help="upgrade a recognized paired release, keeping backups on SD")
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
    sub.add_parser("bundle", help="build an offline diagnostic report").add_argument("run")
    p = sub.add_parser("compare", help="compare two cached tests of the same project")
    p.add_argument("before")
    p.add_argument("after")
    for action in ("save-backup", "save-restore"):
        p = sub.add_parser(action, help="copy an isolated test profile")
        p.add_argument("project")
        if action == "save-restore":
            p.add_argument("backup_id")
        p.add_argument("profile")
    p = sub.add_parser("replay", help="replay confirmed steps from an earlier run of the same project")
    p.add_argument("project")
    p.add_argument("run")
    p.add_argument("source_run")
    p.add_argument("--count", type=int, default=10)
    sub.add_parser("inspect").add_argument("nro", type=Path)
    sub.add_parser("probe").add_argument("--wait", type=int, default=60)
    p = sub.add_parser("step", help="send an optional button chord and fetch the resulting SDK frame")
    p.add_argument("project")
    p.add_argument("run")
    p.add_argument("buttons", nargs="*")
    p.add_argument("--frames", type=int, default=1)
    for axis in ("left", "right", "touch", "to"):
        p.add_argument("--" + axis, nargs=2, type=float, metavar=("X", "Y"))
    p = sub.add_parser("storage", help="inspect and manage test artifacts only")
    p.add_argument("action", choices=session.STORAGE, default="preview", nargs="?")
    for arg in ("project", "run", "file"):
        p.add_argument(arg, nargs="?", default="")
    p = sub.add_parser("history")
    p.add_argument("project")
    p.add_argument("--limit", type=int, default=20)
    p = sub.add_parser("frame")
    p.add_argument("run")
    p.add_argument("--snapshot")
    for task in ("wait", "resume", "health", "tail", "verify", "restart"):
        p = sub.add_parser(task)
        p.add_argument("project")
        p.add_argument("run")
        if task == "wait":
            p.add_argument("--timeout", type=int, default=120)
        if task == "tail":
            p.add_argument("--name", choices=session.LOGS, default="stdout.log")
            p.add_argument("--offset", type=int, default=0)
            p.add_argument("--limit", type=int, default=8192)
        if task == "verify":
            p.add_argument("--nro", type=Path)
        if task == "restart":
            p.add_argument("nro", type=Path)
            p.add_argument("--seconds", type=int, default=0)
            p.add_argument("--arg", action="append", default=[])
            p.add_argument("--wait", type=int, default=30)
            p.add_argument("--stall-seconds", type=int, help="SDK 0.4 detects loss of progress, 0 to disable")
    p = sub.add_parser("run")
    p.add_argument("project")
    p.add_argument("nro", type=Path)
    p.add_argument("--wait", type=int, default=0, help="host wait in seconds, 0 returns after acknowledgement")
    p.add_argument("--seconds", type=int, default=0, help="optional cooperative test budget, 0 = unlimited")
    p.add_argument("--stall-seconds", type=int, help="0 disables the SDK monitor timeout, 5..86400 overrides 120")
    p.add_argument("--events", type=Path, help="JSON array of [first frame, end frame, libnx button mask]")
    p.add_argument("--arg", action="append", default=[], help="one game argument, repeat as needed")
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
    if c == "frame":
        image = reports.frame_png(args.run, args.snapshot)
        name = args.snapshot or reports.latest_frame(args.run)["snapshot"]
        path = reports.artifact(args.run, name + ".png")
        path.write_bytes(image)
        return {"source": "local_cache", "png": str(path), "snapshot": name}
    if c == "storage": return session.storage(args.action, args.project, args.run, args.file)
    if c == "history": return session.history(args.project, args.limit)
    if c == "wait":
        from .transport import wait_run
        session.check(args.project, args.run)
        return wait_run(args.project, args.run, args.timeout)
    if c == "resume": return session.resume(args.project, args.run)
    if c == "health": return session.health(args.project, args.run)
    if c == "tail": return session.tail(args.project, args.run, args.name, args.offset, args.limit)
    if c == "verify": return session.verify(args.project, args.run, args.nro)
    if c == "restart":
        return session.restart(args.project, args.run, args.nro, args.seconds, args.arg, args.wait, args.stall_seconds)
    if c == "bundle": return diag.bundle(args.run)
    if c == "compare": return diag.compare(args.before, args.after)
    if c == "replay": return interactive.replay(args.project, args.run, args.source_run, args.count)
    if c == "save-backup": return test_saves.backup(args.project, args.profile)
    if c == "save-restore": return test_saves.restore(args.project, args.backup_id, args.profile)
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
    if c == "cancel": return session.cancel(args.run)
    if c == "probe": return actions.probe(args.wait)
    if c == "step":
        return interactive.step(args.project, args.run, args.buttons, args.frames,
                    left=args.left, right=args.right, touch=args.touch, to=args.to)
    if c == "run":
        events = json.loads(args.events.read_text(encoding="utf-8-sig")) if args.events else []
        return run_test(args.project, args.nro, args.seconds, events, args.wait, args.arg, args.stall_seconds)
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
