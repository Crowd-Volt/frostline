#!/usr/bin/env python3
"""Drive ParityLab's step files on a Frostline device with Frostline's own verbs: no Xcode, no XCTest, no Mac.

The XCUITest harness (app/ParityLabHarness) needs Apple's XCTest files, which no kit carries and a hosted runner does not
have. This runner reads the same steps/*.json and drives the same app through `frostline look --raw`, `tap`, `swipe` and the
rest. It writes the harness's own steps.jsonl rows, so oracle/extract_oracle.py reduces both alike and gate.py compares the
app's receipts with the Mac's.

  run_device.py --app ParityLab.app --device par1 --out RUNS/run1 --steps steps/wave2_v1.json [--probe tabs ...]

A probe with a step this runner has no counterpart for (system prompts, a relaunch with an environment) is reported as `not_driven`, never as a pass. A probe that
leaves the app dead or away from its home screen costs only itself: the app is relaunched before the next one.
Exit codes: 0 the flow ran (probes may have failed: gate.py judges), 2 it could not run.
"""

from __future__ import annotations

import argparse
import contextlib
import json
import math
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

HOME_ID = "parity.nav.home"
CATALOG_ID = "parity.home.catalog"
# Points per second when the finger lifts, as the Mac's own recordings show XCUITest's .fast and .slow (drag-coast's
# release_velocity in oracle/mac-ios26.5: 1.3 and 0.71 points per ms). .default lies between them.
VELOCITY = {"slow": 710.0, "default": 1000.0, "fast": 1300.0}
ORIENTATION = {"portrait": "portrait", "landscapeLeft": "landscape-left", "landscapeRight": "landscape-right"}
SETTLE_STILL_S = 0.4  # the harness's own rule: an unchanged tree for 0.4 s, for at most 4 s
SETTLE_MAX_S = 4.0
STATUS_BAR = 54.0  # a point above this is under the status bar; the home grid's rows are tappable below it


class StepError(Exception):
    """The step could not be done: the probe fails with this reason."""


class NotDriven(Exception):
    """This runner has no counterpart for the step: the probe is left out, not failed."""


class Device:
    """One device, through the installed `frostline` command."""

    def __init__(self, name: str, frostline: str = "frostline"):
        self.name, self.frostline = name, frostline

    def call(self, *args: str, timeout: float = 90) -> dict[str, Any]:
        command = [self.frostline, "--device", self.name, *args, "--json"]
        try:
            done = subprocess.run(command, capture_output=True, text=True, timeout=timeout, check=False)
        except subprocess.TimeoutExpired as exc:
            raise StepError(f"frostline {args[0]} gave no answer in {timeout:.0f} s") from exc
        lines = [line for line in done.stdout.splitlines() if line.startswith("{")]
        try:
            reply = json.loads(lines[-1]) if lines else {}
        except ValueError:
            reply = {}
        if reply.get("ok") is not True:
            raise StepError(f"{args[0]}: {reply.get('error') or 'exit %d' % done.returncode}: {reply.get('message') or done.stderr[-200:]}")
        return reply

    def nodes(self) -> list[dict[str, Any]]:
        return self.call("look", "--raw").get("nodes") or []


def find(nodes: list[dict], ident: str | None = None, label: str | None = None) -> dict | None:
    """The element with this id, else the one with this label. An accessibility element wins over a plain view."""
    for key, want in (("id", ident), ("label", label)):
        if want:
            matches = [node for node in nodes if node.get(key) == want]
            if matches:
                return next((node for node in matches if node.get("ax")), matches[0])
    return None


def centre(node: dict) -> tuple[float, float]:
    """An element's middle. `look --raw` gives `c` only for what is on screen, so an element scrolled away has just its frame."""
    x, y, width, height = node["f"]
    return tuple(node["c"]) if "c" in node else (x + width / 2, y + height / 2)


def receipt_text(nodes: list[dict], ident: str) -> str | None:
    """A receipt's JSON. The app also publishes a long one in pieces (ID.c0, ID.c1, ...), as `look --raw` cuts a label."""
    pieces = {node["id"]: node.get("label", "") for node in nodes if str(node.get("id", "")).startswith(ident + ".c")}
    if pieces:
        return "".join(pieces.get(f"{ident}.c{index}", "") for index in range(len(pieces)))
    node = find(nodes, ident)
    return None if node is None else node.get("label", "")


