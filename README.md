# NX-PortBridge

<img src="assets/icon.jpg" width="112" alt="NX-PortBridge icon">

USB bridge for Windows and Nintendo Switch homebrew running under Atmosphere. It transfers test builds and assets, collects logs and screenshots, exposes device diagnostics, and keeps the console launcher available between runs.

## Features

- Direct USB transport with local pairing and SHA-256 verification
- NRO inspection before a build is sent to the console
- Cooperative test start, stop, restart, and result collection
- Button, stick, and touch input for instrumented ports
- PNG frame capture, bounded log reads, FPS, memory, and temperature data
- Resumable asset transfers and a managed 15 GiB test-artifact quota
- Recovery reports for supported exits, exceptions, and stalled SDK ports
- Command-line access and an optional MCP stdio server

The bridge is independent from the game being tested. A port must link the PortBridge SDK to provide frame capture, input, progress, and cooperative shutdown.

## Requirements

For the prebuilt beta archive

- Windows 10 or later
- Python 3.12
- A Nintendo Switch with Atmosphere and DBI
- A USB data cable

For local builds, install Git, devkitPro with devkitA64, libnx, and switch-tools. Set `DEVKITPRO` to the SDK root or put the SDK path in `.local/sdk.txt`.

## Install the beta

1. Download the matching `NX-PortBridge-<version>.zip` and `SHA256SUMS.txt` from the Releases page.
2. Verify the archive checksum.
3. Extract the archive to a short local path.
4. Open DBI on the Switch and select **Run MTP Responder**.
5. From the extracted folder run the setup script.

```powershell
.\scripts\setup.ps1 -Client MCP -InstallToSwitch
```

Use `-Client CLI` when only the terminal is needed. The script creates the local Python environment, exports generic MCP client configuration, optionally installs the Switch files through DBI, and runs host diagnostics.

## Start the Switch service

After installation, close DBI and launch **NX-PortBridge** in Application Mode. Keep the USB cable connected and leave the launcher open while a test is running.

The launcher controls are

| Button | Action |
| --- | --- |
| X | Toggle the built-in panel |
| A | Turn the panel on |
| B | Close the launcher while leaving the USB service active |
| + | Stop the service and exit |

The bridge requests that Windows and the Switch stay awake during an active session. Manual sleep, a power loss, a reboot, or a full Horizon hang can still interrupt the connection.

## Command-line quick start

Run commands from the extracted folder.

```powershell
python -m portbridge doctor
python -m portbridge status
python -m portbridge inspect .\build\probe.nro
python -m portbridge probe
```

To run an instrumented port

```powershell
$job = python -m portbridge run demo C:\Projects\demo\build\demo.nro --seconds 120 | ConvertFrom-Json
python -m portbridge wait demo $job.run
python -m portbridge collect demo $job.run
python -m portbridge report $job.run
python -m portbridge frame $job.run
```

The `run` response contains the authoritative run ID. Always use that same ID with `wait`, `collect`, `report`, `frame`, `tail`, and `cancel`. A queued upload is not proof that the NRO started on the console.

Useful commands include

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

## MCP and automation clients

The local server uses standard MCP stdio transport and works with any compatible client. Export configuration files with

```powershell
python -m portbridge config --export
```

The generated files are written to `.local/clients/`. Use the configuration format supported by the client you choose. The available operations cover status, self-test, NRO inspection, test runs, logs, frames, input, transfers, storage, diagnostics, and recovery.

## Skill for AI agents

The repository includes a client-neutral skill at [skills/nx-portbridge/SKILL.md](skills/nx-portbridge/SKILL.md). Give this file to an AI agent that needs to operate PortBridge through MCP or the CLI. It describes the run lifecycle, exact run-ID handling, input and frame checks, recovery after USB loss, storage cleanup, and data-safety boundaries.

The skill is a portable user-facing integration file. It does not depend on a specific model, client, or editor.

## Build a port with the SDK

The SDK files are in `build/portbridge.h` and `build/libportbridge.a`. Link the library with `-Wl,--wrap=main` and call the SDK once per frame where appropriate.

- Call `pb_buttons` or `pb_input` to receive virtual input.
- Call `pb_presented` after a successful frame.
- Use `pb_capture_rgba` when a frame is requested.
- Call `pb_progress` during long loading work.
- Check `pb_should_stop` and return from the game loop when shutdown is requested.

See [SDK.md](docs/SDK.md), [PROTOCOL.md](docs/PROTOCOL.md), and the examples directory for C, C++, C#, and SDL integration.

## Storage and recovery

Test artifacts are stored under `work/<project>/runs/<run-id>/`. The managed limit is 15 GiB. Use the storage commands to preview, pin, unpin, or remove bridge-created artifacts.

```powershell
python -m portbridge storage preview
python -m portbridge storage pin demo $job.run
python -m portbridge storage delete demo $job.run stdout.log
```

When a connection drops, query `status` first and continue with the original run ID. Use `collect` and `report` before attempting another start. A completely hung game thread or a console-level failure can require a manual return to the launcher.

## Troubleshooting

- `dbi` means the console is in installation mode. Close DBI and launch NX-PortBridge in Application Mode.
- `offline` means Windows cannot currently see the paired USB service. Check the cable and the running launcher.
- `launcher=false` during a run is expected. Wait for the run to finish before starting another one.
- A frame in the local cache can be older than the failure. Compare its timestamp with the collected logs.
- Never publish `.local/pair.bin`, user saves, reports, SDK build intermediates, or private test data.

## License

The project license and third-party notices are in [docs/licenses](docs/licenses). NX-PortBridge is an independent homebrew development tool and does not include any commercial game files.
