---
name: nx-portbridge
description: Operate NX-PortBridge for authorized Nintendo Switch homebrew work. Use it to inspect builds, deploy instrumented NROs, collect logs and frames, send input, transfer assets, manage test storage, and diagnose failed runs through MCP or the CLI.
---

# NX-PortBridge

Use this skill when a Windows host has a paired NX-PortBridge installation and the task requires a real Switch connection or its cached reports.

## Operating rules

- Work only with the project, console, and files authorized in the current task.
- The connected Windows PC owns local NRO, ELF, asset, and report paths. Use absolute Windows paths when calling MCP tools.
- Begin with `switch_status` or `python -m portbridge status`. Confirm the connection, pairing, launcher state, and current project/run before changing anything.
- Never start a second run over an active or unknown run. Match the exact `project` and `run` returned by PortBridge on every follow-up call.
- A queued upload or a successful write does not prove that the NRO started on the console. Confirm the run phase and collect its results.
- After a timeout or USB disconnect, reconcile the original run with `switch_status`, `switch_collect`, and `switch_report` before retrying. Do not resend an unknown command blindly.
- Keep the service running between tests. Use `switch_stop` only when the task explicitly asks to end the whole session.
- Do not publish pairing keys, user saves, private reports, SDK intermediates, or console dumps.

## Connection and readiness

1. Run `switch_status`.
2. If the state is `dbi`, leave DBI installation mode and launch NX-PortBridge in Application Mode.
3. If the state is `offline`, check the cable and the running launcher. Continue local inspection while the device is unavailable.
4. Check `switch_pc_guard("status")` before a long run. Start `switch_pc_guard("auto")` only when the task allows the host to remain awake.
5. Run `switch_selftest` once on a free console after a new installation or bridge update. Do not use it as proof that a particular game works.

## Build and launch lifecycle

For a local build, run `switch_inspect` on the NRO first. Reject an invalid format or a path outside the authorized project.

Start one run with `switch_run(project, nro, seconds, args, stall_seconds)`. Save the returned `run` value. While it is active, use only that ID with `switch_wait`, `switch_health`, `switch_tail`, `switch_step`, `switch_cancel_test`, and `switch_collect`.

When the run finishes or is interrupted

1. Call `switch_collect(project, run)` to refresh the local cache.
2. Call `switch_report(run)` and inspect `exit.txt`, logs, metrics, and the latest frame.
3. Call `switch_frame(run)` only when a cached frame is available.
4. Call `switch_verify(project, run)` when build identity or transfer integrity matters.
5. Start another run only after the launcher is ready and the previous run is accounted for.

Use `switch_restart` only for the same project and a known active run. It requests a cooperative stop, collects the old run, and starts the new NRO once the launcher is ready.

## Input and visual checks

Use `switch_step` only for an active instrumented port. Supported buttons include `A`, `B`, `X`, `Y`, `L`, `R`, `ZL`, `ZR`, `PLUS`, `MINUS`, `LEFT`, `UP`, `RIGHT`, `DOWN`, `STICKL`, and `STICKR`.

- `left` and `right` are `[x, y]` pairs from `-1` to `1`, with positive Y upward.
- `touch` and `to` use normalized `[x, y]` coordinates from the top-left corner.
- Request a frame with an empty button list when no input is needed.
- After a timeout, check status and the original run before sending the same input again.

The port must call the SDK frame and input functions. A normal NRO without SDK instrumentation may run, but it cannot provide reliable frames or virtual input.

## Logs, health, and failure analysis

Use `switch_tail` for bounded incremental reads of `stdout.log`, `stderr.log`, `game.log`, `metrics.tsv`, and `failure.txt`. Keep the returned `next_offset` for the next read. Use `switch_health` for FPS, frame progress, memory, focus, and watchdog state.

For `stalled`, `exception`, a non-zero exit, or `interrupted`

- collect the original run before changing the console state
- inspect `failure.txt`, the last stage, and the most recent frame
- use `switch_bundle` for a local diagnostic bundle
- use `switch_symbolize` with the matching ELF when the report contains module-relative offsets
- treat a cached frame as evidence from its timestamp, not automatic proof of the final state

A fully hung game thread, a Horizon crash, a power loss, and a sleeping or disconnected console can require manual recovery.

## Assets and storage

Use `switch_sync` for a directory of assets and `switch_upload` for one file. Use `switch_verify` after a transfer that affects the result. Transfers are resumable and do not delete files that are absent from the source directory.

Use `switch_storage("preview")` before cleanup. Pin logs, frames, or a full run only when they are needed for reproduction. Delete only bridge-created artifacts from the authorized project. The managed test-artifact limit is 15 GiB.

For test-save work, use a dedicated profile with `switch_save_backup` and restore only into a new profile with `switch_save_restore`. Never overwrite a user's original save.

## CLI fallback

When MCP is unavailable, run these commands from the PortBridge directory

```powershell
python -m portbridge status
python -m portbridge doctor
python -m portbridge inspect C:\absolute\path\build\game.nro
python -m portbridge run demo C:\absolute\path\build\game.nro --seconds 120
python -m portbridge wait demo RUN_ID
python -m portbridge collect demo RUN_ID
python -m portbridge report RUN_ID
```

The CLI returns JSON. Preserve the same run ID across all follow-up commands and check the exit code before parsing a response.

## Stop conditions

Pause and ask for clarification when the project identity, run identity, target NRO, or requested console mutation is unclear. Stop hardware actions after an unreconciled disconnect. Continue with local code review and report analysis when the console is unavailable.