def tree_receipt(nodes: list[dict]) -> dict[str, Any]:
    """The app's own elements as receipt fields: ID.frame in points to 0.1 (all `look --raw` keeps) and ID.label.

    Takes the device's nodes (`f`) and the Mac harness's (`frame`), so both sides are reduced by this one function."""
    fields: dict[str, Any] = {}
    for ident in sorted({str(node.get("id", "")) for node in nodes}):
        if ident.startswith("parity."):
            node = find(nodes, ident) or {}
            if ident == "parity.route.current":
                # its label ends in #N, the screens opened so far, and is as wide as N: that says what ran before
                fields[ident + ".label"] = node.get("label", "").partition("#")[0]
                continue
            fields[ident + ".frame"] = [round(float(value), 1) + 0.0 for value in node.get("f") or node.get("frame") or []]
            fields[ident + ".label"] = node.get("label", "")
    return fields


def equal(have: Any, want: Any) -> bool:
    if isinstance(have, bool) != isinstance(want, bool):
        return False
    return have == want


def check_receipt(spec: dict, nodes: list[dict]) -> tuple[dict | None, list[str]]:
    """The harness's checkReceipt: `equals`, `gt`, `lt` and `has` over the receipt's fields."""
    text = receipt_text(nodes, spec["id"])
    if text is None:
        return None, ["receipt element missing"]
    try:
        have = json.loads(text)
    except ValueError:
        return None, ["receipt label is not JSON"]
    if not isinstance(have, dict):
        return None, ["receipt label is not a JSON object"]
    bad = [f"{key}={have.get(key)}!={want}" for key, want in spec.get("equals", {}).items() if not equal(have.get(key), want)]
    for name, sign in (("gt", 1), ("lt", -1)):
        for key, limit in spec.get(name, {}).items():
            value = have.get(key)
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not (value - limit) * sign > 0:
                bad.append(f"{key}={value} not {name} {limit}")
    bad += [f"{key} missing" for key in spec.get("has", []) if key not in have]
    return have, bad


def signature(nodes: list[dict]) -> str:
    return json.dumps([[n.get("id"), n.get("label"), [round(v) for v in n.get("f", [])]] for n in nodes])


