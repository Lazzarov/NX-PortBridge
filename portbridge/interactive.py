"""One input and one correlated frame at a time, scoped to a running SDK build."""
from pathlib import Path
import secrets
import json
import math
import tempfile
import time

from . import reports, transport, diagnostics
from .protocol import ID, PROJECT

BUTTONS = "A B X Y STICKL STICKR L R ZL ZR PLUS MINUS LEFT UP RIGHT DOWN".split()


def mask_for(buttons):
    mask = 0
    for button in buttons:
        if button.upper() not in BUTTONS:
            raise ValueError(f"Unknown button {button}. Choose from {', '.join(BUTTONS)}.")
        mask |= 1 << BUTTONS.index(button.upper())
    return mask


def axes(value, touch=False):
    if value is None:
        return (0, 0)
    if not isinstance(value, (tuple, list)) or len(value) != 2 or not all(
            type(x) in (float, int) and math.isfinite(x) and (0 if touch else -1) <= x <= 1 for x in value):
        raise ValueError("Touch needs two values in 0..1" if touch else "Stick needs two values in -1..1")
    return tuple(round(x * scale) for x, scale in zip(value, (1279, 719) if touch else (32767, 32767)))


def step(project, run, buttons=(), frames=1, timeout=30, *, left=None, right=None, touch=None, to=None):
    if not PROJECT.fullmatch(project) or not ID.fullmatch(run) or type(frames) is not int or not 1 <= frames <= 600:
        raise ValueError("Check project, run ID and frame count (1..600)")
    if to is not None and (touch is None or frames < 2):
        raise ValueError("A swipe requires touch and at least two frames")
    extended = any(value is not None for value in (left, right, touch))
    values = (*axes(left), *axes(right), int(touch is not None), *axes(touch, True),
              *axes(to if to is not None else touch, True))
    mask = mask_for(buttons)
    token = secrets.token_hex(16)
    with transport.lock(wait=False, name="step.lock"):
        with transport.lock():
            current = transport.state()
        if (current.get("project"), current.get("run"), current.get("phase")) != (project, run, "running"):
            raise RuntimeError("The specified project and run must be active. Check status.")
        message = f"{token} {frames} {mask:x}"
        if extended:
            try:
                sdk = json.loads(transport.read_remote(project, f"runs/{run}/sdk.json", limit=1024))
            except FileNotFoundError as e:
                raise RuntimeError("Wait for pb_input or rebuild the port with the 0.3 SDK.") from e
            if sdk.get("input") != 2:
                raise RuntimeError("This port does not support analog and touch input")
            message += " " + " ".join(map(str, (*values, current["uptime_ms"] + int(timeout*1000))))
        with tempfile.TemporaryDirectory(prefix="pb-step-") as work:
            source = Path(work) / "input.txt"
            source.write_bytes((message + "\n").encode("ascii"))
            diagnostics.record(run, "step", project=project, snapshot=token, buttons=list(buttons),
                               frames=frames, left=left, right=right, touch=touch, to=to)
            transport.command("put", project, f"pb-{run}.cmd", source)
        remote = f"runs/{run}/{token}.ppm"
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            try:
                output = transport.read_remote(project, remote, limit=1920*1080*3+128)
                break
            except FileNotFoundError:
                with transport.lock():
                    latest = transport.state()
                if latest.get("run") != run or latest.get("phase") != "running":
                    raise RuntimeError(f"Test ended before the frame was available. Check {remote}.")
                time.sleep(.15)
        else:
            raise TimeoutError(f"No reply. Input may have been applied. Check {remote} before retrying.")
    image = reports.save_frame(run, token, output, "step")
    diagnostics.record(run, "frame", project=project, snapshot=token)
    return dict(project=project, run=run, buttons=list(buttons), frames=frames, snapshot=token,
                png=str(image), remote=remote)


def replay(project, run, source_run, count=10):
    """Replay confirmed requests once, only in a distinct test of the same project."""
    if not PROJECT.fullmatch(project) or not ID.fullmatch(run) or not ID.fullmatch(source_run):
        raise ValueError("Invalid project or run")
    if source_run == run or type(count) is not int or not 1 <= count <= 100:
        raise ValueError("Choose a different source run and a count in 1..100")
    for selected in (source_run, run):
        request = reports.artifact(selected, "request.json")
        if request.stat().st_size > 32768:
            raise ValueError("Invalid cached request")
        spec = json.loads(request.read_text(encoding="utf-8"))
        if spec.get("project") != project or spec.get("run") != selected:
            raise ValueError("Replay requires two runs of the same project")
    steps = diagnostics.steps(source_run)
    if not steps:
        raise ValueError("No confirmed steps in the source run")
    results = []
    with transport.lock(wait=False, name="replay.lock"):
        for item in steps[:count]:
            try:
                result = step(project, run, **item)
            except (OSError, RuntimeError, ValueError) as err:
                raise RuntimeError(f"Replay stopped after {len(results)} confirmations. "
                                   f"Inspect the run before retrying. {err}") from err
            results.append(result["snapshot"])
    return dict(project=project, run=run, source_run=source_run, available=len(steps),
                confirmed=len(results), snapshots=results)
