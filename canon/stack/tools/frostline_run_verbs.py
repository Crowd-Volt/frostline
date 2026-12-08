"""Read the code-mode route contract and translate typed options into bounded CLI calls."""

import fcntl
import functools
import json
import math
import os
import re
import stat
import sys
import time
from pathlib import Path
from typing import Any

import frostline_artifacts as artifacts
import frostline_code_mode as code_mode
import frostline_run_policy as auth
import frostline_session as session

MAX_TEXT = 4096
MAX_ITEMS = 96
RESULT_FIELDS = frozenset(
    """
ok error message cmd state session device profile devices owner app apps name version title bundle_id count
live running launch_failure remaining_s ready_by app_alive supervisor_alive runtime_stopped cleanup_verified cleanup stopped
shutdown_resources generation relaunch_s boot phases ui format out files frames summary processes role threads
pid pids stats fps cpu memory rss elapsed_s wall_ms render_ms w h scale native orientation interface followed
appearance applied_scenes settled changed effect effect_observed steps results supported present_ns
labels labels_total rows rows_total nodes tree screen diff baseline verdict blank_pct dominant_colour
hits found matches label x y c confidence text language logs lines cursor source size bytes status
run runs disk reclaimable planned before after limits down detail checks next ports forwards address host port
forward_down id reach target_health target_checked_at localhost_mapped localhost_why ended ended_at
url loopback registered build added removed targets report archive diagnostic pass failed tests passed skipped
available result docs verbs examples content plan warnings anomalies truncated
changed_vs_last gen refs partial frozen frame index expected first_unmet presented snapshots snapshot quota action posture
applied shift served misses moves values samples stutters missed missed_frames layers samples_total target_fps
limits report steps summary analysis proof saved renamed replaced files bytes
on t_start time_scale timeline t hitch_count hitches t_s gap_ms span_s period_ms app_fps missed_total element
element_held_frames time_base cx cy opacity sx sy angle distance duration_ms duration_s overshoot_pct residual_rms
outputs n target accepted phase available why clock clock_why state ready_by profile root sha256 subject image_attached image_reason image_bounds image_scale image_error
met step waited_app_ms timeout_s timeout_default slow parent paused_ms waited_ms method copied not_copied recent_writes_may_be_missing ends
""".split()
)
PRIVATE_KEY = re.compile(
    r"(^|[_-])(secret|password|token|authorization|credential|env|cookie|argv|path)([_-]|$)",
    re.I,
)
URL = re.compile(r"(?i)\b[a-z][a-z0-9+.-]{1,20}://[^\s<>]+")
SENSITIVE = re.compile(
    r"(?i)\b(token|secret|password|authorization|cookie)\s*[:=]\s*[^\s,;]+"
)


@functools.lru_cache(maxsize=1)
def routes() -> dict[str, Any]:
    return code_mode.routes()


def artifact_path(root: Path, value: object, *, output: bool = False) -> str:
    """Use only regular names inside the caller's artifact area, with no symlink traversal."""
    if not isinstance(value, str) or len(value) > 240:
        raise ValueError("artifact paths need a relative file name")
    path = Path(value)
    if (
        path.is_absolute()
        or not path.parts
        or ".." in path.parts
        or value.startswith(("-", "~"))
    ):
        raise ValueError("artifact paths must stay in the caller area")
    if artifacts.PRIVATE_NAMES.intersection(path.parts) or (
        path.parts[0] == "out" and len(path.parts) == 1
    ):
        raise ValueError(
            "artifact catalog is accessible through artifacts.list and artifacts.read"
        )
    if output and path.parts[0] != "out":
        raise ValueError("output paths start with out/")
    # Local output names remain usable as inputs to later script calls of the
    # same agent session. The installed client and HTTP file routes cannot fetch
    # this private workspace.
    dest = (
        workspace(root).joinpath(*path.parts[1:])
        if path.parts[0] == "out"
        else root / path
    )
    if dest.resolve() != dest or not dest.is_relative_to(root):
        raise ValueError("artifact paths cannot use symlinks")
    return str(dest)


def workspace(root: Path) -> Path:
    """the run's agent session's own out/ (REVIEW-2008 J1): no session reads, overwrites or publishes another's outputs"""
    area = root / "out" / artifacts.WORKSPACE
    mine = area / (session.run_session() or "_none")
    if not (mine / MARK).is_file():
        _claim_area(area, mine)
    return mine


LEGACY, MARK = "_legacy", ".session"


