"""Plan and run structured steps for the CLI do command."""

import argparse
import json
import os
import re
import subprocess
import sys
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

CLI = Path(__file__).resolve().with_name("frostline.py")


def cli(
    args: list[str], timeout: float = 1800, input_data: bytes | None = None
) -> tuple[int, str, str]:
    env = dict(
        os.environ,
        OS_ACTIVITY_MODE="disable",
        FROSTLINE_OUTPUT="json",
        FROSTLINE_JOURNAL_VIA="do",
    )
    env.pop("FROSTLINE_GATED", None)
    command = [sys.executable, "-B", str(CLI), *map(str, args)]
    proc = subprocess.run(
        command,
        capture_output=True,
        timeout=timeout,
        env=env,
        input=input_data,
        stdin=subprocess.DEVNULL if input_data is None else None,
    )
    return (
        proc.returncode,
        proc.stdout.decode("utf-8", "replace").strip(),
        proc.stderr.decode("utf-8", "replace").strip(),
    )


def num(desc: str) -> dict[str, Any]:
    return {"type": "number", "description": desc}


def tdur(what: str) -> dict[str, Any]:
    """lab 5 r5: a duration. Durations are APP time (what the app's clock measures); on a time_scale N device they last N
    times longer on the host. A string may say which: "4s", "800ms", "app:4s", "wall:64s" (host time)."""
    return {
        "type": ["number", "string"],
        "description": what
        + '; app time, or a string such as "4s", "app:4s", "wall:64s" (host time on a time_scale device)',
    }


def obj(
    props: dict[str, Any] | None = None, required: Sequence[str] = ()
) -> dict[str, Any]:
    return {
        "type": "object",
        "properties": props or {},
        "required": list(required),
        "additionalProperties": False,
    }


THEN_LOOK_TOOLS = ("tap_label", "tap", "type", "swipe", "key", "back", "wait_for")


DO_STEP = obj(
    {
        "tool": {"type": "string", "enum": list(THEN_LOOK_TOOLS)},
        "arguments": {"type": "object", "description": "arguments for this tool"},
        "expect": obj(
            {
                "visible": {"type": "array", "items": {"type": "string"}},
                "gone": {"type": "array", "items": {"type": "string"}},
                "contains": {"type": "boolean"},
                "timeout": tdur("wait for the labels"),
            }
        ),
    },
    ("tool",),
)


DO_STEPS = {
    "type": "array",
    "maxItems": 20,
    "minItems": 1,
    "items": {
        "type": ["object", "string"],
        "description": 'a tool step, for example {"tool": "tap_label", "arguments": {"label": "General"}, '
        '"expect": {"visible": ["About"]}} (also accepted: {"tap_label": "General"}), or a Maestro command',
    },
}


DO_TOOLS = THEN_LOOK_TOOLS + (
    "tap_text",
    "hold",
    "double_tap",
    "pinch",
    "multitouch",
    "wait_stable",
    "find",
    "expect",
)


SCROLL_PROP = {
    "type": "integer",
    "minimum": 0,
    "maximum": 100,
    "description": "when the label is not on screen, scroll up to this many pages (at most 100) "
    "and look again after each (default 0: do not scroll). The largest visible scroll view moves, the way its own content offset says; "
    "the search ends at the end of its content or when a page does not move it. The view stays where the search stops; the result says where (scroll)",
}


SCROLL_DIR_PROP = {
    "type": "string",
    "enum": ["down", "up"],
    "description": "with scroll: down = later content (default), up = earlier content",
}


