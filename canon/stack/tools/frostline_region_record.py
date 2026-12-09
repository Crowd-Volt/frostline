"""Track one screen region on the recorder's app clock and render its frames."""

import argparse
import hashlib
import json
import math
import os
import shutil
import subprocess
from bisect import bisect_right
from collections.abc import Callable
from itertools import pairwise
from pathlib import Path
from typing import Any

import frostline_motion as motion
import frostline_record as record

MAX_STRIP_PIXELS = 1_125_000  # About 1,500 Claude image tokens at pixels / 750.
MAX_CROP_PIXELS = 4_000_000
MARGIN = 6
# The kit's front: `frostline record analyze` is the one motion analysis (the Go analyzer); a region take asks it for its moves.
FRONT = (
    Path(__file__).resolve().parents[2]
    / "libexec/frostline-client/frostline-linux-arm64"
)
ANALYZE_TIMEOUT_S = 120


class RegionError(ValueError):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


def add_watch_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "target",
        metavar="TARGET",
        help="what to watch: an accessibility label or identifier, or a fixed rectangle X,Y,W,H in points",
    )
    parser.add_argument(
        "--during",
        required=True,
        metavar="STEPS",
        help='the screen commands to run while watching, one after the other, separated by ";" (1 to 12; tap, type, key, swipe, '
        'gesture (a plan only as --plan-json), wait), e.g. --during \'tap "Settings"; wait "General"\'',
    )
    parser.add_argument(
        "--frames",
        type=int,
        default=8,
        help="2 to 12 evenly spaced samples (default 8)",
    )
    parser.add_argument(
        "--scale",
        choices=("1", "native"),
        default="1",
        help="native crops need a smaller region or fewer samples",
    )
    parser.add_argument(
        "--out",
        metavar="DIR",
        help="keep the contact strip (strip.png) and the measured evidence (watch.json) in this directory, which is made as you",
    )
    parser.add_argument(
        "--video",
        action="store_true",
        help="also keep the watched window as video.mp4 in --out (video.mkv where ffmpeg is not installed)",
    )


def point_rect(value: object) -> tuple[float, ...]:
    if isinstance(value, dict) and set(value) == {"x", "y", "w", "h"}:
        values = [value[key] for key in ("x", "y", "w", "h")]
    elif isinstance(value, str):
        try:
            values = [float(part) for part in value.split(",")]
        except ValueError:
            values = []
    else:
        values = []
    if (
        len(values) != 4
        or any(type(v) not in (int, float) or not -8192 <= v <= 8192 for v in values)
        or any(v <= 0 for v in values[2:])
    ):
        raise RegionError(
            "usage",
            "rectangle uses finite x, y, w and h in points with a positive size",
        )
    return tuple(values)


def target_args(value: object) -> list[str]:
    if isinstance(value, dict):
        if set(value) == {"rect"}:
            value = value["rect"]
        if isinstance(value, dict) and set(value) in ({"label"}, {"id"}):
            value = next(iter(value.values()))
        else:
            return ["--rect=" + ",".join(map(str, point_rect(value)))]
    if (
        isinstance(value, str)
        and 0 < len(value) <= 240
        and all(ord(ch) >= 32 for ch in value)
    ):
        return ["--element=" + value]
    raise RegionError("usage", "target is a label, identifier or point rectangle")


def find_layer(export: motion.Motion, element: str | None) -> int:
    if element is None:
        raise RegionError("usage", "a tracked recording needs an element")
    if element.startswith("#") and element[1:].isdecimal():
        lid = int(element[1:])
        if lid in export.changes:
            return lid
        raise RegionError("not-found", "the requested motion layer was absent")
    want = motion.fold(element)
    hits = {
        lid
        for lid, layer in export.layers.items()
        if lid in export.changes
        and any(
            motion.fold(layer[key]) == want
            for key in ("ai", "ax", "tx", "n")
            if layer.get(key)
        )
    }
    outer = [lid for lid in hits if not motion._has_ancestor_in(export, lid, hits)]
    if len(outer) == 1:
        return outer[0]
    nodes = (export.tree_start or {}).get("nodes", [])
    matches = [
        node["f"]
        for node in nodes
        if node.get("f")
        and any(
            motion.fold(node[k]) == want for k in ("id", "label", "text") if node.get(k)
        )
    ]
    if len(matches) == 1:
        frame = matches[0]
        scores = []
        for lid in outer or export.changes:
            values = motion.value_at(export, lid, export.frames[0][1])
            if values:
                scores.append((motion.iou(frame, values[:4]), lid))
        scores.sort(reverse=True)
        if (
            scores
            and scores[0][0] >= 0.5
            and (len(scores) == 1 or scores[0][0] > scores[1][0] + 0.05)
        ):
            return scores[0][1]
    if outer or len(matches) > 1:
        raise RegionError(
            "ambiguous",
            "several visible layers match the target; use its motion layer ID",
        )
    raise RegionError("not-found", "the target has no tracked motion layer")


