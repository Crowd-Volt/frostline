"""Convert ParityLabHarness steps and snapshots into scorer evidence."""

from __future__ import annotations

import json
import os
import re
import struct
from pathlib import Path
from typing import Any

from .observations import display_evidence, motion_evidence
from .schema import SchemaError, load_json_file, sha256_file
from .scorer import oracle_index_sha256

# The harness records the raw XCUIElementType enum.
CONTAINER_TYPES = {2: "application", 4: "window"}
OBSERVER_FIELDS = {
    "scale", "viewport", "present_generation", "frame_age_ms", "frame_stale",
    "motion", "data_media", "performance",
}


def _app_ax(nodes):
    """Scope to app AX while preserving hosted content and keyboard windows."""
    if any(type(node.get("i")) is not int or type(node.get("p")) is not int for node in nodes):
        return nodes
    windows = {
        node["i"] for node in nodes
        if node.get("type_raw") == 4 and node.get("d") == 1 and not (node.get("id") or node.get("label"))
        and isinstance(node.get("frame"), list) and len(node["frame"]) == 4
        and node["frame"][:2] == [0, 0] and isinstance(node["frame"][3], (int, float)) and 0 < node["frame"][3] < 60
    }
    for window in windows:
        descendants = {window}
        clock = wifi = False
        for node in nodes:
            if node.get("p") not in descendants:
                continue
            descendants.add(node["i"])
            wifi |= bool(re.fullmatch(r"\d+ of \d+ Wi-Fi bars", str(node.get("id", ""))))
            clock |= bool(re.fullmatch(r"\d+:\d{2}\s[AP]M", str(node.get("label", ""))))
        if clock and wifi:
            return [node for node in nodes if node.get("i") not in descendants]
    return nodes


def _verify_png_geometry(png, display):
    with png.open("rb") as stream:
        header = stream.read(24)
    if len(header) != 24 or header[:16] != b"\x89PNG\r\n\x1a\n\x00\x00\x00\x0dIHDR":
        raise SchemaError("display receipt is paired with an invalid PNG header")
    if list(struct.unpack(">II", header[16:])) != [value * display["scale"] for value in display["viewport"]]:
        raise SchemaError("display receipt scale or viewport disagrees with PNG dimensions")


def expected_receipts(step):
    required = list(step.get("expect", []))
    required.extend("value:" + key for key in step.get("expect_values", {}))
    if step.get("expect_in") == "safari-service":
        required.append("safari.dismiss_control")
    return required