STEP_SCHEMAS = {
    "tap": obj(
        {
            "x": num("x in points"),
            "y": num("y in points"),
            "locate": {"type": "string"},
            "ref": {
                "type": "string",
                "description": "instead of x, y: a ref (@e2~s1) from look only or last action",
            },
            "hold_ms": {
                "type": "integer",
                "description": "press duration (default 80)",
            },
        },
        (),
    ),
    "tap_label": obj(
        {
            "label": {"type": "string"},
            "contains": {
                "type": "boolean",
                "description": "substring match (default exact)",
            },
            "index": {
                "type": "integer",
                "description": "pick the k-th match (0-based)",
            },
            "wait": num("seconds to keep looking (default 0)"),
            "scroll": SCROLL_PROP,
            "scroll_dir": SCROLL_DIR_PROP,
            "expect": obj(
                {
                    "navigated": {"type": "boolean"},
                    "visible": {"type": "array", "items": {"type": "string"}},
                    "timeout": tdur("app seconds"),
                }
            ),
        },
        ("label",),
    ),
    "tap_text": obj(
        {
            "text": {"type": "string"},
            "contains": {
                "type": "boolean",
                "description": "the text may be part of a longer label or line",
            },
            "nth": {
                "type": "integer",
                "description": "which match when several places show it (0 = top-left first)",
            },
            "wait": num("seconds to keep looking (default 0)"),
            "ocr_only": {
                "type": "boolean",
                "description": "skip the ui-tree, read the frame only",
            },
        },
        ("text",),
    ),
    "swipe": obj(
        {
            "x1": num("start x"),
            "y1": num("start y"),
            "x2": num("end x"),
            "y2": num("end y"),
            "ms": tdur("duration in ms (default 300, 16 ms to 60 s)"),
        },
        ("x1", "y1", "x2", "y2"),
    ),
    "pinch": obj(
        {
            "x": num("centre x"),
            "y": num("centre y"),
            "ref": {"type": "string"},
            "scale": num("final / initial finger separation"),
            "ms": {"type": "integer", "description": "duration (default 600)"},
            "distance": num(
                "start separation in points (default 60; 160 when scale < 1)"
            ),
            "angle": num("finger axis in degrees (default 0, horizontal)"),
        },
        ("scale",),
    ),
    "multitouch": obj(
        {
            "fingers": {
                "type": "array",
                "items": {
                    "type": "array",
                    "items": {"type": "array", "items": {"type": "number"}},
                },
            },
            "frame_ms": {"type": "integer"},
        },
        ("fingers",),
    ),
    "type": obj(
        {
            "text": {"type": "string"},
            "locate": {"type": "string"},
            "via": {"type": "string", "enum": ["hid", "text"]},
            "into": {
                "type": "string",
                "description": 'field label or ref (@e2~s1); tapped if unfocused ("<secure field>" for password)',
            },
            "submit": {
                "type": "string",
                "description": "key to press after, e.g. return",
            },
            "index": {"type": "integer", "description": "with into: the Nth match"},
            "replace": {"type": "boolean", "description": "clear the field first"},
        },
        ("text",),
    ),
    "hold": obj(
        {
            "x": {"type": "number"},
            "y": {"type": "number"},
            "ref": {"type": "string"},
            "ms": {"type": "string"},
            "to_x": {"type": "number"},
            "to_y": {"type": "number"},
            "move_ms": {"type": "string"},
            "after_ms": {"type": "string"},
        },
        (),
    ),
    "key": obj(
        {
            "name": {"type": "string"},
            "count": {"type": "integer"},
            "hold": {"type": "string"},
            "down": {"type": "boolean"},
            "up": {"type": "boolean"},
            "timeline": {"type": "string"},
        },
        (),
    ),
    "back": obj({"timeout": num("seconds (default 15)")}),
    "find": obj(
        {
            "label": {"type": "string"},
            "contains": {"type": "boolean"},
            "wait": tdur("seconds to keep looking"),
            "scroll": SCROLL_PROP,
            "scroll_dir": SCROLL_DIR_PROP,
        },
        ("label",),
    ),
    "wait_stable": obj(
        {
            "ms": tdur("stable time in ms (default 1000)"),
            "timeout": tdur("seconds (default 15)"),
            "or_after": tdur(
                "seconds: answer still: false with what is moving after this long, instead of a timeout"
            ),
            "region": {
                "type": "array",
                "items": {"type": "string"},
                "description": 'watch only these rectangles, each "X,Y,W,H" in points',
            },
            "ignore": {
                "type": "array",
                "items": {"type": "string"},
                "description": 'do not watch these rectangles, each "X,Y,W,H" in points',
            },
            "allow_moving": num(
                "percent of the screen that may keep moving (default 12)"
            ),
            "whole": {
                "type": "boolean",
                "description": "every pixel must be still, spinners too",
            },
        }
    ),
    "double_tap": obj(
        {
            "x": num("x in points"),
            "y": num("y in points"),
            "ref": {"type": "string"},
            "hold_ms": {"type": "integer", "description": "each press (default 40)"},
            "gap_ms": {
                "type": "integer",
                "description": "between the taps (default 90)",
            },
        },
        (),
    ),
    "wait_for": obj(
        {
            "label": {"type": "string"},
            "gone": {"type": "boolean"},
            "contains": {"type": "boolean"},
            "fail_if": {
                "type": "array",
                "items": {"type": "string"},
                "description": "stop at once when a visible label "
                'contains one of these (e.g. "Error loading app")',
            },
            "new": {
                "type": "boolean",
                "description": "require a new node since the last action, excluding typed text",
            },
            "appear_within": tdur(
                "with gone, require the label to appear before this duration"
            ),
            "ignore_alerts": {
                "type": "boolean",
                "description": "wait through alerts and built-in error labels",
            },
            "still_for": tdur(
                "opt in: stop after this long with a still screen and no target (default off: the timeout is honoured)"
            ),
            "timeout": tdur("seconds (default 10)"),
        },
        ("label",),
    ),
    "expect": obj(
        {
            "visible": {"type": "array", "items": {"type": "string"}},
            "gone": {"type": "array", "items": {"type": "string"}},
            "pixel": {
                "type": "array",
                "items": {"type": "string"},
                "description": "colour tests for screens without labels, in "
                'points: "X,Y=RRGGBB" (that point is that colour) or "X,Y,W,H=RRGGBB~T@P" (at least P % of the region is '
                'within T per channel); "!=" = is not',
            },
            "change": {"type": "boolean"},
            "navigated": {"type": "boolean"},
            "contains": {"type": "boolean"},
            "timeout": tdur("seconds (default 10)"),
            "step": {
                "type": "string",
                "description": "a name for this step in the failure",
            },
        }
    ),
}