def layer_geometry(
    export: motion.Motion, lid: int, epoch: float, rows: list[dict[str, Any]]
) -> list[tuple[float, ...] | None]:
    series = export.series(lid)
    ticks = [t for t, _ in series]
    positions = []
    for row in rows:
        at = epoch + row["t_ms"] / 1000
        index = bisect_right(ticks, at) - 1
        if index < 0 and export.changes[lid][0][0] == 0 and ticks[0] - at < 0.15:
            index = (
                0  # The pre-roll can precede the first observer sample by one frame.
            )
        values = series[index][1] if index >= 0 else None
        positions.append(
            tuple(values[:4])
            if values and all(math.isfinite(v) for v in values[:4])
            else None
        )
    return positions


def analyzed(export: motion.Motion, *words: str) -> dict[str, Any]:
    """`frostline record analyze` of the take's export, run here as the caller: a missing front or a refusal fails the take"""
    if not os.access(FRONT, os.X_OK):
        raise RegionError(
            "unsupported",
            f"the kit's front {FRONT} is missing, and record --element reads the region's moves with it (frostline update)",
        )
    argv = [str(FRONT), "record", "analyze", str(export.dir), *words, "--json"]
    try:
        done = subprocess.run(
            argv, capture_output=True, text=True, timeout=ANALYZE_TIMEOUT_S, check=False
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        raise RegionError(
            "tracking", f"record analyze did not answer: {error}"
        ) from error
    lines = done.stdout.strip().splitlines()
    try:
        reply = json.loads(lines[-1]) if lines else None
    except ValueError:
        reply = None
    if (
        done.returncode != 0
        or not isinstance(reply, dict)
        or reply.get("ok") is not True
    ):
        said = reply.get("message") if isinstance(reply, dict) else None
        said = said or done.stderr.strip()[-400:] or f"exit {done.returncode}"
        raise RegionError("tracking", f"record analyze {' '.join(words)}: {said}")
    return reply


def region_summary(
    export: motion.Motion, lid: int, positions: list[tuple[float, ...] | None]
) -> dict[str, Any]:
    element = f"#{lid}"
    moves = analyzed(export, "--element", element, "--channel", "cx,cy,w,h,opacity")[
        "moves"
    ][:12]
    hitches = analyzed(export, "--stutter", "--element", element)
    held = {frame["t_s"] for frame in hitches.get("element_held_frames", [])}
    return {
        "layer": lid,
        "from": positions[0],
        "to": positions[-1],
        "tracking_gaps": sum(box is None for box in positions),
        "moves": moves,
        "held_frames": len(held),
        "missed_app_ticks": hitches.get("missed_total"),
    }


def rect_motion(
    export: motion.Motion | None,
    rect: tuple[float, ...],
    epoch: float | None,
    rows: list[dict[str, Any]],
) -> dict[str, Any]:
    untracked = {"moves": [], "tracking_gaps": len(rows)}
    if export is None:
        return dict(untracked, no_track_reason="no layer export for this rectangle")
    if epoch is None:
        return dict(
            untracked,
            no_track_reason="no shared presentation clock for the layer export",
        )
    start, end = (epoch + rows[i]["t_ms"] / 1000 for i in (0, -1))
    best_id, best_score = None, 0.0
    for lid, changes in export.changes.items():
        score = 0.0
        for (_, before), (index, after) in pairwise(changes):
            if (
                before is None
                or after is None
                or not start <= export.frames[index][1] <= end
            ):
                continue
            overlap = max(
                (
                    motion.iou(rect, box[:4])
                    for box in (before, after)
                    if box[5] > 0.01 and not box[11]
                ),
                default=0.0,
            )
            distance = sum(
                abs(a - b) for a, b in zip(before[:4], after[:4], strict=True)
            )
            score += overlap * (distance + 100 * abs(before[4] - after[4]))
        if score > best_score:
            best_id, best_score = lid, score
    if best_id is None:
        return dict(
            untracked,
            no_track_reason="no moving layer intersected the rectangle during the take",
        )
    result = region_summary(
        export, best_id, layer_geometry(export, best_id, epoch, rows)
    )
    result["moves"] = [
        move
        for move in result["moves"]
        if start <= export.t0 + move["measured"]["first_moved_s"] <= end
    ]
    if not result["moves"]:
        result["no_track_reason"] = (
            "the tracked layer had no measurable move during the take"
        )
    return result


def nearest(raw: bytes, width: int, height: int, to_w: int, to_h: int) -> bytes:
    if (width, height) == (to_w, to_h):
        return raw
    offsets = [(x * width // to_w) * 4 for x in range(to_w)]
    dest = bytearray()
    for y in range(to_h):
        start = y * height // to_h * width * 4
        dest.extend(b"".join(raw[start + x : start + x + 4] for x in offsets))
    return bytes(dest)


def crop_frame(
    path: Path,
    box: tuple[float, ...] | None,
    src_scale: int,
    scale: int,
    out_w: int,
    out_h: int,
) -> bytes:
    canvas = motion.Canvas(out_w, out_h, (0, 0, 0, 255))
    if box is None:
        return bytes(canvas.px)
    width, height, raw = motion.png_read(path)
    x, y, w, h = box
    sx = math.floor((x + w / 2 - out_w / 2 / scale) * src_scale)
    sy = math.floor((y + h / 2 - out_h / 2 / scale) * src_scale)
    src_w = round(out_w * src_scale / scale)
    src_h = round(out_h * src_scale / scale)
    for iy in range(out_h):
        py = sy + iy * src_h // out_h
        if not 0 <= py < height:
            continue
        if src_scale == scale:
            left, right = max(0, sx), min(width, sx + src_w)
            if right > left:
                dest = (iy * out_w + left - sx) * 4
                canvas.px[dest : dest + (right - left) * 4] = raw[
                    (py * width + left) * 4 : (py * width + right) * 4
                ]
            continue
        for ix in range(out_w):
            px = sx + ix * src_w // out_w
            if 0 <= px < width:
                dest = (iy * out_w + ix) * 4
                canvas.px[dest : dest + 4] = raw[
                    (py * width + px) * 4 : (py * width + px + 1) * 4
                ]
    return bytes(canvas.px)


def crop_take(
    private: Path,
    output: Path,
    *,
    element: str | None = None,
    rect: tuple[float, ...] | None = None,
    export: motion.Motion | None = None,
    native: bool = False,
    summary: dict[str, Any] | None = None,
) -> dict[str, Any]:
    meta, rows = motion.record_frames(private)
    if not rows:
        raise RegionError("no-frames", "the recorder captured no frames")
    capture = summary or meta
    src_scale = int(meta.get("scale") or 1)
    scale = src_scale if native else 1
    width, height = int(meta["width"]), int(meta["height"])
    if rect:
        if motion.iou(rect, [0, 0, width / src_scale, height / src_scale]) <= 0:
            raise RegionError(
                "not-found", "the rectangle is outside the recorded screen"
            )
        positions, margin = [rect] * len(rows), 0
        summary = rect_motion(export, rect, motion._rec_epoch_s(meta, rows), rows)
        summary.update({"from": rect, "to": rect})
    else:
        if export is None:
            raise RegionError("unsupported", "the motion layer export is unavailable")
        epoch = motion._rec_epoch_s(meta, rows)
        if epoch is None:
            raise RegionError(
                "clock",
                "the recording and motion export need a shared presentation clock",
            )
        lid = find_layer(export, element)
        positions, margin = layer_geometry(export, lid, epoch, rows), MARGIN
        if not any(positions):
            raise RegionError(
                "not-found", "the target layer did not intersect the recording window"
            )
        summary = region_summary(export, lid, positions)
    out_w, out_h = [
        max(
            1,
            math.ceil(
                (max(box[index] for box in positions if box) + 2 * margin) * scale
            ),
        )
        for index in (2, 3)
    ]
    if out_w * out_h > MAX_CROP_PIXELS or not any(
        box and box[2] > 0 and box[3] > 0 for box in positions
    ):
        raise RegionError(
            "budget", "region exceeds the crop limit; choose a smaller target"
        )
    frames = output / "frames"
    frames.mkdir()
    fingerprints = set()
    for row, box in zip(rows, positions, strict=True):
        name = f"{row['i']:06d}.png"
        raw = crop_frame(private / "frames" / name, box, src_scale, scale, out_w, out_h)
        fingerprints.add(hashlib.blake2s(raw, digest_size=8).digest())
        motion.png_write(frames / name, out_w, out_h, raw)
    for name in ("frames.ffconcat", "timestamps.txt"):
        shutil.copyfile(private / name, output / name)
    result = {
        "width": out_w,
        "height": out_h,
        "scale": scale,
        "region": summary,
        "still": len(fingerprints) == 1 and not summary["moves"],
        "capture_ended_by": capture.get("ended_by"),
    }
    meta["time_scale"] = capture.get("time_scale", meta.get("time_scale"))
    meta["pace"] = capture.get("pace", meta.get("pace"))
    meta.update(result)
    (output / "frames.json").write_text(json.dumps(meta))
    return result


def contact_strip(
    take: Path,
    count: int,
    native: bool,
    max_bytes: int,
    expected_end: tuple[float, ...] | None = None,
) -> tuple[dict[str, Any], bytes]:
    meta, rows = motion.record_frames(take)
    if not rows:
        raise RegionError("no-frames", "the recorder captured no frames")
    start = float(rows[0]["t_ms"])
    stop = max(float(rows[-1]["t_ms"]), float(meta.get("window_ms") or 0))
    if stop <= start:
        raise RegionError("no-frames", "the take has no elapsed app time")
    times = [round(start + (stop - start) * i / (count - 1), 3) for i in range(count)]
    if len(set(times)) != count:
        raise RegionError("no-frames", "the take is too short for distinct time stamps")
    ticks = [row["t_ms"] for row in rows]
    picks = [rows[max(0, bisect_right(ticks, ms) - 1)] for ms in times]
    width, height = meta["width"], meta["height"]
    cols, lines = min(4, count), math.ceil(count / 4)
    tile_w, tile_h = width, height
    factor = 1.0
    while True:
        cell_w = max(tile_w, 72)
        w = cols * (cell_w + 4) + 4
        h = lines * (tile_h + 18) + 4
        if w * h <= MAX_STRIP_PIXELS:
            canvas = motion.Canvas(w, h, (22, 22, 24, 255))
            for i, (ms, row) in enumerate(zip(times, picks, strict=True)):
                _, _, rgba = motion.png_read(take / "frames" / (f"{row['i']:06d}.png"))
                x, y = 4 + i % cols * (cell_w + 4), 4 + i // cols * (tile_h + 18)
                canvas.blit(
                    x, y, tile_w, tile_h, nearest(rgba, width, height, tile_w, tile_h)
                )
                canvas.text(
                    x,
                    y + tile_h + 3,
                    f"{round(ms, 1):g} ms",
                    (242, 242, 242, 255),
                    scale=1,
                )
            png = record.png(bytes(canvas.px), w, h, level=6)
            if len(png) <= max_bytes:
                break
        if native or factor < 0.18:
            raise RegionError(
                "budget",
                "strip exceeds its image budget; choose a smaller target or fewer frames",
            )
        factor *= 0.8
        tile_w, tile_h = max(1, round(width * factor)), max(1, round(height * factor))
    summary = meta.get("region", {})
    end = summary.get("to")
    timescale = meta.get("time_scale") or 1
    if isinstance(timescale, dict):
        timescale = timescale.get("n", 1)
    pace = meta.get("pace") or {}
    expected, basis = pace.get("expected"), pace.get("line")
    if expected is None:
        expected = round((stop - start) * 60 / 1000)
        basis = "60 Hz presentation opportunities over the capture window, including idle time"
    result = {
        "ok": True,
        "frames": count,
        "times_ms": times,
        "present_times_ms": [row["t_ms"] for row in picks],
        "time_scale": timescale,
        "clock": meta.get("clock"),
        "window_ms": round(stop - start, 3),
        "presented": meta.get("presented"),
        "expected_presented": expected,
        "presentation_basis": basis,
        "frame_exact": False,
        "missed_presentations": meta.get("missed"),
        "held_strip_samples": count - len({row["i"] for row in picks}),
        "capture_ended_by": meta.get("capture_ended_by"),
        "image": {
            "w": w,
            "h": h,
            "pixel_scale": round(meta["scale"] * factor, 3),
            "claude_tokens": math.ceil(w * h / 750),
        },
        "motion": summary,
        "ended_where_expected": (
            all(abs(a - b) <= 2 for a, b in zip(end, expected_end, strict=True))
            if end and expected_end
            else None
        ),
    }
    return result, png


def add_parser(
    sub: argparse._SubParsersAction, ex: Callable[..., dict[str, Any]]
) -> None:
    add_watch_arguments(
        sub.add_parser(
            "watch",
            help="observe a changing region and return a timestamped contact strip",
            **ex("frostline watch Card --during 'tap Settings' --out /tmp/watch1"),
        )
    )
