"""Local Codex MCP server. No HTTP listener and no general shell tool."""
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Literal
from mcp.server.fastmcp import FastMCP
from portbridge import actions, workflow, power
from portbridge.protocol import inspect_nro
from portbridge.transport import collect, command, run_test, state

@asynccontextmanager
async def lifespan(server):
    stop, thread = power.monitor_thread()
    try:
        yield {}
    finally:
        stop.set()
        thread.join(timeout=1)


mcp = FastMCP("NX-PortBridge", lifespan=lifespan)


@mcp.tool()
def switch_status() -> dict:
    """Check USB, firmware, sleep guard, launcher, last run and local SDK. DBI means install mode only."""
    return actions.doctor()


@mcp.tool()
def switch_selftest() -> dict:
    """Run the four-second on-device input and return probe and collect its signed USB response."""
    return actions.probe(45)


@mcp.tool()
def switch_inspect(nro: str) -> dict:
    """Check the format, segments, build ID and SHA-256 of a local NRO before deploying it."""
    return inspect_nro(nro)


@mcp.tool()
def switch_run(project: str, nro: str, seconds: int = 0, events: list[list[int]] | None = None) -> dict:
    """Queue an authorized local test NRO. Returns its run ID. Use the PortBridge SDK for return, logs and input.
    Events are [start_frame, end_exclusive, libnx_button_mask]. Zero seconds means no cooperative time limit."""
    return run_test(project, Path(nro), seconds, events or [])


@mcp.tool()
def switch_collect(project: str, run: str) -> dict:
    """Save metrics, logs, frame and exit code for a run to the local reports directory, also during a test."""
    return collect(project, run, live=True)


@mcp.tool()
def switch_files(project: str, remote: str = "") -> list[str]:
    """List a directory in a managed Switch project, e.g. data or runs."""
    return actions.files(project, remote)


@mcp.tool()
def switch_upload(project: str, source: str, remote: str, verify: bool = False) -> dict:
    """Upload a project asset into data/. Original files are retained in the project's backup folder."""
    return actions.push(project, source, remote, verify)


@mcp.tool()
def switch_download(project: str, remote: str) -> dict:
    """Read one managed project file, such as runs/<id>/stdout.log. Returns the local filename and SHA-256."""
    return actions.pull(project, remote)


@mcp.tool()
def switch_cancel_test(run: str) -> dict:
    """Request a cooperative exit from this test only. The USB service continues."""
    return command("cancel", path=run)


@mcp.tool()
def switch_screen(mode: Literal["on", "off"]) -> dict:
    """Turn the built-in panel on or off without changing the saved brightness or sleep settings."""
    return command("screen", arg=int(mode == "off"))


@mcp.tool()
def switch_symbolize(elf: str, offsets: list[str]) -> str:
    """Map module-relative offsets from a test log to symbols and source in its matching local ELF."""
    return workflow.symbolize(elf, offsets)


@mcp.tool()
def switch_stop() -> dict:
    """End the entire session only on explicit request. Restore the screen and release the PC power request."""
    result = command("stop")
    actions.stop_watch()
    return result


if __name__ == "__main__":
    mcp.run(transport="stdio")
