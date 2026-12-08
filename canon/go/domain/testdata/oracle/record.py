"""Record every core v2 domain call the Python suites make, as golden fixtures for the Go port.

The recording is frozen: calls.jsonl.gz is the golden, and the Python it recorded (frostline_domain, frostline_service,
test_core_v2_domain, test_core_v2_machines and canon/ci/core_state_diagrams.py) was deleted after c2c849d686. To re-record,
run from the repository root of a checkout that still has them (main before W2-tap):

    python3 -I canon/go/domain/testdata/oracle/record.py canon/stack/tools calls.jsonl.gz

It wraps plan_tap, budget.bound, settle.transition, lifecycle.transition and vacant_after, request.transition and
readiness.transition, runs test_core_v2_domain, test_core_v2_machines and test_core_v2_shadow (the #1374 tap-shadow
wiring) plus a seeded random settle explorer, and writes one JSON object per distinct call: the inputs, and either the
outputs or the exception class, plus the rendering of canon/ci/core_state_diagrams.py. The Go oracle test
(domain/oracle_test.go) replays every record.

Encoding: a dataclass is an object with "$" set to module.Class; an enum is its member name; a frozenset is a sorted
list; a tuple is a list. Generations above 2**62 (the shadow's sha256 session keys) are reduced modulo 2**62, which
keeps equality between the generations of one run. A settle Sampling records "$prev_is_moving" because the Python
machine compares previous and last_moving by identity.

Two shadow tests (test_wired_settle_returns_legacy_and_agreeing_shadow_evidence and
test_wired_watch_and_report_faults_leave_legacy_settle_unchanged) drive the legacy settle loop on the live monotonic
clock, so a re-record changes their dozen settle records and nothing else. Every recording replays green.
"""

import dataclasses
import gzip
import hashlib
import json
import random
import sys
import unittest
from enum import Enum
from pathlib import Path

TOOLS = Path(sys.argv[1]).resolve()
OUT = Path(sys.argv[2])
sys.path[:0] = [str(TOOLS), str(TOOLS / "tests")]

from frostline_domain import budget, lifecycle, readiness, request, settle, tap  # noqa: E402
from frostline_domain import model  # noqa: E402
from frostline_service.ports import OperationKey  # noqa: E402

BIG = 2**62
RECORDS: dict[str, dict] = {}
SOURCE = ["setup"]


def enc(value, field=""):
    if value is None or isinstance(value, (bool, str)):
        return value
    if isinstance(value, int):
        if field == "generation" and value >= BIG:
            return value % BIG
        if not -(2**63) <= value < 2**63:
            return {"$bigint": str(value)}
        return value
    if isinstance(value, float):
        if value != value:
            return {"$float": "nan"}
        if value in (float("inf"), float("-inf")):
            return {"$float": "inf" if value > 0 else "-inf"}
        return value
    if isinstance(value, Enum):
        return value.name
    if isinstance(value, (frozenset, set)):
        items = [enc(item) for item in value]
        if all(isinstance(item, int) for item in items):
            return sorted(items)
        return sorted(items, key=lambda item: json.dumps(item, sort_keys=True))
    if isinstance(value, (tuple, list)):
        return [enc(item) for item in value]
    if isinstance(value, type):
        return {"$type": value.__name__}
    if dataclasses.is_dataclass(value):
        out = {"$": type(value).__module__.rsplit(".", 1)[-1] + "." + type(value).__name__}
        for item in dataclasses.fields(value):
            out[item.name] = enc(getattr(value, item.name), item.name)
        if isinstance(value, settle.Sampling):
            out["$prev_is_moving"] = value.previous is not None and value.previous is value.last_moving
        return out
    raise TypeError(f"cannot encode {type(value)!r}")


def record(name, args, call):
    try:
        result = call()
    except (model.InvalidValue, ValueError) as error:
        kind = type(error).__name__
        out = {"raise": "InvalidValue" if isinstance(error, model.InvalidValue) else kind}
        if kind == "IllegalTransition":
            out = {"raise": "IllegalTransition", "msg": str(error)}
        entry = {"fn": name, "in": enc(list(args)), **out}
        result = error
    else:
        entry = {"fn": name, "in": enc(list(args)), "out": enc(result)}
    key = hashlib.sha256(json.dumps({"fn": name, "in": entry["in"]}, sort_keys=True).encode()).hexdigest()
    if key not in RECORDS:
        entry["src"] = SOURCE[0]
        RECORDS[key] = entry
    if isinstance(result, BaseException):
        raise result
    return result