class Runner:
    def __init__(self, device: Device, app: str, up_args: list[str], clock=time.monotonic, sleep=time.sleep):
        self.device, self.app, self.up_args = device, app, up_args
        self.clock, self.sleep = clock, sleep
        self.screen = [402.0, 874.0]
        self.rotated = self.background = False

    # --- screen reads

    def wait_for(self, ident: str | None, label: str | None = None, timeout: float = 5) -> tuple[dict, list[dict]]:
        until = self.clock() + timeout
        while True:
            nodes = self.device.nodes()
            node = find(nodes, ident, label)
            if node or self.clock() >= until:
                break
            self.sleep(0.2)
        if not node:
            raise StepError(f"target does not exist: {ident or label}")
        return node, nodes

    def settle(self) -> list[dict]:
        start = still = self.clock()
        last = None
        while True:
            nodes = self.device.nodes()
            now, sig = self.clock(), signature(nodes)
            if sig != last:
                last, still = sig, now
            if now - still >= SETTLE_STILL_S or now - start >= SETTLE_MAX_S:
                return nodes
            self.sleep(0.1)

    def on_screen(self, node: dict) -> bool:
        x, y = centre(node)
        width, height = self.size()
        return 0 <= x <= width and STATUS_BAR <= y <= height and node.get("vis") is not False

    def size(self) -> tuple[float, float]:
        width, height = self.screen
        return (height, width) if self.rotated else (width, height)

    # --- input

    def tap(self, x: float, y: float, *extra: str) -> None:
        self.device.call("tap", f"{x:.1f}", f"{y:.1f}", *extra)

    def drag(self, start: tuple[float, float], end: tuple[float, float], velocity: str, *extra: str) -> None:
        ms = max(60, round(1000 * math.dist(start, end) / VELOCITY.get(velocity, VELOCITY["default"])))
        points = [f"{value:.1f}" for value in (*start, *end)]
        self.device.call("swipe", *points, str(ms), *extra)

    def at(self, node: dict, offset: list[float]) -> tuple[float, float]:
        x, y, width, height = node["f"]
        return x + width * offset[0], y + height * offset[1]

    def target(self, step: dict) -> dict:
        """The step's element, or the whole screen when it names none."""
        if step.get("id"):
            return self.wait_for(step["id"])[0]
        width, height = self.size()
        return {"f": [0, 0, width, height]}

    # --- the actions of steps/*.json

    def go_home(self) -> list[dict]:
        nodes = self.device.nodes()
        button = find(nodes, HOME_ID)
        if button and self.on_screen(button):
            self.tap(*centre(button))
            nodes = self.wait_for(CATALOG_ID)[1]
        return nodes

    def do_route(self, step: dict) -> None:
        self.go_home()
        width, height = self.size()
        for _ in range(9):
            node, _ = self.wait_for(step["route_id"])
            y = centre(node)[1]
            if STATUS_BAR + 10 <= y <= height - 40:
                self.tap(*centre(node))
                return
            move = max(-420.0, min(420.0, height / 2 - y))
            middle = height / 2
            self.device.call("swipe", f"{width / 2:.1f}", f"{middle - move / 2:.1f}", f"{width / 2:.1f}", f"{middle + move / 2:.1f}",
                             "400", "--settle")
        raise StepError(f"route target not reachable: {step['route_id']}")

    def do_tap(self, step: dict) -> None:
        if step.get("in"):
            raise NotDriven(f"tap in {step['in']}")
        if step.get("point"):
            self.tap(*step["point"])
            return
        node, _ = self.wait_for(step.get("id"), step.get("label"))
        if not self.on_screen(node):
            raise StepError("target exists, not hittable")
        self.tap(*centre(node))

    def do_tap_at(self, step: dict) -> None:
        self.tap(*self.at(self.target(step), step.get("at", [0.5, 0.5])))

    def do_tap_text(self, step: dict) -> None:
        if step.get("in"):
            raise NotDriven(f"tap_text in {step['in']}")
        until = self.clock() + step.get("prompt_timeout", 6)
        while True:
            for node in self.device.nodes():
                label = node.get("label", "")
                if (label == step["label"] if step.get("exact") else step["label"] in label) and self.on_screen(node):
                    self.tap(*centre(node))
                    return
            if self.clock() >= until:
                break
            self.sleep(0.25)
        if not step.get("optional"):
            raise StepError(f"no hittable element with label containing {step['label']}")

    def do_long_press(self, step: dict) -> None:
        point = self.at(self.target(step), step.get("at", [0.5, 0.5]))
        self.tap(*point, "--hold-ms", str(round(1000 * step.get("duration", 1.0))))

    def do_swipe(self, step: dict) -> None:
        direction = {"up": (0, -1), "down": (0, 1), "left": (-1, 0), "right": (1, 0)}[step.get("direction", "up")]
        for _ in range(max(1, step.get("count", 1))):
            x, y, width, height = self.target(step)["f"]
            dx, dy = direction[0] * width * 0.35, direction[1] * height * 0.35
            middle = (x + width / 2, y + height / 2)
            self.drag((middle[0] - dx, middle[1] - dy), (middle[0] + dx, middle[1] + dy), step.get("velocity", "default"))

    def do_drag(self, step: dict) -> None:
        node = self.target(step)
        extra = ["--hold-ms", str(max(1, round(1000 * step.get("press", 0.05))))]
        if step.get("hold"):
            extra += ["--after", f"{round(1000 * step['hold'])}ms"]
        self.drag(self.at(node, step.get("from", [0.5, 0.5])), self.at(node, step.get("to", [0.5, 0.2])),
                  step.get("velocity", "default"), *extra)

    def do_pinch(self, step: dict) -> None:
        x, y = self.at(self.target(step), [0.5, 0.5])
        self.device.call("gesture", "pinch", f"{x:.1f}", f"{y:.1f}", str(step.get("scale", 2.0)))

    def do_rotate_gesture(self, step: dict) -> None:
        x, y = self.at(self.target(step), [0.5, 0.5])
        self.device.call("gesture", "rotate", f"{x:.1f}", f"{y:.1f}", f"{math.degrees(step.get('radians', 1.0)):.1f}")

    def do_type(self, step: dict) -> None:
        if step.get("into"):
            node, _ = self.wait_for(step["into"], step["into"])
            self.tap(*centre(node))
            self.sleep(0.4)
        self.device.call("type", step.get("text", ""), "--via", "hid", "--no-check")

    def do_nav_back(self, _step: dict) -> None:
        self.device.call("key", "back")

    def do_rotate(self, step: dict) -> None:
        to = step.get("to", "portrait")
        self.device.call("device", "rotate", ORIENTATION[to])
        self.rotated = to != "portrait"

    def do_open_url(self, step: dict) -> None:
        self.device.call("device", "open-url", step["url"])
        self.background = False
        self.sleep(step.get("seconds", 0.8))

    def do_home(self, step: dict) -> None:
        self.device.call("device", "home")
        self.background = True
        self.sleep(step.get("seconds", 0.6))

    def do_activate(self, _step: dict) -> None:
        self.device.call("device", "foreground")
        self.background = False

    def do_wait(self, step: dict) -> None:
        self.sleep(step.get("seconds", 0.5))

    # --- one step, then its expectations

    def expectations(self, step: dict, row: dict) -> None:
        if self.background and not (step.get("expect") or step.get("expect_receipt")):
            return  # the app is behind the home screen, as the step asked: there is no app screen to read
        nodes = self.settle()
        spec = step.get("expect_receipt")
        until = self.clock() + max(step.get("expect_timeout", 0), spec.get("timeout", 0) if spec else 0)
        while True:
            expect = {want: find(nodes, want, want) is not None for want in step.get("expect", [])}
            why = ["expect missing: " + want for want, found in expect.items() if not found]
            for ident, want in step.get("expect_values", {}).items():
                node = find(nodes, ident)
                expect["value:" + ident] = node is not None and node.get("value") == want
                if not expect["value:" + ident]:
                    why.append("value receipt missing: " + ident)
            if step.get("expect_order"):
                order = [next((i for i, n in enumerate(nodes) if n.get("id") == want), -1) for want in step["expect_order"]]
                expect["ax_order"] = -1 not in order and order == sorted(order)
                if not expect["ax_order"]:
                    why.append("ax order differs: " + ">".join(step["expect_order"]))
            row.pop("receipt_mismatch", None)
            if spec:
                receipt, bad = check_receipt(spec, nodes)
                expect["receipt:" + spec["id"]] = not bad
                if receipt is not None:
                    row["receipt"] = receipt
                if bad:
                    row["receipt_mismatch"] = bad
                    why.append("receipt mismatch: " + ",".join(bad))
            if not why or self.clock() >= until:
                break
            self.sleep(0.25)
            nodes = self.device.nodes()
        if step.get("record_tree"):
            row["receipt"] = tree_receipt(nodes)
        if expect:
            row["expect"] = expect
        if why:
            raise StepError("; ".join(why))

    def step(self, step: dict) -> dict:
        row = {"app": "paritylab", "step": step["name"], "do": step.get("do", "wait"), "probe": step.get("probe"), "ok": True}
        started = self.clock()
        try:
            action = getattr(self, "do_" + row["do"], None)
            if action is None:
                raise NotDriven(row["do"])
            action(step)
            self.expectations(step, row)
        except StepError as exc:
            row.update(ok=False, why=str(exc))
        row["step_ms"] = round(1000 * (self.clock() - started))
        return row

    # --- probes

    def up(self) -> dict:
        return self.device.call("up", self.app, "--clear-state", "--status-bar-941", "--language", "en-US", "--locale", "en_US",
                                "--timezone", "UTC", "--appearance", "light", *self.up_args, timeout=600)

    def again(self) -> None:
        """The app started over with no saved data, on the device that is already up."""
        self.device.call("relaunch", "--clear-state", timeout=180)
        self.rotated = self.background = False
        self.wait_for(CATALOG_ID, timeout=30)

    def down(self) -> None:
        try:
            self.device.call("down", "--wait", timeout=120)
        except StepError as exc:
            print(f"device {self.device.name} did not stop cleanly: {exc}", file=sys.stderr)

    def recover(self, relaunch: bool = True) -> bool:
        """Back on the home catalog, by its button or by a relaunch. True when only a relaunch does it: the app died, or the
        last probe left it where its home button does not reach. gate.py fails a run that needed one."""
        if self.background:
            try:
                self.do_activate({})
            except StepError:
                pass  # the relaunch below brings it back
        if self.rotated:
            try:
                self.do_rotate({"to": "portrait"})
            except StepError:
                self.rotated = False
        try:
            self.go_home()
            self.wait_for(CATALOG_ID, timeout=1)
            return False
        except StepError:
            if not relaunch:
                return True
            self.device.call("relaunch", timeout=180)
            self.background = False
            self.wait_for(CATALOG_ID, timeout=30)
            return True