SETTLE_TOOLS = (
    "tap",
    "tap_label",
    "tap_text",
    "double_tap",
    "swipe",
    "hold",
    "key",
    "type",
    "back",
)
ROW_TOOLS = SETTLE_TOOLS + ("pinch", "multitouch")
for name, schema in STEP_SCHEMAS.items():
    if name in ROW_TOOLS:
        schema["properties"]["only"] = {
            "type": "string",
            "enum": ["buttons", "fields", "text", "all"],
            "description": "settle and return compact rows and changes",
        }
    if name in SETTLE_TOOLS:
        schema["properties"].update(
            strict={
                "type": "boolean",
                "description": "fail with error no-effect when neither the screen nor the tree changed",
            },
            no_wait={
                "type": "boolean",
                "description": "return as soon as the input is delivered (no effect, no settle time)",
            },
        )
    if name in THEN_LOOK_TOOLS:
        schema["properties"]["then"] = {
            "type": "string",
            "enum": ["look"],
            "description": "wait for the screen to settle and return its labels",
        }
EXPECT_TOOLS = (
    "tap",
    "tap_label",
    "tap_text",
    "double_tap",
    "swipe",
    "hold",
    "key",
    "type",
    "back",
    "pinch",
)
EXPECT_ARGS = {
    "expect_visible": {
        "type": "array",
        "items": {"type": "string"},
        "description": 'these labels are on screen after the action, else the call fails with error "expectation" and what is on screen instead',
    },
    "expect_gone": {
        "type": "array",
        "items": {"type": "string"},
        "description": "these labels are no longer on screen after the action",
    },
    "expect_change": {
        "type": "boolean",
        "description": "the screen changed (pixels) after the action",
    },
    "expect_navigated": {
        "type": "boolean",
        "description": "another screen: most visible labels are different",
    },
    "expect_contains": {
        "type": "boolean",
        "description": "expect_visible / expect_gone match as substrings",
    },
    "expect_timeout": {
        "type": ["number", "string"],
        "description": 'app seconds to wait for the expectation (default 10); "wall:8" = host seconds',
    },
    "step": {"type": "string", "description": "a name for this step in the failure"},
}
EXPECT_OBJ = {
    "type": "object",
    "properties": {
        "visible": {"type": "array"},
        "gone": {"type": "array"},
        "contains": {"type": "boolean"},
        "navigated": {"type": "boolean"},
        "change": {"type": "boolean"},
        "timeout": {},
        "step": {},
    },
}  # bare: the instructions say what each field is
EXPECT_OBJ_KEYS = {
    "visible": "expect_visible",
    "gone": "expect_gone",
    "contains": "expect_contains",
    "navigated": "expect_navigated",
    "change": "expect_change",
    "timeout": "expect_timeout",
    "step": "step",
}
for name, schema in STEP_SCHEMAS.items():
    schema["properties"]["device"] = {"type": "string"}
    if name in EXPECT_TOOLS:
        schema["properties"].update(EXPECT_ARGS)
        schema["properties"]["expect"] = EXPECT_OBJ