def wrap(module, attribute, name):
    original = getattr(module, attribute)

    def wrapper(*args, **kwargs):
        return record(name, normalize(name, args, kwargs), lambda: original(*args, **kwargs))

    setattr(module, attribute, wrapper)
    return wrapper


def normalize(name, args, kwargs):
    args = list(args)
    if name == "tap.plan_tap":
        mode = kwargs.get("mode", args[3] if len(args) > 3 else model.DeviceMode.CONTROL)
        return [*args[:3], mode]
    if kwargs:
        raise TypeError(f"{name} called with keywords {sorted(kwargs)}")
    return args


plan = wrap(tap, "plan_tap", "tap.plan_tap")
bound = wrap(budget, "bound", "budget.bound")
advance = wrap(settle, "transition", "settle.transition")
settle.advance = advance
wrap(lifecycle, "transition", "lifecycle.transition")
wrap(lifecycle, "vacant_after", "lifecycle.vacant_after")
wrap(request, "transition", "request.transition")
wrap(readiness, "transition", "readiness.transition")


class Source(unittest.TextTestResult):
    def startTest(self, test):
        SOURCE[0] = test.id()
        super().startTest(test)


def explore(seed: int, sequences: int) -> None:
    """Drive settle with random but well-formed evidence so the replay covers combinations the unit tests miss."""
    from test_core_v2_domain import GEOMETRY, RECEIPT, SESSION, STATE

    rng = random.Random(seed)
    rects = [
        model.Rect(1, 2, 3, 4, model.Space.DISPLAY),
        model.Rect(0, 0, 40, 40, model.Space.DISPLAY),
        model.Rect(200, 400, 10, 12, model.Space.DISPLAY),
        model.Rect(0, 0, GEOMETRY.width, GEOMETRY.height, model.Space.DISPLAY),
        model.Rect(700, 25, 30, 30, model.Space.INTERFACE),
    ]
    expectations = (
        *model.Expectation,
        model.CompositeExpectation(frozenset({model.Expectation.VISIBLE, model.Expectation.CHANGE})),
        model.CompositeExpectation(frozenset({model.Expectation.VISIBLE, model.Expectation.GONE})),
    )

    def evidence():
        kinds = rng.sample(["activity", "layer", "ax", "pixel"], rng.randint(1, 3))
        items = []
        for kind in kinds:
            if kind == "activity":
                items.append(model.Activity(rng.randint(0, 6), rng.choice([None, *rects]), rng.random() < 0.2,
                                            rng.choice([None, "frame", "request"])))
            elif kind == "layer":
                items.append(rng.choice([model.LayerHash(rng.choice("ab"), rng.random() < 0.7),
                                         model.LayerHashUnavailable()]))
            elif kind == "ax":
                present = rng.random() < 0.7
                frame = rng.choice([None, *rects]) if present else None
                items.append(model.AX(present, present and rng.random() < 0.8, frame, rng.randint(0, 3),
                                      rng.choice([None, "before", "after"]),
                                      rng.choice([None, True, False])))
            else:
                changed = rng.choice([None, None, *rects])
                tiles = None
                if changed is not None and rng.random() < 0.4:
                    tiles = model.TileDamage(frozenset(rng.sample(range(72), rng.randint(1, 12))), 72)
                items.append(model.PixelDiff(changed, tiles))
        return tuple(items)

    for _ in range(sequences):
        receipt = RECEIPT
        if rng.random() < 0.08:
            receipt = model.QueuedReceipt(SESSION, 2, "queued", RECEIPT.at)
        windows = settle.Windows(rng.randint(5, 15), rng.randint(10, 40), rng.randint(10, 60))
        loop = rng.choice([None, settle.LoopPolicy(0.12, rng.randint(10, 50))])
        state = settle.Sampling(receipt, model.Budget(RECEIPT.at + rng.randint(40, 140)), windows,
                                STATE.geometry, rng.choice(expectations), loop=loop)
        initial = state
        events, decisions = [], []
        now = RECEIPT.at
        sequence = 0
        try:
            if rng.random() < 0.4:
                base = model.Presented(model.SampleIdentity(SESSION, 2, sequence, now - 3), now - 5, evidence())
                events.append(settle.Sample(now, base))
                state, decision = settle.transition(state, events[-1])
                decisions.append(decision)
            for _ in range(rng.randint(3, 16)):
                now += rng.randint(1, 14)
                sequence += 1
                roll = rng.random()
                at = now - rng.randint(0, 3)
                identity = model.SampleIdentity(SESSION, 2, sequence, at)
                if roll < 0.05:
                    event = settle.SessionChanged(now, rng.choice([SESSION, model.SessionKey("d1", 4)]),
                                                  rng.choice([2, 3]))
                elif roll < 0.12:
                    event = settle.Sample(now, rng.choice([model.Missing(identity), model.Stale(identity), None]))
                else:
                    presented = rng.randint(max(0, at - 20), at) if rng.random() < 0.3 else at
                    event = settle.Sample(now, model.Presented(identity, presented, evidence()))
                events.append(event)
                state, decision = settle.transition(state, event)
                decisions.append(decision)
                if not isinstance(state, settle.Sampling):
                    break
        except (model.InvalidValue, ValueError):
            continue
        # The chain is replayed on Go's own states, so properties the per-call codec does not carry still count.
        chain = {"fn": "settle.chain", "in": [enc(initial), enc(events)], "out": [enc(decisions), enc(state)],
                 "src": "explorer"}
        RECORDS["chain-" + hashlib.sha256(json.dumps(chain["in"], sort_keys=True).encode()).hexdigest()] = chain