def undrivable(steps: list[dict]) -> str | None:
    """What in these steps this runner does not drive, or None. Known before anything runs."""
    for step in steps:
        action = step.get("do", "wait")
        if not hasattr(Runner, "do_" + action):
            return action
        if step.get("in") or step.get("expect_in"):
            return f"{action} in {step.get('in') or step.get('expect_in')}"
    return None


def by_probe(flow: dict, only: list[str]) -> dict[str, list[dict]]:
    probes: dict[str, list[dict]] = {}
    for step in flow["steps"]:
        if step.get("probe") and (not only or step["probe"] in only):
            # the pilot's probes publish no receipt of their own: their screens' elements are the evidence
            probes.setdefault(step["probe"], []).append({**step, "record_tree": "wave" not in flow})
    return probes


def run_flow(runner: Runner, probes: dict[str, list[dict]], out: Path, log=print) -> dict:
    summary: dict[str, Any] = {}
    with (out / "steps.jsonl").open("a", encoding="utf-8") as stream:
        for probe, steps in probes.items():
            why = undrivable(steps)
            if why:
                summary[probe] = {"outcome": "not_driven", "why": why}
                log(f"SKIP {probe}: this runner does not drive {why}")
                continue
            started = runner.clock()
            relaunched = runner.recover()
            rows = []
            for step in steps:
                rows.append(runner.step(step))
                stream.write(json.dumps(rows[-1], sort_keys=True) + "\n")
                stream.flush()
            bad = next((row for row in rows if not row["ok"]), None)
            seconds = round(runner.clock() - started, 1)
            summary[probe] = {"outcome": "fail" if bad else "pass", "seconds": seconds, "relaunched_before": relaunched}
            if bad:
                summary[probe]["why"] = f"{bad['step']}: {bad['why']}"
            log(f"{'FAIL' if bad else 'pass'} {probe} {seconds:.1f}s" + (f"  {summary[probe]['why'][:300]}" if bad else ""))
    return summary