def action_failure(record: object) -> str | None:
    if not isinstance(record, dict):
        return None
    if record.get("ok") is False:
        error = record.get("error")
        return (
            error
            if isinstance(error, str)
            and error.isascii()
            and error.replace("-", "").isalnum()
            and len(error) <= 48
            else "failed"
        )
    effect = record.get("effect")
    if isinstance(effect, dict):
        # dj-field B10/B16: a step that changed the screen or the tree did something. A raw-point tap is not "covered" for
        # it (the point was the target), the tree's hittable guess loses to a change, and a target that kept animating is
        # "unjudged", not "no-effect": each false failure stopped a DJ sequence (6 of ~45 steps).
        changed = (
            effect.get("screen_changed") is True or effect.get("tree_changed") is True
        )
        if effect.get("covered") is True and not (
            changed and record.get("cmd") == "tap"
        ):
            return "covered"
        if effect.get("target_hittable") is False and not changed:
            return "not-hittable"
        if (
            effect.get("screen_changed") is False
            and effect.get("tree_changed") is not True
            and not effect.get("unjudged")
        ):
            return "no-effect"
    return None


def flat_expect(a: dict[str, Any]) -> dict[str, Any]:
    """the `expect` object of an input call as the flat spellings the CLI mapping reads (an explicit flat spelling wins)"""
    ex = a.get("expect")
    if not isinstance(ex, dict):
        return a
    a = {k: v for k, v in a.items() if k != "expect"}
    for key, value in ex.items():
        if key not in EXPECT_OBJ_KEYS:
            raise ValueError(
                f"expect has no field {key!r} (visible, gone, contains, navigated, change, timeout, step)"
            )
        a.setdefault(EXPECT_OBJ_KEYS[key], value)
    return a


def expect_flags(a: dict[str, Any]) -> list[str]:
    """the --expect-* options of one input call"""
    out = []
    for key in ("expect_visible", "expect_gone"):
        v = a.get(key)
        for label in [v] if isinstance(v, str) else v or []:
            out.append("--{}={}".format(key.replace("_", "-"), label))
    out += [
        "--" + k.replace("_", "-")
        for k in ("expect_change", "expect_navigated", "expect_contains")
        if a.get(k)
    ]
    if a.get("expect_timeout") is not None:
        out.append("--expect-timeout={}".format(a["expect_timeout"]))
    if a.get("step"):
        out.append("--step={}".format(a["step"]))
    return out


def flag(args: list[str], name: str, value: object) -> None:
    if value is None or value is False:
        return
    # lab 4 L4-0252 (4.36 review, #414): one `--name=value` token, so a value that starts with "-" stays this option's value
    args.append("--" + name if value is True else f"--{name}={value}")


def pos(value: object, what: str) -> str:
    """L4-0252: a name or path given as a positional CLI argument. One that starts with "-" would be read as an option (an MCP
    `up` with app "--clear-state" cleared the app's data), so it is refused; the CLI has no app, file or folder named like that."""
    v = str(value)
    if v.startswith("-"):
        raise ValueError(
            f'{what} must not start with "-" (it would be read as a command option): {v[:60]!r}'
        )
    return v


def tail(args: list[str], text: object) -> list[str]:
    """L4-0252: free text (typed text, a label) goes last, after `--`: the CLI reads it as text even when it starts with a dash"""
    return args + ["--", str(text)]


def numeric(value: object) -> int | float:
    """L4-0255: tool JSON is untrusted; numeric argv can never contain options."""
    import math

    if isinstance(value, bool) or not isinstance(value, (str, int, float)):
        raise ValueError("expected a finite number")
    try:
        n = float(value)
    except (ValueError, OverflowError):
        raise ValueError("expected a finite number") from None
    if not math.isfinite(n):
        raise ValueError("expected a finite number")
    return int(n) if n.is_integer() else n


DURATION = re.compile(r"\s*(?:(?:app|wall)\s*:\s*)?\d+(?:\.\d+)?\s*(?:ms|s)?\s*")


def duration(value: object) -> str | int | float:
    """lab 5 r5: a number, or a duration string (800ms, 1.5s, app:4s, wall:64s). Like numeric(): it can never be an option."""
    if (
        isinstance(value, str)
        and not isinstance(value, bool)
        and DURATION.fullmatch(value)
    ):
        try:
            return numeric(value)
        except ValueError:
            return value.strip()
    return numeric(value)