def tap_boundaries() -> None:
    """Plan taps on and around every screen edge, in every orientation, space, mode and live phase."""
    from test_core_v2_domain import ARGS, GEOMETRY, SNAPSHOT

    for orientation in model.Orientation:
        geometry = dataclasses.replace(GEOMETRY, orientation=orientation)
        for space in model.Space:
            width, height = geometry.bounds(space)
            for x in (0.0, 0.5, width - 1.0, width - 1e-9, float(width), -1e-9):
                for y in (0.0, height - 1e-9, float(height)):
                    for mode in model.DeviceMode:
                        args = dataclasses.replace(ARGS, point=model.Point(x, y, space))
                        tap.plan_tap(args, SNAPSHOT, geometry, mode)
    for hold in (0, 10_000, 10_001, model.MAX_APP_MS):
        for mode in model.DeviceMode:
            for expectation in (model.Expectation.NONE, model.Expectation.VISIBLE):
                for wait in model.WaitMode:
                    args = dataclasses.replace(ARGS, hold=hold, expectation=expectation, wait=wait)
                    tap.plan_tap(args, SNAPSHOT, GEOMETRY, mode)
    for phase in model.SessionPhase:
        tap.plan_tap(ARGS, dataclasses.replace(SNAPSHOT, phase=phase), GEOMETRY, model.DeviceMode.CONTROL)


