<p align="center">
  <img src="assets/icon.jpg" alt="NX-PortBridge" width="148">
</p>

<h1 align="center">NX-PortBridge</h1>

<p align="center">
  <strong>USB bridge for Nintendo Switch homebrew development</strong><br>
  Transfer builds, control instrumented ports, collect logs and frames, and diagnose the console from Windows.
</p>

<p align="center">
  <a href="https://github.com/Lazzarov/NX-PortBridge/releases"><img src="https://img.shields.io/github/v/release/Lazzarov/NX-PortBridge?include_prereleases&style=flat-square&label=release" alt="Latest release"></a>
  <a href="https://github.com/Lazzarov/NX-PortBridge/actions/workflows/host.yml"><img src="https://img.shields.io/github/actions/workflow/status/Lazzarov/NX-PortBridge/host.yml?style=flat-square&label=checks" alt="Host checks"></a>
  <a href="https://github.com/Lazzarov/NX-PortBridge/releases"><img src="https://img.shields.io/badge/platform-Windows%20%2B%20Switch-1677ff?style=flat-square" alt="Windows and Nintendo Switch"></a>
</p>

<p align="center">
  <a href="https://github.com/Lazzarov/NX-PortBridge/releases">Releases</a> ·
  <a href="docs/CLIENTS.md">Clients</a> ·
  <a href="docs/SDK.md">Port SDK</a> ·
  <a href="docs/PROTOCOL.md">Protocol</a> ·
  <a href="skills/nx-portbridge/SKILL.md">Agent skill</a>
</p>

NX-PortBridge connects a Windows development machine to a homebrew-capable Nintendo Switch over USB. It is a development tool for ports and test builds. It does not include commercial games or copyrighted game files.

## What it does

<table>
  <tr>
    <td width="33%"><strong>Transfer</strong><br>Send NRO builds and assets with SHA-256 verification and resumable transfers.</td>
    <td width="33%"><strong>Observe</strong><br>Collect bounded logs, PNG frames, FPS, memory, temperature and device diagnostics.</td>
    <td width="33%"><strong>Control</strong><br>Run cooperative tests, send buttons, sticks and touch input, then stop or recover a run.</td>
  </tr>
</table>

### Highlights

- Direct USB transport with local pairing
- NRO inspection before a build is sent to the console
- Run, wait, collect, report, frame, tail and cancel commands
- Button, analog stick and touchscreen input for instrumented ports
- Recovery reports for supported exits, exceptions and stalled SDK ports
- Managed 15 GiB test-artifact quota with preview, pin and cleanup commands
- Local CLI and standard MCP stdio server
- Portable skill for compatible AI agents and automation clients

A port must link the PortBridge SDK to expose frame capture, input, progress and cooperative shutdown. The bridge remains independent from the game being tested.

## Quick start

### Requirements

- Windows 10 or later
- Python 3.12
- A Nintendo Switch with Atmosphere and DBI
- A USB data cable

For local device builds, install Git, devkitPro with devkitA64, libnx and switch-tools. Set `DEVKITPRO` to the SDK root or put the SDK path in `.local/sdk.txt`.

### 1. Install the host tools