def argv_for(name: str, a: dict[str, Any]) -> list[str]:
    if name in EXPECT_TOOLS and a.get("expect") is not None:
        a = flat_expect(a)
    checks = expect_flags(a) if name in EXPECT_TOOLS else []
    rows = (
        ["--only=" + pos(a["only"], "only")]
        if name in ROW_TOOLS and a.get("only") is not None
        else []
    )
    if (
        (name in SETTLE_TOOLS and (a.get("strict") or a.get("no_wait")))
        or checks
        or rows
    ):
        rest = {
            k: v
            for k, v in a.items()
            if k not in ("strict", "no_wait", "only")
            and not (name in EXPECT_TOOLS and k in EXPECT_ARGS)
        }
        argv = _argv_for(name, rest)
        flags = (
            (["--strict"] if a.get("strict") else [])
            + (["--no-wait"] if a.get("no_wait") else [])
            + checks
            + rows
        )
        # DOGFOOD-3 F2: tap_label and type end in `-- TEXT`; an option after that separator is text to the parser
        # ("unrecognized arguments: --strict"), so the two go before it
        k = argv.index("--") if "--" in argv else len(argv)
        return argv[:k] + flags + argv[k:]
    return _argv_for(name, a)


def point_args(a: dict[str, Any]) -> list[str]:
    if a.get("ref") is not None:
        if a.get("x") is not None or a.get("y") is not None:
            raise ValueError("provide x and y or a ref")
        return [pos(a["ref"], "ref")]
    if a.get("x") is None or a.get("y") is None:
        raise ValueError("provide x and y or a ref")
    return [a["x"], a["y"]]


def _argv_for(name: str, a: dict[str, Any]) -> list[str]:
    a = dict(a)
    schema = STEP_SCHEMAS.get(name, {})
    for key, spec in schema.get("properties", {}).items():
        if key in a and spec.get("type") in ("number", "integer"):
            a[key] = numeric(a[key])
        elif key in a and spec.get("type") == ["number", "string"]:
            a[key] = duration(a[key])
    if name == "hold":
        for key in ("ms", "move_ms", "after_ms"):
            if key in a:
                a[key] = duration(a[key])
    if name == "double_tap":
        args = ["double-tap"] + point_args(a)
        flag(args, "hold", a.get("hold_ms"))
        flag(args, "gap", a.get("gap_ms"))
        return args
    if name == "expect":  # lab 5 r5
        args = ["expect"]
        for key in ("visible", "gone", "pixel"):
            for label in a.get(key) or []:
                args.append(
                    f"--{key}={label}"
                )  # one argv word: a label can never be read as an option
        for key in ("change", "navigated", "contains"):
            flag(args, key, bool(a.get(key)))
        flag(args, "timeout", a.get("timeout"))
        if a.get("step"):
            args.append("--step={}".format(a["step"]))
        return args
    if name == "wait_for":
        args = ["wait-for"]
        flag(args, "gone", bool(a.get("gone")))
        flag(args, "contains", bool(a.get("contains")))
        for label in a.get("fail_if") or []:
            args.append(
                f"--fail-if={label}"
            )  # one argv word: a label can never be read as an option
        flag(args, "ignore-alerts", bool(a.get("ignore_alerts")))
        flag(args, "new", bool(a.get("new")))
        flag(args, "appear-within", a.get("appear_within"))
        flag(args, "still-for", a.get("still_for"))
        flag(args, "timeout", a.get("timeout"))
        return tail(args, a["label"])
    if name == "tap":
        if a.get("locate") is not None:
            if any(a.get(key) is not None for key in ("x", "y", "ref")):
                raise ValueError("provide coordinates, a ref or locate")
            args = ["tap", "--locate=" + a["locate"]]
        else:
            args = ["tap"] + point_args(a)
        flag(args, "hold", a.get("hold_ms"))
        return args
    if name == "tap_text":
        args = ["tap", "--text={}".format(a["text"])]
        flag(args, "contains", bool(a.get("contains")))
        flag(args, "nth", a.get("nth"))
        flag(args, "wait", a.get("wait"))
        flag(args, "ocr-only", bool(a.get("ocr_only")))
        return args
    if name in ("tap_label", "find"):
        args = [name.replace("_", "-")]
        flag(args, "contains", bool(a.get("contains")))
        flag(args, "index", a.get("index"))
        flag(args, "wait", a.get("wait"))
        flag(args, "scroll", a.get("scroll"))
        flag(args, "scroll-dir", a.get("scroll_dir"))
        return tail(args, a["label"])
    if name == "swipe":
        return ["swipe", a["x1"], a["y1"], a["x2"], a["y2"], a.get("ms", 300)]
    if name == "pinch":
        point = point_args(a)
        args = (
            ["pinch", a["scale"], "--ref", point[0], "--duration", a.get("ms", 600)]
            if len(point) == 1
            else ["pinch", *point, a["scale"], a.get("ms", 600)]
        )
        flag(args, "distance", a.get("distance"))
        flag(args, "angle", a.get("angle"))
        return args
    if name == "multitouch":
        return ["multitouch", "-"]
    if name == "type":
        args = ["type"]
        flag(args, "via", a.get("via"))
        flag(args, "locate", a.get("locate"))
        flag(args, "into", a.get("into"))
        flag(args, "submit", a.get("submit"))
        flag(args, "index", a.get("index"))
        flag(args, "replace", bool(a.get("replace")))
        return tail(args, a["text"])
    if name == "hold":
        args = ["hold"] + point_args(a)
        flag(args, "ms", a.get("ms"))
        if a.get("to_x") is not None and a.get("to_y") is not None:
            args += ["--to", a["to_x"], a["to_y"]]
            flag(args, "move-ms", a.get("move_ms"))
            flag(args, "after-ms", a.get("after_ms"))
        return [str(x) for x in args]
    if name == "key":
        args = ["key"] + ([pos(a["name"], "key name")] if a.get("name") else [])
        flag(args, "count", a.get("count"))
        flag(args, "hold", a.get("hold"))
        flag(args, "down", bool(a.get("down")))
        flag(args, "up", bool(a.get("up")))
        flag(args, "timeline", a.get("timeline"))
        return args
    if name == "back":
        args = ["back"]
        flag(args, "timeout", a.get("timeout"))
        return args
    if name == "wait_stable":
        args = ["wait-stable", a.get("ms", 1000)]
        flag(args, "timeout", a.get("timeout"))
        flag(args, "or-after", a.get("or_after"))
        for k in ("region", "ignore"):
            for r in a.get(k) or ():
                flag(args, k, r)
        flag(args, "allow-moving", a.get("allow_moving"))
        flag(args, "whole", bool(a.get("whole")))
        return args
    raise ValueError("unknown tool " + name)