def validation_cases() -> None:
    """Record whether Python accepts raw field values, so Go's Validate refuses exactly the same inputs."""
    from test_core_v2_domain import PLAN, RECEIPT, SESSION, SNAPSHOT

    key = SESSION
    sample = model.SampleIdentity(SESSION, 2, 1, 100)
    rect = model.Rect(1, 2, 3, 4, model.Space.DISPLAY)
    cases = []
    for x in (float("nan"), float("inf"), float("-inf"), 10**500, 1.5, -1.0, 0.0):
        cases.append((model.Point, {"x": x, "y": 0.0, "space": model.Space.DISPLAY}))
    for device, generation in (("", 0), ("d", -1), ("d", 0), ("d", 2**62)):
        cases.append((model.SessionKey, {"device_id": device, "generation": generation}))
    for field, values in (("revision", (-1, 0)), ("app_epoch", (-1, 0)), ("time_scale", (0, 1, 1000, 1001)),
                          ("owner", ("", "o"))):
        for value in values:
            fields = {f.name: getattr(SNAPSHOT, f.name) for f in dataclasses.fields(SNAPSHOT)}
            fields[field] = value
            cases.append((model.Snapshot, fields))
    for width, height in ((0, 1), (1, 0), (-1, 5), (1, 1)):
        cases.append((model.Geometry, {"width": width, "height": height, "orientation": model.Orientation.PORTRAIT}))
    for hold in (-1, 0, model.MAX_APP_MS, model.MAX_APP_MS + 1):
        cases.append((model.TapArgs, {"point": model.Point(1, 1, model.Space.DISPLAY), "hold": hold}))
    for width, height in ((0, 1), (1, 0), (2, 2)):
        cases.append((model.Rect, {"x": -5, "y": 0, "width": width, "height": height, "space": model.Space.DISPLAY}))
    for count in (-1, 0):
        cases.append((model.Activity, {"count": count, "damage": None, "animation_pending": False,
                                       "demand_served": None}))
    cases.append((model.LayerHash, {"value": "", "pinned": True}))
    cases.append((model.LayerHash, {"value": "v", "pinned": False}))
    for present, hit, frame, reads in ((False, True, None, 2), (False, False, rect, 2), (True, True, rect, -1),
                                       (True, True, rect, 0), (False, False, None, 0)):
        cases.append((model.AX, {"target_present": present, "hit": hit, "frame": frame, "stable_reads": reads}))
    for tiles, total in ((frozenset(), 4), (frozenset({1}), 0), (frozenset({4}), 4), (frozenset({-1}), 4),
                         (frozenset({0, 3}), 4)):
        cases.append((model.TileDamage, {"tiles": tiles, "total": total}))
    cases.append((model.PixelDiff, {"changed": None, "tile_damage": model.TileDamage(frozenset({1}), 4)}))
    cases.append((model.PixelDiff, {"changed": rect, "tile_damage": model.TileDamage(frozenset({1}), 4)}))
    for app_epoch, sequence, at in ((-1, 0, 0), (0, -1, 0), (0, 0, -1), (0, 0, 0)):
        cases.append((model.SampleIdentity, {"session_key": key, "app_epoch": app_epoch, "sequence": sequence,
                                             "at": at}))
    still = model.PixelDiff(None)
    for presented_at, evidence in ((101, (still,)), (100, ()), (100, (still, model.PixelDiff(rect))),
                                   (100, (model.LayerHash("v", True), model.LayerHashUnavailable())),
                                   (-1, (still,)), (100, (still, model.LayerHash("v", True)))):
        cases.append((model.Presented, {"sample": sample, "presented_at": presented_at, "evidence": evidence}))
    for deadline in (-1, 0):
        cases.append((model.Budget, {"deadline": deadline}))
    for interval in (0, 1):
        cases.append((settle.Windows, {"interval": interval, "quiet": 1, "unchanged": 1}))
    for share, hold in ((0.0, 1), (1.0, 1), (0.5, 0), (0.5, 1)):
        cases.append((settle.LoopPolicy, {"max_share": share, "hold": hold}))
    for at, request_id in ((-1, "r"), (0, ""), (0, "r")):
        cases.append((model.DeliveredReceipt, {"session_key": key, "app_epoch": 2, "request_id": request_id, "at": at}))
    cases.append((model.InputPlan, {**{f.name: getattr(PLAN, f.name) for f in dataclasses.fields(PLAN)},
                                    "point": model.Point(1, 1, model.Space.INTERFACE)}))
    for owner, request_id in (("", "r"), ("o", ""), ("o", "r" * 128), ("o", "r" * 129)):
        cases.append((request.Operation, {"owner": owner, "request_id": request_id, "plan": PLAN}))
    for kind, fields in cases:
        try:
            kind(**fields)
            ok = True
        except model.InvalidValue:
            ok = False
        name = kind.__module__.rsplit(".", 1)[-1] + "." + kind.__name__
        entry = {"fn": "validate", "in": [name, {k: enc(v, k) for k, v in fields.items()}], "out": ok,
                 "src": "validation"}
        RECORDS["validate-" + hashlib.sha256(json.dumps(entry["in"], sort_keys=True).encode()).hexdigest()] = entry


