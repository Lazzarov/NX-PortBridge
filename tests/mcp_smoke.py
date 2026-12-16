"""Exercise the actual SDK client and server over stdio. Does not launch anything on the console."""
import asyncio
from pathlib import Path
import sys
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

ROOT = Path(__file__).resolve().parents[1]


async def main():
    config = StdioServerParameters(command=sys.executable, args=[str(ROOT / "server.py")])
    async with stdio_client(config) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            tools = {t.name for t in (await session.list_tools()).tools}
            assert {"switch_status", "switch_screen", "switch_collect", "switch_selftest", "switch_run"} <= tools
            result = await session.call_tool("switch_status", {})
            assert not result.isError, result.content
            print(f"{len(tools)} tools, status OK")
            if (ROOT / "build/probe.nro").is_file():
                result = await session.call_tool("switch_inspect", {"nro": str(ROOT / "build/probe.nro")})
                assert not result.isError and "sha256" in result.content[0].text
                print("NRO inspection OK")


if __name__ == "__main__":
    asyncio.run(main())