DO_STEP_EXAMPLE = '{"tool": "tap_label", "arguments": {"label": "General"}, "expect": {"visible": ["About"]}}'


DO_PRIMARY_ARG = {
    "tap_label": "label",
    "type": "text",
    "key": "name",
    "wait_for": "label",
}  # the one argument a bare value stands for


def normalize_do_step(step: object) -> object:
    """The shapes an agent writes for a step, as the {tool, arguments, expect} step do runs (eval run 1, S3: seven runs sent
    {"tap_label": "Username"} or "tap-label X" and were told only the Maestro command list). {tool: arguments} with the tool name as the
    key, a bare value for the tool's one main argument, and a CLI-style string are accepted; anything else is returned unchanged."""
    tools = set(DO_TOOLS)
    if isinstance(step, str):
        import shlex

        try:
            words = shlex.split(step)
        except ValueError:
            return step
        name = words[0].replace("-", "_") if words else ""
        rest = words[1:]
        if name not in tools:
            return step
        if name in DO_PRIMARY_ARG and len(rest) >= 1:
            return {"tool": name, "arguments": {DO_PRIMARY_ARG[name]: " ".join(rest)}}
        if name == "tap" and len(rest) == 2:
            try:
                return {
                    "tool": "tap",
                    "arguments": {"x": float(rest[0]), "y": float(rest[1])},
                }
            except ValueError:
                return step
        if name == "back" and not rest:
            return {"tool": "back", "arguments": {}}
        return step
    if not isinstance(step, dict) or "tool" in step:
        return step
    keys = [k for k in step if k != "expect"]
    if len(keys) != 1 or keys[0].replace("-", "_") not in tools:
        return step
    name, value = keys[0].replace("-", "_"), step[keys[0]]
    if isinstance(value, dict):
        arguments = dict(value)
    elif (
        name in DO_PRIMARY_ARG
        and isinstance(value, (str, int, float))
        and not isinstance(value, bool)
    ):
        arguments = {DO_PRIMARY_ARG[name]: value}
    elif name == "back" and value in (None, True, {}):
        arguments = {}
    else:
        return step
    out = {"tool": name, "arguments": arguments}
    if "expect" in step:
        out["expect"] = step["expect"]
    return out


def uses_flow_steps(steps: object) -> bool:
    if not isinstance(steps, list) or not 1 <= len(steps) <= 20:
        raise ValueError("do needs between 1 and 20 steps")
    steps[:] = [normalize_do_step(step) for step in steps]
    native = [isinstance(step, dict) and "tool" in step for step in steps]
    if any(native) and not all(native):
        raise ValueError(
            f"use tool steps or Maestro steps for a sequence, not both. A tool step is {DO_STEP_EXAMPLE}"
        )
    return not any(native)


def check_only(only: str | None) -> str | None:
    if only is not None and only not in ("buttons", "fields", "text", "all"):
        raise ValueError("only must be buttons, fields, text or all")
    return only