def cas_policies() -> None:
    """Record the Python stores' compare-and-swap decisions over generated snapshot and operation pairs."""
    from frostline_service.fakes import InMemoryStateStore
    from test_core_v2_domain import PLAN, RECEIPT, SESSION, SNAPSHOT

    def record_pair(name, expected, replacement, decide):
        entry = {"fn": name, "in": [enc(expected), enc(replacement)], "out": decide(), "src": "cas"}
        RECORDS[name + "-" + hashlib.sha256(json.dumps(entry["in"], sort_keys=True).encode()).hexdigest()] = entry

    variants = []
    for phase in model.SessionPhase:
        base = dataclasses.replace(SNAPSHOT, phase=phase)
        for revision in (0, 1, 2):
            for generation in (2, 3, 4, 5):
                for epoch in (0, 1, 2, 3):
                    for owner in ("owner", "other"):
                        for device in ("d1", "d2"):
                            variants.append(dataclasses.replace(
                                base, revision=revision, app_epoch=epoch, owner=owner,
                                session_key=model.SessionKey(device, generation)))
    rng = random.Random(1404)
    expecteds = [None] + [dataclasses.replace(SNAPSHOT, phase=phase) for phase in model.SessionPhase]
    for expected in expecteds:
        for replacement in rng.sample(variants, 400):
            def decide(expected=expected, replacement=replacement):
                store = InMemoryStateStore()
                if expected is not None and not store.compare_and_swap(None, expected):
                    raise AssertionError("seed")
                return store.compare_and_swap(expected, replacement)
            record_pair("cas.snapshot", expected, replacement, decide)

    op = request.Operation("owner", "request", PLAN)
    other = request.Operation("owner", "other", PLAN)
    queued = model.QueuedReceipt(SESSION, 2, "request", RECEIPT.at)
    foreign = model.DeliveredReceipt(SESSION, 2, "someone-else", RECEIPT.at)
    early = model.DeliveredReceipt(SESSION, 2, "request", RECEIPT.at - 1)
    stale = model.CommandError("stale-session", "plan", "none", "stale")
    effectful = model.CommandError("device-failure", "inject", "queued", "partial")
    states = [
        request.IntentRecorded(op), request.Injected(op), request.Queued(op, queued), request.Delivered(op, RECEIPT),
        request.Delivered(op, foreign), request.Delivered(op, early), request.Rejected(op, stale),
        request.Rejected(op, effectful), request.OutcomeUnknown(op), request.IntentRecorded(other),
        request.Injected(other),
    ]
    for expected in [None, *states]:
        for replacement in states:
            def decide(expected=expected, replacement=replacement):
                store = InMemoryStateStore()
                if expected is not None:
                    store._operations[OperationKey(expected.operation.owner, expected.operation.plan.session_key,
                                                   expected.operation.request_id)] = expected
                return store.compare_and_swap_operation(expected, replacement)
            record_pair("cas.operation", expected, replacement, decide)


def main() -> int:
    suite = unittest.defaultTestLoader.loadTestsFromNames(
        ["test_core_v2_domain", "test_core_v2_machines", "test_core_v2_shadow"]
    )
    result = unittest.TextTestRunner(resultclass=Source, verbosity=0).run(suite)
    if not result.wasSuccessful():
        return 1
    SOURCE[0] = "explorer"
    explore(1374, 2500)
    SOURCE[0] = "tap boundaries"
    tap_boundaries()
    validation_cases()
    cas_policies()
    # The checked-in diagrams (canon/docs/agent/core-state-machines.md) render the Python tables; recording the
    # rendering lets the Go test prove its tables equal them row for row without reading files from the domain.
    sys.path.insert(0, str(TOOLS.parents[1] / "ci"))
    import core_state_diagrams

    RECORDS["diagrams"] = {"fn": "diagrams", "in": [], "out": core_state_diagrams.render(), "src": "core_state_diagrams"}
    rows = sorted(RECORDS.values(), key=lambda entry: (entry["fn"], entry["src"], json.dumps(entry["in"])))
    with gzip.GzipFile(OUT, "wb", mtime=0) as sink:
        for entry in rows:
            sink.write((json.dumps(entry, sort_keys=True, separators=(",", ":")) + "\n").encode())
    counts: dict[str, int] = {}
    for entry in rows:
        counts[entry["fn"]] = counts.get(entry["fn"], 0) + 1
    print(json.dumps({"records": len(rows), "by_fn": counts}, sort_keys=True))
    return 0


if __name__ == "__main__":
    sys.exit(main())
