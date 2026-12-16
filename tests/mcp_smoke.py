"""Launch the same server from each exported format. Never start a test on the console."""
import asyncio
import base64
import json
import secrets
from pathlib import Path
import sys
import tempfile

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from portbridge import clients


def server_args(kind):
    settings = clients.config(kind, sys.executable)
    if kind == "opencode":
        return settings["mcp"]["servers"]["nx-portbridge"]["command"]
    if kind == "vscode":
        entry = settings["servers"]["nx-portbridge"]
    elif kind == "mcp":
        entry = settings["mcpServers"]["nx-portbridge"]
    else:
        entry = settings
    return [entry["command"], *entry["args"]]


async def check(kind, cwd):
    command, *args = server_args(kind)
    config = StdioServerParameters(command=command, args=args, cwd=cwd, env={"NX_PORTBRIDGE_NO_GUARD": "1"})
    async with stdio_client(config) as (read, write):
        async with ClientSession(read, write) as session:
            init = await session.initialize()
            assert "switch_guide" in init.instructions
            tools = {t.name for t in (await session.list_tools()).tools}
            guide = await session.call_tool("switch_guide", {})
            assert not guide.isError and guide.content[0].text == clients.guide()
            assert {"switch_status", "switch_screen", "switch_collect", "switch_frame",
                    "switch_report", "switch_selftest", "switch_run", "switch_guide",
                    "switch_step", "switch_pc_guard", "switch_sync", "switch_storage", "switch_tail",
                    "switch_history", "switch_restart", "switch_resume", "switch_wait", "switch_verify",
                    "switch_health", "switch_bundle", "switch_compare", "switch_replay",
                    "switch_save_backup", "switch_save_restore"} <= tools
            assert all(name in guide.content[0].text for name in tools)
            resources = await session.list_resources()
            uri = next(r.uri for r in resources.resources if str(r.uri) == clients.GUIDE_URI)
            assert (await session.read_resource(uri)).contents[0].text == clients.guide()
            print(f"{kind}: {len(tools)} tools, instructions, guide and resource OK")
            if kind != "mcp":
                return
            result = await session.call_tool("switch_status", {})
            assert not result.isError, result.content
            result = await session.call_tool("switch_pc_guard", {"action": "status"})
            assert not result.isError and "pc_awake" in result.content[0].text
            if (ROOT / "build/probe.nro").is_file():
                result = await session.call_tool("switch_inspect", {"nro": str(ROOT / "build/probe.nro")})
                assert not result.isError and "sha256" in result.content[0].text
            # This temporary report is local to the test and never sent to Switch.
            reports = ROOT / "reports"
            reports.mkdir(exist_ok=True)
            run = secrets.token_hex(16)
            folder = reports / run
            folder.mkdir()
            try:
                (folder / "metrics.tsv").write_text("1\tprobe\t240\n")
                (folder / "frame.ppm").write_bytes(b"P6\n1 1\n255\n\x11\x22\x33")
                result = await session.call_tool("switch_report", {"run": run})
                assert not result.isError and "240" in result.content[0].text
                frame = await session.call_tool("switch_frame", {"run": run})
                assert not frame.isError and frame.content[0].mimeType == "image/png"
                assert base64.b64decode(frame.content[0].data).startswith(b"\x89PNG")
                bundle = await session.call_tool("switch_bundle", {"run": run})
                assert not bundle.isError
                data = bundle.structuredContent or json.loads(bundle.content[0].text)
                assert data["metrics"]["probe"]["last"] == 240
            finally:
                (folder / "diagnostics.json").unlink(missing_ok=True)
                (folder / "metrics.tsv").unlink(missing_ok=True)
                (folder / "frame.ppm").unlink(missing_ok=True)
                folder.rmdir()
            print("Status and local text/image tools OK")


async def main():
    with tempfile.TemporaryDirectory() as different_cwd:
        for kind in clients.FORMATS:
            await check(kind, different_cwd)


if __name__ == "__main__":
    asyncio.run(main())
