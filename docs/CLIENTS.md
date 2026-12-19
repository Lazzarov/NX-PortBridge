# MCP and CLI clients

NX-PortBridge provides a local MCP stdio server and a command-line interface. Both use the same paired USB connection and the same report cache. The MCP server must run on the Windows PC that is connected to the Switch.

## Choose an installation mode

Run commands from a permanent NX-PortBridge directory.

| Use case | PowerShell command |
| --- | --- |
| MCP clients | `.\scripts\setup.ps1 -Client MCP` |
| Terminal only | `.\scripts\setup.ps1 -Client CLI` |
| Install the Switch files through DBI | Add `-InstallToSwitch` to either command |

`Auto` is an alias for the generic MCP setup. Changing clients does not require another Switch installation when the paired directory remains the same.

## MCP configuration

After setup, open `.local/clients/`. Each file contains absolute paths to the Python interpreter and `server.py` on this PC. Copy only the `nx-portbridge` entry into the client configuration you use.

| File | Configuration section |
| --- | --- |
| `mcp.json` | `mcpServers` |
| `vscode.json` | `servers` |
| `opencode.json` | `mcp.servers` |
| `stdio.json` | A stdio entry with `type`, `command`, and `args` |

Supported clients must be able to launch a local stdio process. A remote-only HTTP client cannot reach this installation without a separate relay.

Regenerate all formats with

```powershell
python -m portbridge config --export
```

Generate one format without writing files with

```powershell
python -m portbridge config --format mcp
```

Run the local protocol smoke test without starting a console test with

```powershell
.\.venv\Scripts\python.exe tests\mcp_smoke.py
```

## CLI entry point

Use an absolute path when invoking the bridge from another directory.

```powershell
$bridge = 'C:\Tools\NX-PortBridge\nxbridge.py'
python $bridge doctor
python $bridge status
python $bridge inspect C:\Projects\demo\build\demo.nro
```

All commands return JSON on success or an error object on failure. Keep the run ID returned by `run` and pass it to later commands.

## Windows power guard

The power guard runs in a separate process after pairing. It keeps Windows awake during an active session and does not change the saved power plan.

| Command | Purpose |
| --- | --- |
| `guard status` | Show the current mode and connection state |
| `guard auto` | Follow the paired USB connection |
| `guard start` | Keep Windows awake until stopped |
| `guard stop` | Stop the background guard |
| `stop` | End the active bridge session and restore the Switch panel |

Manual sleep, power loss, a reboot, or a full console hang can still interrupt a session.

## Data handling

The pairing key and generated client paths stay under `.local/` and are excluded from Git and release archives. Do not copy `.local/pair.bin`, user saves, or private reports into a client configuration or a public upload.

