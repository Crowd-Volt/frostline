"""The fingers in a recording's video (`record --video --touches`).

A Watch asks the phone to note its touches while a take runs: it makes FRAMES/frostline-touches, the phone's input thread adds a line for each
touch that reached the app (runtime/arm-iohid-transport/touch_log.h), and the file goes when the take ends. draw() then puts a dot into the
finished video wherever a finger was. Standard library and ffmpeg."""

import contextlib
import math
import os
from collections.abc import Callable
from pathlib import Path
from types import ModuleType
from typing import Any, NamedTuple, Self

import frostline_openat as OA
import frostline_runs as FRU

LOG = "frostline-touches"
LOG_MAX = 16 << 20  # FL_TOUCH_LOG_MAX: the phone stops there
FINGERS = 5
DOWN, MOVE, UP = 0, 1, 2
DOT_PT = 40.0
SHOWN_MS = 200.0  # a tap's finger is down for 50 ms; a person needs longer to see it
FPS = 60
AWAY = -9999


class Touch(NamedTuple):
    ns: int  # the device's clock, as a frame's present_ns
    finger: int
    phase: int
    x: float  # points of the upright screen
    y: float


def parse(raw: bytes) -> list[Touch]:
    """the phone's lines; what is not one (the file is the guest's to write) is left out"""
    out = []
    for line in raw.splitlines():
        row = line.split()
        with contextlib.suppress(ValueError, TypeError):
            t = Touch(*(int(v) for v in row[:3]), *(float(v) for v in row[3:]))  # type: ignore[call-arg]
            sane = (
                math.isfinite(t.x)
                and math.isfinite(t.y)
                and max(abs(t.x), abs(t.y)) < 1e5
            )
            if (
                sane
                and 0 <= t.finger < FINGERS
                and t.phase in (DOWN, MOVE, UP)
                and 0 <= t.ns < 1 << 63
            ):
                out.append(t)
    return sorted(out, key=lambda t: t.ns)


class Watch:
    """the phone notes its touches inside this block; `touches` has them after it"""

    def __init__(self, frames: str | os.PathLike[str]) -> None:
        self.path = Path(frames) / LOG
        self.touches: list[Touch] = []

    def __enter__(self) -> Self:
        OA.write_beneath(self.path.parents[1], self.path, b"", 0o600)
        return self

    def __exit__(self, *_: object) -> None:
        self.touches = parse(FRU.read_guest_file(self.path, LOG_MAX + 4096))
        with contextlib.suppress(OSError):
            OA.unlink_beneath(self.path.parents[1], self.path)


def shown(
    touches: list[Touch], zero_ns: int, seconds: float
) -> dict[int, list[tuple[float, float, float] | tuple[float, None, None]]]:
    """by finger: from which second of the video its dot is where, None when it goes. A dot stays SHOWN_MS at least"""
    out: dict[int, list[Any]] = {}
    down: dict[int, float] = {}
    for t in touches:
        at, rows = (t.ns - zero_ns) / 1e9, out.setdefault(t.finger, [])
        if at >= seconds:
            break
        if rows and rows[-1][1] is None and rows[-1][0] > at:
            rows.pop()  # down again before the last dot was to go
        if t.phase == DOWN or t.finger not in down:
            down[t.finger] = at
        rows.append((max(0.0, at), t.x, t.y))
        if t.phase == UP:
            rows.append((max(0.0, at, down.pop(t.finger) + SHOWN_MS / 1e3), None, None))
    # what ended before the video began leaves nothing
    return {
        finger: rows
        for finger, rows in out.items()
        if any(r[1] is not None for r in rows) and rows[-1][0] > 0
    }


def dot(size: int) -> bytes:
    """a round mark of SIZE pixels, RGBA: grey that lets the screen through, with a light and a dark ring, seen on any colour"""
    px, mid, unit = bytearray(size * size * 4), (size - 1) / 2, size / DOT_PT
    for y in range(size):
        for x in range(size):
            r = (
                size / 2 - math.hypot(x - mid, y - mid)
            ) / unit  # points inside the edge
            grey, alpha = (40, 110) if r < 1 else (255, 230) if r < 3 else (128, 110)
            edge = min(1.0, max(0.0, r * unit + 0.5))
            at = (y * size + x) * 4
            px[at : at + 4] = bytes((grey, grey, grey, round(alpha * edge)))
    return bytes(px)


def draw(
    out: Path,
    touches: list[Touch],
    zero_ns: int,
    seconds: float,
    scale: float,
    record: ModuleType,
    redact: Callable[[Any], Any] = lambda v: v,
) -> dict[str, Any]:
    """the dots of TOUCHES in OUT's finished video, whose second 0 is ZERO_NS and whose pixels are SCALE to a point. The video then has 60
    frames a second: a finger moves also while the screen does not. What the summary says; a video that cannot be drawn on stays as it was"""
    fingers = shown(touches, zero_ns, seconds)
    said: dict[str, Any] = {
        "touches": sum(
            t.phase == DOWN and 0 <= t.ns - zero_ns < seconds * 1e9 for t in touches
        ),
        "drawn": bool(fingers),
    }
    if not fingers:
        return said | {"why": "no finger touched the screen during this take"}
    size = max(8, round(DOT_PT * scale))
    commands = []
    for slot, rows in fingers.items():
        for at, x, y in rows:
            left, top = (
                (AWAY, AWAY)
                if x is None or y is None
                else (round(x * scale - size / 2), round(y * scale - size / 2))
            )
            commands.append(
                (at, f"{at:.4f} overlay@f{slot} x {left}, overlay@f{slot} y {top};")
            )
    marks, script = out / "touch.png", out / "touch.cmd"
    chain = [
        f"[in]fps={FPS},tpad=stop=-1:stop_mode=clone,trim=end={seconds:.4f},sendcmd=f={script.name}[v0]"
    ]
    slots = sorted(fingers)
    chain.append(
        f"movie={marks.name},format=rgba,split={len(slots)}"
        + "".join(f"[d{s}]" for s in slots)
    )
    for i, slot in enumerate(slots):
        to = "out" if i == len(slots) - 1 else f"v{i + 1}"
        chain.append(
            f"[v{i}][d{slot}]overlay@f{slot}=x={AWAY}:y={AWAY}:format=auto:eof_action=repeat[{to}]"
        )
    try:
        marks.write_bytes(record.png(dot(size), size, size, alpha=True))
        script.write_text(
            "\n".join(line for _, line in sorted(commands, key=lambda c: c[0])) + "\n"
        )
        argv = [
            record.ffmpeg() or "ffmpeg",
            "-v",
            "error",
            "-y",
            "-i",
            record.VIDEO,
            "-vf",
            ";".join(chain),
            "-c:a",
            "copy",
        ]
        argv += [
            "-c:v",
            "libx264",
            "-preset",
            "veryfast",
            "-crf",
            "16",
            "-bf",
            "0",
            "-level:v",
            "5.2",
            "-pix_fmt",
            "yuv420p",
        ]
        why = record.write_video(
            argv + record.VIDEO_COLOUR_TAGS + record.MP4_FINAL, out, redact
        )
    except OSError as e:
        why = str(redact(str(e)))
    finally:
        for path in (marks, script):
            path.unlink(missing_ok=True)
    return (
        said
        if why is None
        else said | {"drawn": False, "why": f"the video has no fingers in it: {why}"}
    )