def screen_args(only: str | None) -> list[str]:
    return ["look", "--only=" + only] if only else ["look"]


def last_screen(pre: list[str], only: str | None = None) -> dict[str, Any]:
    try:
        code, out, _ = cli(pre + screen_args(only), timeout=5)
        result = json.loads(out.splitlines()[-1])
        if not code and isinstance(result, dict):
            if only:
                return {
                    key: result[key]
                    for key in ("rows", "gen", "rows_error")
                    if key in result
                }
            return {"labels": result.get("labels", [])}
    except (ValueError, IndexError, OSError, subprocess.TimeoutExpired):
        pass
    return {"rows" if only else "labels": []}


def last_labels(pre: list[str]) -> list[Any]:
    return last_screen(pre).get("labels", [])


def step_plan(
    steps: object, device: str | None = None
) -> list[tuple[list[str], list[str] | None, bytes | None]]:
    uses_flow_steps(steps)
    assert isinstance(steps, list)
    plan = []
    for index, step in enumerate(steps, 1):
        try:
            if not isinstance(step, dict) or set(step) - set(DO_STEP["properties"]):
                raise ValueError("use tool, arguments and expect")
            tool = step.get("tool")
            if tool not in DO_TOOLS:
                raise ValueError("tool must be one of " + ", ".join(DO_TOOLS))
            a = step.get("arguments", {})
            schema = STEP_SCHEMAS[tool]
            if not isinstance(a, dict):
                raise ValueError("arguments must be an object")
            if set(a) - set(schema["properties"]) or set(schema["required"]) - set(a):
                raise ValueError(f"{tool} invalid step arguments")
            if a.get("device", device) != device:
                raise ValueError("steps use the device selected on do")
            if (
                a.get("then") not in (None, "look")
                or a.get("then")
                and a.get("no_wait")
            ):
                raise ValueError('then must be "look" and requires waiting')
            expect = step.get("expect")
            if expect is not None:
                allowed = DO_STEP["properties"]["expect"]["properties"]
                if not isinstance(expect, dict) or set(expect) - set(allowed):
                    raise ValueError(
                        "expect supports visible, gone, contains and timeout"
                    )
                lists = [expect.get(key, []) for key in ("visible", "gone")]
                if any(
                    not isinstance(v, list)
                    or any(not isinstance(label, str) or not label for label in v)
                    for v in lists
                ):
                    raise ValueError("visible and gone are lists of labels")
                if not any(lists):
                    raise ValueError("expect needs at least one visible or gone label")
            data = None
            if tool == "multitouch":
                fingers = [
                    [[numeric(value) for value in sample] for sample in finger]
                    for finger in a["fingers"]
                ]
                frame_ms = numeric(a.get("frame_ms", 16))
                data = json.dumps({"fingers": fingers, "frame_ms": frame_ms}).encode()
            plan.append(
                (
                    argv_for(tool, a),
                    argv_for("expect", expect) if expect else None,
                    data,
                )
            )
        except (TypeError, ValueError, KeyError) as e:
            raise ValueError(f"do step {index}: {e}") from e
    return plan


def run_steps(
    pre: list[str], steps: object, *, only: str | None = None
) -> dict[str, Any]:
    plan = step_plan(steps, pre[-1] if pre else None)
    for index, (action, expectation, data) in enumerate(plan, 1):
        for stage, argv in [("action", action), ("expect", expectation)]:
            if argv is None:
                continue
            try:
                source = (
                    {"input_data": data}
                    if stage == "action" and data is not None
                    else {}
                )
                code, out, _ = cli(pre + argv, timeout=1800, **source)
                record = json.loads(out.splitlines()[-1])
                if not isinstance(record, dict):
                    raise ValueError("result is not an object")
            except subprocess.TimeoutExpired:
                code, record = 5, {"error": "timeout", "message": "step timed out"}
            except (ValueError, IndexError):
                code, record = (
                    1,
                    {
                        "error": "invalid-result",
                        "message": "step returned no JSON record",
                    },
                )
            reason = action_failure(record) if stage == "action" else None
            if code or record.get("ok") is not True or reason:
                if reason:
                    record.setdefault("error", reason)
                context = last_screen(pre, only)
                return dict(
                    record,
                    **{k: v for k, v in context.items() if k not in record},
                    ok=False,
                    steps_done=index - 1,
                    failed_step=index,
                    failed_at=stage,
                )
            if stage == "action":
                action_text = out
    result = (
        then_look(pre, action_text, only=only) if only else then_look(pre, action_text)
    )
    return dict(result, steps_done=len(plan))


