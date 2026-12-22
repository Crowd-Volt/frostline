"""Normalize checkpoint observations without filling gaps in the captured evidence."""

from __future__ import annotations

import bisect
import math

from .schema import SchemaError, finite_number

DISPLAY_FIELDS = {"present_gen", "frame_age_ms", "scale", "viewport"}


def display_evidence(raw):
    if not isinstance(raw, dict) or raw.keys() != DISPLAY_FIELDS:
        raise SchemaError("malformed display receipt")
    generation, age, scale, viewport = (raw[key] for key in ("present_gen", "frame_age_ms", "scale", "viewport"))
    if type(generation) is not int or generation <= 0 or not finite_number(age) or age < 0:
        raise SchemaError("invalid present generation or frame age")
    if (type(scale) is not int or scale not in (1, 2, 3) or not isinstance(viewport, list) or len(viewport) != 2
            or any(type(value) is not int or value <= 0 for value in viewport)):
        raise SchemaError("invalid display scale or viewport")
    return {"present_generation": generation, "frame_age_ms": age, "scale": scale, "viewport": viewport}


def motion_evidence(raw):
    """Require a baseline, measured movement, and a stable recorded terminal segment."""
    event = raw.get("event_s")
    samples = raw.get("samples")
    keys = ("t", "x", "y", "opacity")
    if not finite_number(event) or not isinstance(samples, list) or not 4 <= len(samples) <= 240:
        raise SchemaError("missing motion event or frame samples")
    if any(not isinstance(sample, dict) or not all(finite_number(sample.get(key)) for key in keys)
           or not 0 <= sample["opacity"] <= 1 for sample in samples):
        raise SchemaError("invalid motion sample")
    times = [sample["t"] - event for sample in samples]
    if any(b <= a for a, b in zip(times, times[1:])):
        raise SchemaError("motion frame times are not strictly increasing")
    start = bisect.bisect_left(times, 0)
    if not 0 < start < len(times) or times[start - 1] < -0.1 or times[-1] < 0.9:
        raise SchemaError("motion capture does not bracket event and terminal hold")
    if any(b - a > 0.10 for a, b in zip(times[start - 1:], times[start:])):
        raise SchemaError("motion frame gap exceeds 100 ms")

    def changed(left, right):
        return math.hypot(left["x"] - right["x"], left["y"] - right["y"]) > 0.5 or abs(left["opacity"] - right["opacity"]) > 0.01

    onset = next((i for i in range(start, len(samples)) if changed(samples[i], samples[start - 1])), None)
    if onset is None:
        raise SchemaError("motion target never moved")
    last_moving = next(i for i in range(len(samples) - 1, onset - 1, -1) if (
        changed(samples[i - 1], samples[-1]) or i == onset
    ))
    if times[-1] - times[last_moving] < 0.10:
        raise SchemaError("motion terminal hold shorter than 100 ms")

    # Compare both captures on the same event-relative grid, preserving onset and settle from the raw timestamps.
    trajectory = []
    for index in range(55):
        t = index / 60
        right = bisect.bisect_left(times, t)
        left = right - 1
        mix = (t - times[left]) / (times[right] - times[left])
        trajectory.append({"t": t, **{
            key: samples[left][key] + mix * (samples[right][key] - samples[left][key]) for key in keys[1:]
        }})
    return {"onset_s": times[onset], "settle_s": times[last_moving], "samples": trajectory}