Download the matching `NX-PortBridge-<version>.zip` and `SHA256SUMS.txt` from [Releases](https://github.com/Lazzarov/NX-PortBridge/releases), verify the checksum and extract the archive to a short permanent path.

On the Switch, open **DBI → Run MTP Responder**, then run the setup script from the extracted folder.

```powershell
.\scripts\setup.ps1 -Client MCP -InstallToSwitch
```

Use `-Client CLI` when you only need the terminal. The setup script creates the local Python environment, exports generic client configuration, can install the Switch files through DBI and runs host diagnostics.

### 2. Start the Switch service

Close DBI and launch **NX-PortBridge** in **Application Mode**. Keep the USB cable connected and leave the launcher open during a test.

| Switch button | Action |
| --- | --- |
| **X** | Toggle the built-in panel |
| **A** | Turn the panel on |
| **B** | Close the launcher while leaving the USB service active |
| **+** | Stop the service and exit |

The bridge asks Windows and the Switch to stay awake during an active session. Manual sleep, power loss, reboot or a full Horizon hang can still interrupt the connection.

## Command-line workflow

Run commands from the extracted folder.

```powershell
python -m portbridge doctor
python -m portbridge status
python -m portbridge inspect .\build\probe.nro
python -m portbridge probe
```

Start an instrumented port and keep the returned run ID for every later command.

```powershell
$job = python -m portbridge run demo C:\Projects\demo\build\demo.nro --seconds 120 | ConvertFrom-Json
python -m portbridge wait demo $job.run
python -m portbridge collect demo $job.run
python -m portbridge report $job.run
python -m portbridge frame $job.run
```

Useful input, health and recovery commands include

```powershell
python -m portbridge step demo $job.run RIGHT --frames 3
python -m portbridge step demo $job.run A --frames 2
python -m portbridge step demo $job.run --left 0.6 0 --right 0 -0.5 --frames 12
python -m portbridge step demo $job.run --touch 0.2 0.56 --to 0.8 0.56 --frames 15
python -m portbridge health demo $job.run
python -m portbridge tail demo $job.run --name stderr.log
python -m portbridge verify demo $job.run
python -m portbridge cancel $job.run
```

A queued upload is not proof that the NRO started on the console. Use the authoritative run ID from `run` with `wait`, `collect`, `report`, `frame`, `tail` and `cancel`.

## MCP and automation clients

The host server uses standard MCP stdio transport and works with compatible local clients.

```powershell
python -m portbridge config --export
```

Generated configurations are written to `.local/clients/`. Supported operations include status, self-test, NRO inspection, test runs, logs, frames, input, transfers, storage, diagnostics and recovery. See [docs/CLIENTS.md](docs/CLIENTS.md) for client formats and data-safety guidance.

## Integrate a port

The SDK is provided in `build/portbridge.h` and `build/libportbridge.a`. Link the library with `-Wl,--wrap=main` and call the SDK from the game loop where appropriate.

- `pb_buttons` or `pb_input` receives virtual input.
- `pb_presented` marks a successful frame.
- `pb_capture_rgba` supplies a frame when a capture is requested.
- `pb_progress` reports progress during long loading work.
- `pb_should_stop` lets the game exit cooperatively.

See the [SDK guide](docs/SDK.md), [protocol reference](docs/PROTOCOL.md) and [examples](examples/) for C, C++, C# and SDL integration.

## Storage and recovery

Bridge-created artifacts are stored under `work/<project>/runs/<run-id>/`. The managed limit is 15 GiB.

```powershell
python -m portbridge storage preview
python -m portbridge storage pin demo $job.run
python -m portbridge storage delete demo $job.run stdout.log
```

When a connection drops, query `status` first and continue with the original run ID. Collect and report the existing run before attempting another start. A completely hung game thread or console-level failure can still require a manual return to the launcher.

## Documentation

- [Client setup and MCP configuration](docs/CLIENTS.md)
- [SDK integration guide](docs/SDK.md)
- [Wire protocol](docs/PROTOCOL.md)
- [Diagnostics and health reports](docs/DIAGNOSTICS.md)
- [Test saves](docs/TEST_SAVES.md)
- [Portable skill for AI agents](skills/nx-portbridge/SKILL.md)

## Troubleshooting and data safety

- `dbi` means the console is in installation mode. Close DBI and launch NX-PortBridge in Application Mode.
- `offline` means Windows cannot currently see the paired USB service. Check the cable and running launcher.
- `launcher=false` during a run can be expected. Wait for the run to finish before starting another one.
- A cached frame can be older than the failure. Compare its timestamp with collected logs.
- Never publish `.local/pair.bin`, user saves, private reports, SDK build intermediates or private test data.

## Support development

[Support my open-source work on Lava.top](https://app.lava.top/lazar0v?tabId=donate)

- [One-time donation](https://app.lava.top/lazar0v?tabId=donate)
- [Supporter — $5/month](https://app.lava.top/products/1724de33-371c-4e2d-a1a9-51489ef63fcc/ba97919c-b43d-44ea-aee5-144ec3a8b4ef)
- [Builder — $10/month](https://app.lava.top/products/1724de33-371c-4e2d-a1a9-51489ef63fcc/6fd55da5-6818-418d-8a29-42f6df74c23f)
- [Maintainer — $25/month](https://app.lava.top/products/1724de33-371c-4e2d-a1a9-51489ef63fcc/9d84f39a-dee8-46c0-9149-fc775f4d5950)

Donations help cover hardware, testing and development time. They are voluntary and do not purchase private builds, game files, priority support or guaranteed features. NX-PortBridge remains free and independent.

## License

The project license and third-party notices are in [docs/licenses](docs/licenses). NX-PortBridge is an independent homebrew development tool and does not include commercial game files.