def _claim_area(area: Path, mine: Path) -> None:
    """REVIEW-2008b L6: a session's area is a folder this code made for it (it holds MARK). Anything else at its name (a flat
    output from before 0.1, out/NAME, or a person's copy) is no session's: it moves to out/.code/_legacy, which no session id
    can name (ids start with a letter or digit), and a person still reads it there. Under a lock, so two runs make one area."""
    area.mkdir(mode=0o700, parents=True, exist_ok=True)
    with open(area / ".area.lock", "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if (mine / MARK).is_file():
            return
        if os.path.lexists(mine):
            (area / LEGACY).mkdir(mode=0o700, exist_ok=True)
            os.rename(mine, area / LEGACY / f"{mine.name}.{time.time_ns()}")
        mine.mkdir(mode=0o700)
        (mine / MARK).touch(mode=0o600)


def caller_path(kind: str, value: object) -> object:
    """a path an agent writes the way it would on its own machine (/tmp/motion, motion) names the same file in its area:
    out/motion. Only the last part of an absolute path is kept; the area check in artifact_path still applies."""
    if kind not in ("PI", "PO", "PO-") or not isinstance(value, str) or not value:
        return value
    if value.startswith("/"):
        tail = Path(value).name
        value = f"out/{tail}" if tail and tail not in ("..", ".") else value
    elif (
        kind != "PI"
        and not value.startswith("out/")
        and not value.startswith(("-", "~", "."))
    ):
        value = f"out/{value}"
    return value


NUMBER = re.compile(r"-?[0-9]{1,9}(\.[0-9]{1,6})?")


def coerce_number(value: object) -> object:
    if isinstance(value, str) and NUMBER.fullmatch(value):
        return float(value) if "." in value else int(value)
    return value


def value_for(kind: str, value: object, root: Path) -> str:
    if kind == "C" and type(value) in (int, float):
        return value_for("N", value, root)
    if kind.startswith("N"):
        value = coerce_number(value)
    if kind.startswith("N"):
        if (
            isinstance(value, bool)
            or not isinstance(value, (int, float))
            or not math.isfinite(value)
        ):
            raise ValueError("expected a finite number")
        if ":" in kind and not 0 <= value <= float(kind.split(":", 1)[1]):
            raise ValueError("number is outside the declared interval")
        return str(value)
    if (
        not isinstance(value, str)
        or not value
        # "J" is a JSON document: the run's request limit already bounds it
        or (kind != "J" and len(value) > MAX_TEXT)
        or any(ord(c) < 32 for c in value)
    ):
        raise ValueError("expected bounded text without control characters")
    if kind != "L" and value.startswith("--"):
        raise ValueError("flag-like values are refused")
    if kind == "RUN" and not auth.RUNNAME.fullmatch(value):
        raise ValueError("expected a run name")
    if kind == "W" and (not auth.WORD.fullmatch(value) or not value.strip(" .")):
        raise ValueError("expected a short word")
    if kind in ("PI", "PO", "PO-"):
        return artifact_path(root, value, output=kind != "PI")
    if kind == "A" and not auth.APPNAME.fullmatch(value):
        return artifact_path(root, value)
    if kind == "APP" and not auth.APPNAME.fullmatch(value):
        raise ValueError("expected an app name or use the app artifact option")
    return value


def vector(value: object, count: int) -> list[Any]:
    if not isinstance(value, list) or len(value) != count:
        raise ValueError(f"expected {count} arguments")
    return value


def option_type(kind: str) -> str:
    """Type notation for an option in a legacy JSON step"""
    if kind == "F":
        return "boolean"
    if kind == "N2":
        return "[number, number]"
    if kind == "COND":
        return '["first-ui" | "ready" | "device-gone" | "cache-ready" | "background-idle"] | ["run-done" | "file", string]'
    if kind.startswith("N"):
        return "number"
    if kind == "C":
        return "number | string"
    if kind.endswith("+"):
        return "string[]"
    return "string"


def verb_usage(name: str) -> str:
    """One line describing a legacy JSON step"""
    route = routes()[name]
    params = [option_type(kind) for kind in route["pos"]]
    for i, choices in enumerate(route.get("choices", [])):
        params[i] = " | ".join(json.dumps(x) for x in choices)
    required = route.get("min_pos", 0)
    fields = []
    if params:
        fields.append(
            "pos: ["
            + ", ".join(
                f"{kind}{'' if i < required else '?'}" for i, kind in enumerate(params)
            )
            + "]"
        )
    flags = route["flags"]
    if flags:
        need = route.get("required_flags", [])
        shown = sorted(flags.items(), key=lambda item: (item[0] not in need, item[0]))[
            :24
        ]
        more = "; ..." if len(flags) > len(shown) else ""
        fields.append(
            ("flags: {" if need else "flags?: {")
            + "; ".join(
                f'"{flag[2:]}"{"" if flag in need else "?"}: {option_type(kind)}'
                for flag, kind in shown
            )
            + more
            + "}"
        )
    return f"{name} step" + (": {" + ", ".join(fields) + "}" if fields else "")


SAFE_KEY = re.compile(r"[A-Za-z][A-Za-z0-9_.-]{0,39}")
CAMEL = re.compile(r"(?<=[a-z0-9])([A-Z])")


def shown_key(key: object) -> str:
    """a guest-supplied key name, only when it is a plain identifier (never echo arbitrary text)"""
    return key if isinstance(key, str) and SAFE_KEY.fullmatch(key) else "<an option>"


def flag_name(key: str) -> str:
    """clearState, clear_state and clear-state all name --clear-state"""
    return CAMEL.sub(r"-\1", key).replace("_", "-").lower()


class VerbArgsError(ValueError):
    """A malformed CLI route argument, with the accepted step shape"""

    kind = "usage"

    def __init__(
        self,
        verb: object,
        argument: str,
        problem: str,
        did_you_mean: list[str] | None = None,
    ) -> None:
        self.verb = shown_key(verb)
        self.argument = argument
        self.accepted = (
            verb_usage(verb) if isinstance(verb, str) and verb in routes() else None
        )
        self.did_you_mean = did_you_mean or []
        hint = (
            f" Did you mean {', '.join(self.did_you_mean)}?"
            if self.did_you_mean
            else ""
        )
        shape = f" Accepted: {self.accepted}" if self.accepted else ""
        super().__init__(f"{self.verb}: {argument} {problem}.{hint}{shape}")

    def record(self) -> dict[str, Any]:
        out: dict[str, Any] = {"argument": self.argument}
        if self.accepted:
            out["accepted"] = self.accepted
        if self.did_you_mean:
            out["did_you_mean"] = self.did_you_mean
        return out


def _close(word: str, names: list[str]) -> list[str]:
    import difflib

    return difflib.get_close_matches(word, names, n=3, cutoff=0.6)


def normal_args(
    name: str, route: dict[str, Any], args: object, *, admin: bool = True
) -> tuple[list[Any], dict[str, Any], dict[str, Any]]:
    """(pos, flags, rest) from what an agent writes: {pos, flags}, a bare list or value for pos, flags at the top level,
    opts/options for flags, camelCase or snake_case flag names and one string for a list flag"""
    if isinstance(args, list):
        args = {"pos": args}
    elif isinstance(args, (str, int, float)) and not isinstance(args, bool):
        args = {"pos": [args]}
    if not isinstance(args, dict):
        raise VerbArgsError(name, "the second argument", "is not an object")
    admin_flags = route.get("admin_flags", {})
    declared = route["flags"] | (admin_flags if admin else {})
    holders = [key for key in ("flags", "opts", "options") if key in args]
    if len(holders) > 1:
        raise VerbArgsError(
            name, " and ".join(holders), "both hold flags: use flags only"
        )
    raw = args.get(holders[0], {}) if holders else {}
    if not isinstance(raw, dict):
        raise VerbArgsError(name, holders[0], "is not an object of flags")
    loose = {
        key: value
        for key, value in args.items()
        if key not in ("pos", "image", *holders)
    }
    flags: dict[str, Any] = {}
    for key, value in [*raw.items(), *loose.items()]:
        if not isinstance(key, str):
            raise VerbArgsError(name, "a flag name", "is not text")
        flag = flag_name(key)
        if not admin and "--" + flag in admin_flags:
            raise auth.Refused(
                403, "scope", f"{name} needs admin permission for this option"
            )
        if "--" + flag not in declared:
            where = (
                "is not an option of this verb"
                if key in raw
                else "is not pos, flags, image or an option of this verb"
            )
            raise VerbArgsError(
                name,
                shown_key(key),
                where,
                [f'flags["{c[2:]}"]' for c in _close("--" + flag, sorted(declared))],
            )
        if flag in flags:
            raise VerbArgsError(name, shown_key(key), "is given twice")
        kind = declared["--" + flag]
        if kind.endswith("+") and isinstance(value, str):
            value = [value]
        flags[flag] = (
            coerce_number(value) if kind.startswith("N") and kind != "N2" else value
        )
    pos = args.get("pos", route.get("default_pos", []))
    if isinstance(pos, (str, int, float)) and not isinstance(pos, bool):
        pos = [pos]
    return pos, flags, {"image": args["image"]} if "image" in args else {}


def normalized(name: object, args: object, *, admin: bool = True) -> dict[str, Any]:
    """the {pos, flags[, image]} an agent meant: normal_args, then path arguments as caller paths (/tmp/mp -> out/mp; flag paths stay
    strict) and the default
    output folder (motion stop -> out/motion). The broker derives outputs and budgets from this, the same as translate."""
    if not isinstance(name, str) or name not in routes():
        raise VerbArgsError(
            name,
            "the verb name",
            "is not a code-mode verb",
            _close(name, sorted(routes())) if isinstance(name, str) else None,
        )
    route = routes()[name]
    pos, flags, extra = normal_args(name, route, args, admin=admin)
    if isinstance(pos, list):
        kinds = list(route["pos"])
        outputs = route.get("outputs_on") or {}
        if pos and isinstance(pos[0], str) and pos[0] in outputs:
            index = outputs[pos[0]]
            if (
                len(pos) == index
            ):  # motion stop with no folder: out/motion, the folder a later analyze names
                pos = [*pos, f"out/{name}"]
            if index < len(kinds):
                kinds[index] = "PO"
        pos = [
            caller_path(kind, value) for kind, value in zip(kinds, pos, strict=False)
        ] + pos[len(kinds) :]
    return {"pos": pos, "flags": flags, **extra}


def checked_route(
    name: object, rec: dict[str, Any] | None, device: str | None
) -> dict[str, Any]:
    if not isinstance(name, str) or name not in routes():
        raise VerbArgsError(
            name,
            "the verb name",
            "is not a code-mode verb",
            _close(name, sorted(routes())) if isinstance(name, str) else None,
        )
    route = routes()[name]
    if rec is not None and not auth.is_admin(rec):
        if auth.device_for(rec, device) != device:
            raise auth.Refused(
                403, "scope", "the token needs permission for the selected device"
            )
        scope = route["scope"]
        required = (scope,) if isinstance(scope, str) else scope
        if not auth.scopes_of(rec).intersection(required):
            raise auth.scope_refusal(rec, name, tuple(required))
    return route


def translate(
    name: str,
    args: dict[str, Any],
    root: Path,
    rec: dict[str, Any] | None,
    device: str | None,
) -> tuple[dict[str, Any], list[str]]:
    route = checked_route(name, rec, device)
    norm = normalized(name, args, admin=rec is None or auth.is_admin(rec))
    pos, flags = norm["pos"], norm["flags"]
    extra = {"image": norm["image"]} if "image" in norm else {}
    if not isinstance(pos, list):
        raise VerbArgsError(name, "pos", "is not a list")
    if not route.get("min_pos", 0) <= len(pos) <= len(route["pos"]):
        least, most = route.get("min_pos", 0), len(route["pos"])
        raise VerbArgsError(
            name,
            "pos",
            f"has {len(pos)} value(s); this verb takes {least}"
            + (f" to {most}" if most != least else ""),
        )
    if "image" in extra and (
        not route.get("screen") or type(extra["image"]) is not bool
    ):
        raise VerbArgsError(name, "image", "is a boolean, and only on a screen verb")
    fixed = route["cli"]
    kinds = list(route["pos"])
    if (
        pos
        and route.get("outputs_on")
        and isinstance(pos[0], str)
        and pos[0] in route["outputs_on"]
    ):
        index = route["outputs_on"][pos[0]]
        if len(pos) < index:
            raise VerbArgsError(
                name,
                f"pos[{index}]",
                f"is required after {json.dumps(pos[0])}: an output folder under out/",
            )
        kinds[index] = "PO"
    parsed_pos = []
    for i, (kind, value) in enumerate(zip(kinds, pos, strict=False)):
        try:
            if (
                route.get("pos_first")
                and kind in ("W", "T")
                and isinstance(value, str)
                and value.startswith("-")
            ):
                # these routes put positionals before options with no `--`: a leading `-` would read as an option
                raise ValueError("a leading - is refused")
            parsed_pos.append(value_for(kind, caller_path(kind, value), root))
        except ValueError as error:
            raise VerbArgsError(name, f"pos[{i}]", f"was refused ({error})") from None
    for index, choices in enumerate(route.get("choices", [])):
        if len(parsed_pos) <= index or parsed_pos[index] not in choices:
            raise VerbArgsError(
                name,
                f"pos[{index}]",
                "must be one of " + ", ".join(json.dumps(c) for c in choices),
            )
    try:
        opts, tail = _flag_argv(name, route, flags, root, rec)
    except VerbArgsError:
        raise
    except ValueError as error:
        raise VerbArgsError(name, "flags", f"were refused ({error})") from None
    missing = [
        flag[2:] for flag in route.get("required_flags", []) if flag[2:] not in flags
    ]
    if missing:
        raise VerbArgsError(name, "flags." + missing[0], "is required")
    # The subcommand selector is a fixed manifest entry, never guest argv.
    if route.get("pos_first"):
        argv = [*fixed, *parsed_pos, *opts, *tail]
    else:
        argv = [
            *fixed,
            *opts,
            *(["--"] if any(v.startswith("-") for v in parsed_pos) else []),
            *parsed_pos,
            *tail,
        ]
    return route, argv


def _flag_argv(
    name: str,
    route: dict[str, Any],
    flags: dict[str, Any],
    root: Path,
    rec: dict[str, Any] | None,
) -> tuple[list[str], list[str]]:
    opts: list[str] = []
    tail: list[str] = []
    for key, value in flags.items():
        flag = "--" + key
        kind = route["flags"].get(flag)
        if kind is None:
            kind = route.get("admin_flags", {}).get(flag)
            if kind is None:
                raise VerbArgsError(
                    name, "flags." + shown_key(key), "is not an option of this verb"
                )
            if rec is not None and not auth.is_admin(rec):
                raise auth.Refused(
                    403,
                    "scope",
                    f"{name} needs admin permission for this option",
                )
        try:
            tail = append_flag(flag, kind, value, root, opts) or tail
        except ValueError as error:
            raise VerbArgsError(
                name,
                "flags." + shown_key(key),
                f"was refused ({error}); it takes {option_type(kind)}",
            ) from None
    return opts, tail


def append_flag(
    flag: str, kind: str, value: object, root: Path, opts: list[str]
) -> list[str] | None:
    """append FLAG's argv to OPTS; a wait condition returns its tail instead"""
    if kind == "F":
        if type(value) is not bool:
            raise ValueError("flag requires a boolean")
        if value:
            opts.append(flag)
    elif kind == "N2":
        opts += [flag, *(value_for("N", v, root) for v in vector(value, 2))]
    elif kind == "COND":
        if (
            not isinstance(value, list)
            or not value
            or not isinstance(value[0], str)
            or value[0] not in auth.WAIT_CONDS
        ):
            raise ValueError("expected a declared wait condition")
        extra = auth.WAIT_CONDS[value[0]]
        vector(value, 2 if extra else 1)
        return [flag, value[0], *([value_for(extra, value[1], root)] if extra else [])]
    elif kind.endswith("+"):
        if not isinstance(value, list) or len(value) > 32:
            raise ValueError("expected at most 32 option values")
        opts.extend(flag + "=" + value_for(kind[:-1], v, root) for v in value)
    else:
        opts.append(flag + "=" + value_for(kind, value, root))
    return None


def read_plan(path: Path | str) -> bytes:
    with os.fdopen(
        os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb"
    ) as source:
        if not stat.S_ISREG(os.fstat(source.fileno()).st_mode):
            raise ValueError("expected a regular plan file")
        data = source.read((1 << 20) + 1)
    if len(data) > 1 << 20:
        raise ValueError("plan exceeds 1 MiB")
    return data


ADMIN_ONLY_HINT_FLAGS = ("--lab-validation",)


def safe_next(hint: object) -> bool:
    return not isinstance(hint, str) or not any(
        flag in hint for flag in ADMIN_ONLY_HINT_FLAGS
    )


def project(result: dict[str, Any]) -> dict[str, Any]:
    """A total projection with no unbounded tool fields, paths or credentials."""

    def clean(node: object, depth: int) -> object:
        if depth == 0:
            return None
        if isinstance(node, dict):
            return {
                key[:80]: clean(item, depth - 1)
                for key, item in list(node.items())[:MAX_ITEMS]
                if isinstance(key, str)
                and key not in ("png_b64", "_images")
                and (key != "next" or safe_next(item))
                and not PRIVATE_KEY.search(key)
            }
        if isinstance(node, list):
            return [clean(item, depth - 1) for item in node[:MAX_ITEMS]]
        if isinstance(node, str):
            if node.startswith(
                (
                    "/home/",
                    "/var/",
                    "/tmp/",
                    "/opt/",
                    "/run/",
                    "/etc/",
                    "/proc/",
                    "/sys/",
                )
            ):
                return "[artifact path]"
            return URL.sub("[url]", SENSITIVE.sub("[redacted]", node[:1024]))
        return node if node is None or type(node) in (int, float, bool) else None

    projected = clean(
        {key: value for key, value in result.items() if key in RESULT_FIELDS}, 6
    )
    assert isinstance(projected, dict)
    if len(json.dumps(projected, ensure_ascii=False).encode()) > 64 * 1024:
        return {
            key: projected[key]
            for key in ("ok", "error", "message", "state", "count")
            if key in projected
        } | {"truncated": True}
    assert isinstance(projected, dict)
    return projected


def artifact_root(rec: dict[str, Any] | None, state: Path) -> Path:
    """Where a run's files live: the member's own folder for no authority or an unpinned administrator, else the token's own area.
    A delegated authority with no valid name and id is refused, never given the member's folder (REVIEW-goru-jail finding 1)."""
    auth.require_identity(rec)
    if rec is None or (not auth.delegated(rec) and "name" not in rec):
        return (state / "code-mode-files").resolve()
    return auth.area(rec).resolve()


def generic_outputs(
    route: dict[str, Any], options: dict[str, Any], root: Path
) -> list[Path]:
    """Derive output paths from the checked manifest, never from a device reply."""
    flags = options.get("flags", {})
    pos = options.get("pos", [])
    kinds = list(route["pos"])
    if pos and isinstance(pos[0], str) and pos[0] in route.get("outputs_on", {}):
        kinds[route["outputs_on"][pos[0]]] = "PO"
    sources = [
        value for kind, value in zip(kinds, pos, strict=False) if kind in ("PO", "PO-")
    ]
    sources.extend(
        value
        for key, value in flags.items()
        if route["flags"].get("--" + key) in ("PO", "PO-")
    )
    return [Path(artifact_path(root, value, output=True)) for value in sources]


def rename(args: dict[str, Any], names: dict[str, str]) -> dict[str, Any]:
    return {names.get(key, key): value for key, value in args.items()}


def condition_flags(args: dict[str, Any], *, prefix: str = "") -> dict[str, Any]:
    flags: dict[str, Any] = {}
    for key, value in args.items():
        if key in ("visible", "gone") and isinstance(value, str):
            value = [value]
        if key == "timeout":
            value = f"{value}s"
        flags[prefix + key] = value
    return flags


DRAG_HOLD_MS = 1000


def gesture_args(args: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    """the route and its arguments of one d.gesture({kind, ...}) call"""
    kind = args["kind"]
    flags = condition_flags(args.get("expect", {}), prefix="expect-")
    if kind == "multitouch":
        if "planFile" in args:  # a staged file
            return "gesture-multitouch", {"pos": [args["planFile"]], "flags": flags}
        flags["plan-json"] = script_json(args["plan"], separators=(",", ":"))
        return "gesture-multitouch", {"pos": [], "flags": flags}
    if kind == "rotate":
        if "durationMs" in args:
            flags["ms"] = args["durationMs"]
        if "distance" in args:
            flags["distance"] = args["distance"]
        pos = [args["center"]["x"], args["center"]["y"], args["degrees"]]
        return "gesture-rotate", {"pos": pos, "flags": flags}
    if kind == "pinch":
        pos = [args["center"]["x"], args["center"]["y"], args["scale"]]
        if "durationMs" in args:
            flags["ms"] = args["durationMs"]
        return "gesture-pinch", {"pos": pos, "flags": flags}
    flags["hold-ms"] = args.get("holdMs", DRAG_HOLD_MS)
    pos = [args[end][axis] for end in ("fromPoint", "to") for axis in ("x", "y")]
    return "gesture-drag", {"pos": pos, "flags": flags}


def watch_duration(value: object, unit: str) -> float:
    from frostline_cliux import DUR_RE

    match = DUR_RE.fullmatch(str(value))
    if not match or match[1] == "wall":
        raise ValueError("watch durations need a number of app seconds or milliseconds")
    amount = float(match[2])
    source = match[3] or unit
    if source != unit:
        amount = amount / 1000 if unit == "s" else amount * 1000
    if not math.isfinite(amount):
        raise ValueError("watch duration must be finite")
    return amount


WATCH_STEP_VERBS = ("tap", "type", "key", "swipe", "gesture", "wait")
WATCH_MAX_STEPS = 12


def watch_steps(text: str) -> list[dict[str, Any]]:
    """`watch --during "tap Save; wait Done"`: the steps, each a CLI command line without the word frostline, as typed calls.
    A step is one of tap, type, key, swipe, gesture or wait on this device, as the caller; `;` inside quotes belongs to the step."""
    import shlex

    lexer = shlex.shlex(text, posix=True, punctuation_chars=";")
    lexer.whitespace_split = True
    try:
        words = list(lexer)
    except ValueError as error:
        raise ValueError(f"--during: {error}") from error
    steps: list[list[str]] = [[]]
    for word in words:
        if word == ";":
            steps.append([])
        else:
            steps[-1].append(word)
    steps = [step for step in steps if step]
    if not 1 <= len(steps) <= WATCH_MAX_STEPS:
        raise ValueError(f"--during needs 1 to {WATCH_MAX_STEPS} steps separated by ;")
    return [watch_step(step) for step in steps]


def watch_step(words: list[str]) -> dict[str, Any]:
    """one step's words as the {name, args} the typed compiler takes"""
    verb = words[0]
    if verb not in WATCH_STEP_VERBS:
        raise ValueError(
            f"--during {verb}: a step is {', '.join(WATCH_STEP_VERBS)} (up, down and relaunch would change the session being watched)"
        )
    step = verb
    if verb == "gesture":
        step, words = f"gesture-{words[1] if len(words) > 1 else ''}", words[1:]
        if step not in routes():
            raise ValueError("--during gesture takes pinch, drag, rotate or multitouch")
    route = routes()[step]
    kinds = route["flags"]
    pos: list[Any] = []
    flags: dict[str, Any] = {}
    rest = iter(words[1:])
    literal = False
    for word in rest:
        if literal or not word.startswith("--"):
            pos.append(word)
            continue
        if word == "--":
            literal = True
            continue
        name, equals, value = word.partition("=")
        kind = kinds.get(name)
        if kind is None:
            raise ValueError(f"--during {verb}: no option {name}")
        key = name[2:]
        if kind == "F":
            flags[key] = True
            continue
        if not equals:
            value = next(rest, None)
            if value is None:
                raise ValueError(f"--during {verb} {name} needs a value")
        if kind.endswith("+"):
            flags.setdefault(key, []).append(value)
        elif kind.startswith("N") and (verb, name) != ("gesture", "--ms"):
            try:
                number = float(value)
            except ValueError as error:
                raise ValueError(f"--during {verb} {name} takes a number") from error
            if not math.isfinite(number):
                raise ValueError(f"--during {verb} {name} takes a finite number")
            flags[key] = int(number) if number == int(number) else number
        else:
            flags[key] = value
    if (
        verb in ("swipe", "tap")
        and len(pos) in (2, 4, 5)
        and all(re.fullmatch(r"-?[0-9]+(\.[0-9]+)?", str(p)) for p in pos)
    ):
        pos = [float(p) for p in pos]
    if step == "gesture-multitouch" and (pos or "plan-json" not in flags):
        raise ValueError(
            "--during gesture multitouch takes the plan inline, --plan-json JSON: a watch step reads no file"
        )
    return {"name": step, "args": {"pos": pos, "flags": flags}}


# what a script is written with
script_json = functools.partial(json.dumps, allow_nan=False)


def inline_plan(raw: str) -> dict[str, Any] | list[Any]:
    """a watch step's --plan-json: at most 32 KiB (gesture.MaxInline), shallow, and every number finite"""
    if len(raw.encode()) > 32 * 1024:
        raise ValueError("--plan-json is over 32 KiB: put a larger plan in a file")
    try:
        plan = json.loads(raw)
    except RecursionError as error:
        raise ValueError("--plan-json nests too deeply") from error
    if not isinstance(plan, (dict, list)):
        raise ValueError("--plan-json takes a JSON object or list")
    level: list[Any] = [plan]
    for _ in range(8):  # {"fingers": [[[t, x, y]]]} is 5 levels with its numbers
        numbers = [v for v in level if isinstance(v, (int, float))]
        if not all(abs(n) <= sys.float_info.max for n in numbers):
            raise ValueError("--plan-json takes finite numbers")
        nested = [v for v in level if isinstance(v, (dict, list))]
        level = [c for v in nested for c in (v.values() if isinstance(v, dict) else v)]
    if level:
        raise ValueError("--plan-json nests too deeply")
    return plan


def watch_action(step: dict[str, Any]) -> str:
    """Compile a CLI watch step to a typed call before sending the check."""
    name = step["name"]
    args = normalized(name, step.get("args", {}))
    pos, flags = args["pos"], args["flags"]
    if not isinstance(pos, list):
        raise ValueError("watch step arguments must name their target")
    fields: dict[str, Any] = {}
    expect = {}
    for key, value in flags.items():
        if key.startswith("expect-"):
            expect[key.removeprefix("expect-")] = value
        else:
            fields[key] = value
    if "timeout" in expect:
        expect["timeout"] = watch_duration(expect["timeout"], "s")
    if expect:
        fields["expect"] = expect
    fields.pop("no-settle", None)  # a script's calls answer once delivered already
    if name == "tap" and 1 <= len(pos) <= 2:
        if len(pos) == 2:
            target = {"x": pos[0], "y": pos[1]}
        else:
            from frostline_look import is_ref

            target = {"ref" if is_ref(pos[0]) else "label": pos[0]}
        return (
            "d.tap("
            + script_json(target)
            + ","
            + script_json(rename(fields, {"hold-ms": "holdMs"}))
            + ")"
        )
    if name == "wait" and flags.get("still") and not pos:
        still = {
            "still": True,
            **rename(
                {k: v for k, v in fields.items() if k != "still"},
                {"or-after": "orAfter"},
            ),
        }
        return "d.wait(" + script_json(still) + ")"
    if (
        name == "wait"
        and len(pos) == 1
        and not flags.get("still")
        and "for" not in flags
    ):
        return "d.wait(" + script_json(pos[0]) + "," + script_json(fields) + ")"
    if name == "type" and len(pos) == 1:
        return "d.type(" + script_json(pos[0]) + "," + script_json(fields) + ")"
    if name == "key" and len(pos) == 1:
        if "hold-ms" in fields:
            fields["holdMs"] = fields.pop("hold-ms")
        return "d.key(" + script_json(pos[0]) + "," + script_json(fields) + ")"
    if name == "swipe" and 4 <= len(pos) <= 5 and not fields:
        return "d.swipe(" + ", ".join(map(script_json, pos)) + ")"
    if name == "swipe" and 4 <= len(pos) <= 5 and set(fields) == {"fingers"}:
        points = dict(zip(("x1", "y1", "x2", "y2", "ms"), pos, strict=False))
        return "d.swipe(" + script_json(points | fields) + ")"
    if name.startswith("gesture-"):
        return "d.gesture(" + script_json(watch_gesture(name[8:], pos, fields)) + ")"
    raise ValueError("watch plans take tap, type, key, swipe, gesture and wait steps")


def watch_gesture(kind: str, pos: list[Any], fields: dict[str, Any]) -> dict[str, Any]:
    """one `gesture KIND ...` step's d.gesture options"""
    out: dict[str, Any] = {"kind": kind}
    if "expect" in fields:
        out["expect"] = fields.pop("expect")
    if kind == "multitouch":
        out["plan"] = inline_plan(fields.pop("plan-json"))
    else:
        count = {"pinch": 3, "drag": 4, "rotate": 3}[kind]
        if len(pos) != count:
            raise ValueError(f"--during gesture {kind} takes {count} numbers")
        values = [float(p) for p in pos]
        if not all(map(math.isfinite, values)):
            raise ValueError(f"--during gesture {kind} takes finite numbers")
        points = [{"x": values[i], "y": values[i + 1]} for i in (0, 2) if i + 1 < count]
        if kind == "drag":
            out["fromPoint"], out["to"] = points
        else:
            out["center"] = points[0]
            out["scale" if kind == "pinch" else "degrees"] = values[2]
        names = {"ms": "durationMs", "hold-ms": "holdMs", "distance": "distance"}
        for flag, name in names.items():
            if flag in fields:
                value = fields.pop(flag)
                out[name] = watch_duration(value, "ms") if flag == "ms" else value
        if "durationMs" in out:
            out["durationMs"] = int(out["durationMs"])
    if fields:
        raise ValueError(f"--during gesture {kind}: no option --{next(iter(fields))}")
    return out