def adapt_harness(
    capture: Path,
    steps: dict[str, Any],
    manifest: dict[str, Any],
    *,
    shard: str | None,
    output_root: Path,
    observations: dict[str, Any] | None = None,
    oracle: bool = False,
) -> dict[str, Any]:
    """Adapt one shard, joining only explicitly recorded observer data by step name."""
    if shard is not None and shard not in {item["id"] for item in manifest["shards"]}:
        raise SchemaError(f"unknown harness shard: {shard}")
    probes = {item["id"]: item for item in manifest["probes"]}
    output = {"shards": {shard: {"ok": True}} if shard else {}, "probes": {}}
    pending = steps.get("steps")
    if not isinstance(pending, list) or not pending:
        raise SchemaError("harness needs a non-empty steps list")
    observations = {} if observations is None else observations
    try:
        with (capture / "steps.jsonl").open(encoding="utf-8") as stream:
            rows = [json.loads(line) for line in stream if line.strip()]
    except (OSError, ValueError, RecursionError) as exc:
        raise SchemaError(f"cannot read harness steps.jsonl: {exc}") from exc
    if len(rows) != len(pending):
        raise SchemaError("harness step count differs from the flow")

    health_key = shard or "unsharded"
    seen: set[str] = set()
    for step, row in zip(pending, rows):
        if not isinstance(step, dict) or not isinstance(row, dict):
            raise SchemaError("harness step and flow entries must be objects")
        name, pid = step.get("name"), step.get("probe")
        if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9_-]+", name) or name in seen:
            raise SchemaError(f"invalid or duplicate harness step: {name!r}")
        seen.add(name)
        if (row.get("step"), row.get("do"), row.get("app")) != (name, step.get("do", "wait"), steps.get("app")):
            raise SchemaError(f"harness row does not match flow step {name}")
        if "probe" in row and row["probe"] != pid:
            raise SchemaError(f"harness probe does not match flow step {name}")
        if type(row.get("ok")) is not bool:
            raise SchemaError(f"harness step {name} is missing its action outcome")
        if pid is None:
            if not row["ok"]:
                output["shards"][health_key] = {"ok": False, "reason": f"setup_step_failed:{name}"}
            continue
        if pid not in probes or (shard and shard not in [probes[pid]["shard"], *probes[pid].get("extra_shards", [])]):
            raise SchemaError(f"harness step {name} uses probe {pid!r} outside shard {shard}")
        if step.get("capture", True) is False:
            if not row["ok"]:
                output["shards"][health_key] = {"ok": False, "reason": f"uncaptured_step_failed:{name}"}
            continue

        probe = output["probes"].setdefault(pid, {"checkpoints": []})
        cp: dict[str, Any] = {"id": name, "action_ok": row["ok"]}
        if "channels" in step:
            channels = step["channels"]
            if not isinstance(channels, list) or not channels or any(
                channel not in probes[pid]["required_channels"] for channel in channels
            ):
                raise SchemaError(f"invalid channel selection for harness step {name}")
            cp["channels"] = channels
        if row.get("why"):
            cp["why"] = row["why"]
        if "expect" in row:
            receipts = row["expect"]
            if not isinstance(receipts, dict) or any(type(value) is not bool for value in receipts.values()):
                raise SchemaError(f"harness step {name} has malformed expectation receipts")
            cp["action_receipts"] = receipts

        missing = sorted(key for key in expected_receipts(step) if cp.get("action_receipts", {}).get(key) is not True)
        if missing:
            cp["action_ok"] = False
            cp["why"] = "; ".join(filter(None, [cp.get("why"), "missing_receipt:" + ",".join(missing)]))

        if row.get("tree") == f"{name}.tree.json":
            tree, _ = load_json_file(capture / row["tree"], "harness snapshot")
            nodes = tree.get("nodes")
            if (tree.get("step"), tree.get("app"), tree.get("bundle")) != (name, steps.get("app"), steps.get("bundle")):
                raise SchemaError(f"harness snapshot does not match flow step {name}")
            if not isinstance(nodes, list) or not nodes or any(not isinstance(n, dict) for n in nodes):
                raise SchemaError(f"harness snapshot {name} has no AX nodes")
            if steps.get("bundle") == "dev.frostline.parity.lab":
                nodes = _app_ax(nodes)
            cp["ax_nodes"] = [
                dict(node, type=CONTAINER_TYPES.get(node.get("type_raw"), node.get("type", "")))
                for node in nodes
            ]

        if row.get("png") == f"{name}.png":
            png = capture / row["png"]
            if png.is_file():
                cp["png"] = os.path.relpath(png.resolve(), output_root.resolve())
                if oracle:
                    cp["png_sha256"] = sha256_file(png)

        fields = observations.get(name, {})
        if not isinstance(fields, dict) or fields.keys() - OBSERVER_FIELDS:
            raise SchemaError(f"unexpected observer field for harness step {name}")
        cp.update(fields)
        display_file = capture / f"{name}.display.json"
        if "display" in row or display_file.is_file():
            try:
                if "png" not in cp:
                    raise SchemaError("display receipt has no checkpoint PNG")
                if "display" in row:
                    display = row["display"]
                else:
                    display, _ = load_json_file(display_file, "display receipt")
                    if display.pop("png_sha256", None) != sha256_file(png):
                        raise SchemaError("display receipt does not match checkpoint PNG hash")
                normalized = display_evidence(display)
                _verify_png_geometry(png, normalized)
                cp.update(normalized)
            except (SchemaError, OSError) as exc:
                cp["display_error"] = str(exc)
        elif row.get("display_error"):
            cp["display_error"] = row["display_error"]
        if step.get("capture_motion"):
            try:
                raw, _ = load_json_file(capture / f"{name}.motion.json", "motion capture")
                cp["motion"] = motion_evidence(raw)
            except SchemaError as exc:
                cp["motion_error"] = str(exc)
        probe["checkpoints"].append(cp)

    if observations.keys() - seen:
        raise SchemaError("observer data contains unknown harness steps")
    if not output["probes"]:
        raise SchemaError("harness flow has no captured probe steps")
    if oracle:
        output["index_sha256"] = oracle_index_sha256(output)
    return output