def load_probes(steps: list[Path], only: list[str]) -> dict[str, list[dict]]:
    probes: dict[str, list[dict]] = {}
    for path in steps:
        probes.update(by_probe(json.loads(path.read_text(encoding="utf-8")), only))
    return probes


def record(runner: Runner, probes: dict[str, list[dict]], out: Path) -> None:
    """Run the probes and write OUT/run.json and OUT/paritylab/steps.jsonl, the folder gate.py and extract_oracle.py read."""
    capture = out / "paritylab"
    capture.mkdir(parents=True)
    started = time.monotonic()
    summary = run_flow(runner, probes, capture, log=lambda line: print(line, flush=True))
    home_at_end = not runner.recover(relaunch=False)  # or an app that died in the last probe would pass
    seconds = round(time.monotonic() - started, 1)
    (out / "run.json").write_text(json.dumps({"seconds": seconds, "home_at_end": home_at_end, "probes": summary}, indent=1, sort_keys=True) + "\n", encoding="utf-8")
    count = {name: sum(p["outcome"] == name for p in summary.values()) for name in ("pass", "fail", "not_driven")}
    print(f"ran {len(summary)} probes in {seconds:.1f}s: {count['pass']} pass, {count['fail']} fail, {count['not_driven']} not driven", flush=True)


@contextlib.contextmanager
def started(runner: Runner, keep: bool = False):
    """The device, up with the app on its first screen; stopped at the end. A start that is refused (`busy`: the name is in use)
    stops nothing, because that device is someone else's."""
    begun = time.monotonic()
    runner.up()
    try:
        runner.wait_for(CATALOG_ID, timeout=30)
        print(f"device {runner.device.name} up in {time.monotonic() - begun:.1f}s", flush=True)
        yield runner
    finally:
        if not keep:
            runner.down()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--app", required=True, help="ParityLab.app, or its name when it is already added")
    parser.add_argument("--device", required=True, help="the device to start, drive and stop")
    parser.add_argument("--out", type=Path, required=True, help="a new folder; captures go to OUT/paritylab/steps.jsonl")
    parser.add_argument("--steps", type=Path, action="append", required=True, help="a step file (repeatable)")
    parser.add_argument("--probe", action="append", default=[], help="only this probe (repeatable)")
    parser.add_argument("--reverse", action="store_true", help="last probe first: shows a probe that needs the one before it")
    parser.add_argument("--frostline", default="frostline")
    parser.add_argument("--up-arg", action="append", default=[], help="one more argument for `frostline up` (repeatable)")
    parser.add_argument("--minutes", type=int, default=30, help="the device's session length")
    parser.add_argument("--keep", action="store_true", help="leave the device running")
    args = parser.parse_args(argv)
    probes = load_probes(args.steps, args.probe)
    if not probes or set(args.probe) - probes.keys():
        parser.error("no such probe in the step files: " + ", ".join(sorted(set(args.probe) - probes.keys())))
    if args.reverse:
        probes = dict(reversed(probes.items()))
    runner = Runner(Device(args.device, args.frostline), args.app, ["--minutes", str(args.minutes), *args.up_arg])
    try:
        with started(runner, args.keep):
            record(runner, probes, args.out)
    except StepError as exc:
        print(f"ParityLab CANNOT RUN: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
