"""One input and one correlated frame at a time, scoped to a running SDK build."""
from pathlib import Path
import secrets
import tempfile
import time

from . import reports, transport
from .protocol import ID, PROJECT

BUTTONS = "A B X Y STICKL STICKR L R ZL ZR PLUS MINUS LEFT UP RIGHT DOWN".split()


def mask_for(buttons):
    mask = 0
    for button in buttons:
        if button.upper() not in BUTTONS:
            raise ValueError(f"Unknown button {button}. Choose from {', '.join(BUTTONS)}.")
        mask |= 1 << BUTTONS.index(button.upper())
    return mask


def step(project, run, buttons=(), frames=1, timeout=30):
    if not PROJECT.fullmatch(project) or not ID.fullmatch(run) or not 1 <= frames <= 600:
        raise ValueError("Check project, run ID and frame count (1..600)")
    mask = mask_for(buttons)
    token = secrets.token_hex(16)
    with transport.lock(wait=False, name="step.lock"):
        with transport.lock():
            current = transport.state()
        if (current.get("project"), current.get("run"), current.get("phase")) != (project, run, "running"):
            raise RuntimeError("The specified project and run must be active. Check status.")
        with tempfile.TemporaryDirectory(prefix="pb-step-") as work:
            source = Path(work) / "input.txt"
            source.write_text(f"{token} {frames} {mask:x}\n", encoding="ascii")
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
    target = reports.artifact(run, f"{token}.ppm")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(output)
    png = reports.frame_png(run, token)
    image = target.with_suffix(".png")
    image.write_bytes(png)
    return dict(project=project, run=run, buttons=list(buttons), frames=frames, snapshot=token,
                png=str(image), remote=remote)