def unsettled_effect(effect: dict[str, Any]) -> bool:
    """the action's effect says the screen may still change: pixels behind the tree, or a target that was animating"""
    return bool(
        effect.get("screen_may_be_stale")
        or effect.get("target_animating")
        or effect.get("unjudged")
    )


def then_look(
    pre: list[str], action_text: str, *, only: str | None = None
) -> dict[str, Any]:
    """The action already ran. If a follow-up fails, identify it so the client knows whether to retry the action."""
    stage = "settle"
    stale_effect = None
    try:
        action = json.loads(action_text.splitlines()[-1])
        effect = action.get("effect") or {}
        if effect.get("screen_may_be_stale"):
            stale_effect = effect
        reason = action_failure(action)
        if reason:
            return dict(action, ok=False, error=reason, failed_at="action")
        # dj-field B11: the action's own settle does not stand when its effect says the screen was not done (pixels behind
        # the tree, or the target still animating): DJ's next tap landed on a link that scrolled under rows read too early.
        settled = action.get("settled") is True and not unsettled_effect(effect)
        for step, argv in [
            ("settle", ["wait-stable", "500", "--or-after", "wall:5s"]),
            ("settle-again", ["wait-stable", "500", "--or-after", "wall:5s"]),
            ("look", screen_args(only)),
        ]:
            stage = step
            if step.startswith("settle") and settled:
                continue
            code, out, err = cli(pre + argv, timeout=120)
            record = json.loads(out.splitlines()[-1])
            if code or record.get("ok") is not True:
                record.update(ok=False, failed_at=stage, action_completed=True)
                break
            if step.startswith("settle"):
                settled = record.get("still") is True
        else:
            diagnostics = {
                key: record[key]
                for key in (
                    "labels_error",
                    "labels_note",
                    "labels_total",
                    "nodes_total",
                    "nodes_hidden",
                    "nodes",
                )
                if key in record
            }
            if only:
                screen = {
                    key: record[key]
                    for key in ("gen", "rows", "rows_error")
                    if key in record
                }
                if record.get("rows_error"):
                    screen.update(
                        ok=False,
                        error="rows-unavailable",
                        failed_at="look",
                        action_completed=True,
                    )
                if action.get("settle_ms") is not None:
                    screen["settle_ms"] = action["settle_ms"]
                record = {"ok": True, "settled": settled, **screen}
            else:
                record = {
                    "ok": True,
                    "labels": record.get("labels", []),
                    "settled": settled,
                    **diagnostics,
                }
    except subprocess.TimeoutExpired:
        record = {
            "ok": False,
            "error": "timeout",
            "message": "screen follow-up timed out",
            "failed_at": stage,
            "action_completed": True,
        }
    except (ValueError, IndexError, AttributeError):
        record = {
            "ok": False,
            "error": "invalid-result",
            "message": "screen follow-up returned no JSON record",
            "failed_at": stage,
            "action_completed": True,
        }
    if stale_effect:
        return {**record, "effect": stale_effect}
    return record


def command(
    a: argparse.Namespace,
    device: str | None,
    flow: Callable[..., dict[str, Any]],
    fail: type[Any],
    focused_note: str,
) -> dict[str, Any]:
    try:
        raw = sys.stdin.buffer.read((1 << 20) + 1)
        if len(raw) > 1 << 20:
            raise ValueError("do reads at most 1 MiB of JSON")
        plan = json.loads(raw)
        if not isinstance(plan, dict) or set(plan) != {"steps"}:
            raise ValueError("do reads a JSON object with a steps array")
        pre = ["--device", device] if device else []
        only = getattr(a, "only", None)
        if uses_flow_steps(plan["steps"]):
            args = argparse.Namespace(
                file="inline-do", output=None, dry_run=False, strict=True
            )
            try:
                report = flow(args, inline=plan["steps"])
            except fail as e:
                step = (e.extra.get("failure") or {}).get("step")
                return {
                    "ok": False,
                    "error": e.kind,
                    "message": e.message,
                    "failed_step": step,
                    "steps_done": e.extra.get("passed", 0),
                    **last_screen(pre, only),
                }
            notes = [
                {"step": row["n"], "message": focused_note}
                for row in report.get("steps", [])
                if row.get("detail", {}).get("effect", {}).get("already_focused")
            ]
            return {
                "ok": True,
                "steps_done": report["passed"],
                **last_screen(pre, only),
                **({"notes": notes} if notes else {}),
            }
        return (
            run_steps(pre, plan["steps"], only=only)
            if only
            else run_steps(pre, plan["steps"])
        )
    except ValueError as e:
        raise fail("usage", str(e)) from e
