"""Read the code-mode route contract and translate typed options into bounded CLI calls."""

import functools
import json
import math
import os
import re
import stat
from collections.abc import Callable
from pathlib import Path
from typing import Any

import frostline_artifacts as artifacts
import frostline_serve_policy as auth

MANIFEST = Path(__file__).with_name("verbs.json")
MAX_TEXT = 4096
MAX_ITEMS = 96
RESULT_FIELDS = frozenset(
    """
ok error message cmd state session device profile devices owner app apps name version title bundle_id count
live running remaining_s ready_by app_alive supervisor_alive runtime_stopped cleanup_verified cleanup stopped
shutdown_resources generation relaunch_s boot phases ui format out files frames summary processes role threads
pid pids stats fps cpu memory rss elapsed_s wall_ms render_ms w h scale native orientation interface followed
appearance applied_scenes settled changed effect effect_observed steps results supported present_ns
labels labels_total rows rows_total nodes tree screen diff baseline verdict blank_pct dominant_colour
hits found matches label x y c confidence text language logs lines cursor source size bytes status
run runs disk reclaimable planned before after limits down detail checks next ports forwards address host port
url loopback registered build added removed targets report archive diagnostic pass failed tests passed skipped
available result docs verbs examples content plan warnings anomalies truncated image_attached image_reason image_bounds image_scale image_error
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
    return json.loads(MANIFEST.read_text(encoding="utf-8"))["code_mode"]["routes"]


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
    # Local output names remain usable as inputs to later script calls. The
    # installed client and HTTP file routes cannot fetch this private workspace.
    if path.parts[0] == "out":
        path = Path("out", artifacts.WORKSPACE, *path.parts[1:])
    dest = root / path
    if dest.resolve() != dest or not dest.is_relative_to(root):
        raise ValueError("artifact paths cannot use symlinks")
    return str(dest)


def value_for(kind: str, value: object, root: Path) -> str:
    if kind == "C" and type(value) in (int, float):
        return value_for("N", value, root)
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
        or len(value) > MAX_TEXT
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


def translate(
    name: str,
    args: dict[str, Any],
    root: Path,
    rec: dict[str, Any] | None,
    device: str | None,
) -> tuple[dict[str, Any], list[str]]:
    if not isinstance(name, str) or name not in routes():
        raise ValueError("unknown code-mode verb")
    route = routes()[name]
    if rec is not None and not auth.is_admin(rec):
        if auth.device_for(rec, device) != device:
            raise auth.Refused(
                403, "scope", "the token needs permission for the selected device"
            )
        scope = route["scope"]
        required = (scope,) if isinstance(scope, str) else scope
        if not auth.scopes_of(rec).intersection(required):
            raise auth.Refused(
                403,
                "scope",
                "{} requires {} permission".format(name, " or ".join(required)),
            )
    if not isinstance(args, dict) or args.keys() - {"pos", "flags", "image"}:
        raise ValueError("verb options contain pos, flags and image")
    pos, flags = args.get("pos", route.get("default_pos", [])), args.get("flags", {})
    if (
        not isinstance(pos, list)
        or not route.get("min_pos", 0) <= len(pos) <= len(route["pos"])
        or not isinstance(flags, dict)
    ):
        raise ValueError("arguments do not match the declared route")
    if "image" in args and (not route.get("screen") or type(args["image"]) is not bool):
        raise ValueError("image is a boolean on a screen route")
    fixed = route["cli"]
    kinds = list(route["pos"])
    if (
        pos
        and route.get("outputs_on")
        and isinstance(pos[0], str)
        and pos[0] in route["outputs_on"]
    ):
        index = route["outputs_on"][pos[0]]
        if len(pos) <= index:
            raise ValueError("output path is required")
        kinds[index] = "PO"
    parsed_pos = [
        value_for(kind, value, root) for kind, value in zip(kinds, pos, strict=False)
    ]
    for index, choices in enumerate(route.get("choices", [])):
        if len(parsed_pos) <= index or parsed_pos[index] not in choices:
            raise ValueError("positional argument must be one of the declared choices")
    opts = []
    tail = []
    for key, value in flags.items():
        flag = "--" + key
        kind = route["flags"].get(flag)
        if kind is None:
            kind = route.get("admin_flags", {}).get(flag)
            if kind is None:
                raise ValueError("option is not declared for this verb")
            if rec is not None and not auth.is_admin(rec):
                raise auth.Refused(
                    403,
                    "scope",
                    f"{name} needs admin permission for this option",
                )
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
            tail = [
                flag,
                value[0],
                *([value_for(extra, value[1], root)] if extra else []),
            ]
        elif kind.endswith("+"):
            if not isinstance(value, list) or len(value) > 32:
                raise ValueError("expected at most 32 option values")
            opts.extend(flag + "=" + value_for(kind[:-1], v, root) for v in value)
        else:
            opts.append(flag + "=" + value_for(kind, value, root))
    if any(flag[2:] not in flags for flag in route.get("required_flags", [])):
        raise ValueError("a required verb option is missing")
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


def project(result: dict[str, Any], *, viewer: bool = False) -> dict[str, Any]:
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
    if (
        viewer
        and isinstance(result.get("url"), str)
        and re.fullmatch(r"https?://[a-zA-Z0-9.\[\]:-]+/?", result["url"])
    ):
        projected["url"] = result["url"]
    if len(json.dumps(projected, ensure_ascii=False).encode()) > 64 * 1024:
        return {
            key: projected[key]
            for key in ("ok", "error", "message", "state", "count")
            if key in projected
        } | {"truncated": True}
    assert isinstance(projected, dict)
    return projected


def artifact_root(rec: dict[str, Any] | None, state: Path) -> Path:
    if rec is None or "name" not in rec:
        return (state / "code-mode-files").resolve()
    from frostline_serve import area

    return area(rec).resolve()


def viewer_url() -> dict[str, Any]:
    import frostline_config as config
    import frostline_users as users

    state = config.resolve(export=False).state
    account = users.caller()
    directory = state / "view"
    if account is not None and users.multi_user():
        directory = directory / "users" / account
    try:
        path = directory / "status.json"
        if path.is_symlink() or path.stat().st_size > 8192:
            raise OSError("invalid status")
        status = json.loads(path.read_text())
        pid = status.get("pid")
        if type(pid) is not int or pid <= 1:
            raise ValueError("invalid viewer process")
        os.kill(pid, 0)
        return {
            "ok": True,
            "url": status.get("url"),
            "loopback": status.get("loopback"),
        }
    except (OSError, ValueError, AttributeError):
        return {
            "ok": False,
            "error": "not-running",
            "message": "the account viewer is not running",
        }


def compare_screen(
    result: dict[str, Any],
    png: bytes,
    flags: dict[str, Any],
    root: Path,
    previous: dict[str, Any] | None,
) -> dict[str, Any] | None:
    from frostline_lookdiff import _read, _write, compare, parse_masks

    if not png:
        return previous
    current = {
        "png": png,
        "labels": result.get("labels", [])[:MAX_ITEMS],
        "meta": {key: result.get(key) for key in ("w", "h", "scale")},
    }
    if flags.get("diff") or flags.get("compare"):
        reference = flags.get("compare") or flags.get("diff")
        if reference in (None, "last"):
            before = previous
            label = "last"
        else:
            path = Path(artifact_path(root, reference))
            png_path, metadata = baseline_files(root, path)
            before = _read(png_path, metadata)
            label = path.name
        masks = parse_masks(flags.get("mask"))
        result["diff"] = compare(current, before, label, masks)
    if flags.get("save-baseline"):
        path = Path(artifact_path(root, flags["save-baseline"], output=True))
        path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        png_path, metadata = baseline_files(root, path, output=True)
        _write(png_path, metadata, png, current["labels"], current["meta"])
        result["baseline"] = {
            "name": path.relative_to(root).as_posix(),
            "labels": len(current["labels"]),
        }
    return current


def baseline_files(
    root: Path, path: Path, *, output: bool = False
) -> tuple[Path, Path]:
    rel = path.relative_to(root)
    if rel.parts[:2] == ("out", artifacts.WORKSPACE):
        rel = Path("out", *rel.parts[2:])
    png, metadata = (
        Path(artifact_path(root, rel.with_suffix(ext).as_posix(), output=output))
        for ext in (".png", ".json")
    )
    return png, metadata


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


def checked_viewer_url(
    device: str | None,
    session: dict[str, Any] | None,
    run_owner_refusal: Callable[..., Any],
    require_read: Callable[..., Any],
    fail: Callable[..., Exception],
) -> dict[str, Any]:
    if refused := run_owner_refusal(device, "status"):
        raise fail("permission", refused[0])
    require_read(session, device)
    return viewer_url()
