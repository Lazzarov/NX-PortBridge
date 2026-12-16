"""Client-neutral local stdio configuration. No access to client settings or pairing keys."""
import importlib.util
import json
from pathlib import Path
import sys
from .toolchain import LOCAL, ROOT

SERVER = "nx-portbridge"
FORMATS = ("mcp", "stdio", "vscode", "opencode")
GUIDE_URI = "portbridge://docs/agent"


def guide():
    return (ROOT / "docs" / "AGENT.md").read_text(encoding="utf-8")


def interpreter():
    for path in (ROOT / ".venv/Scripts/python.exe", ROOT / ".venv/bin/python"):
        if path.is_file():
            return path
    if importlib.util.find_spec("mcp") is not None:
        return Path(sys.executable)
    raise ValueError("MCP environment missing. Run scripts/setup.ps1 -Client MCP first.")


def config(kind="mcp", python=None):
    command = str(python or interpreter())
    args = [str(ROOT / "server.py")]
    entry = {"command": command, "args": args}
    if kind == "stdio":
        return {"type": "stdio", **entry}
    if kind == "mcp":
        return {"mcpServers": {SERVER: entry}}
    if kind == "vscode":
        return {"servers": {SERVER: {"type": "stdio", **entry}}}
    if kind == "opencode":
        return {"mcp": {"servers": {SERVER: {"type": "local", "command": [command, *args]}}}}
    raise ValueError(f"Unknown client format: {kind}")


def export_configs():
    dest = LOCAL / "clients"
    dest.mkdir(parents=True, exist_ok=True)
    paths = {}
    for kind in FORMATS:
        file = dest / f"{kind}.json"
        file.write_text(json.dumps(config(kind), ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        paths[kind] = str(file)
    return paths
