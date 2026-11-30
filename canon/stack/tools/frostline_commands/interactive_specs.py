"""Command declarations for observation and tap."""

from dataclasses import dataclass

from .defaults import DEFAULT_LABEL_LIMIT
from .host import Host
from .schema import (
    CodeMode,
    Command,
    Converter,
    LazyHandler,
    Result,
    Route,
    Visibility,
    flag,
)

# look and screenshot's `errors` table: the classes of theirs that need saying, each with what to run
RELAUNCH_ABANDONED = (
    "exit 3: a relaunch ended without finishing and nothing will finish it. "
    "Run `frostline relaunch` (or `frostline down`)."
)


@dataclass(frozen=True, slots=True)
class ScreenshotArgs:
    path: str | None = flag(None, "path", nargs="?")
    native: bool = flag(
        False,
        "--native",
        action="store_true",
        help="render the screen at the scale the app sees (3x: 1206x2622, Apple's @3x screenshot size) instead of the presented 402x874 frame; ~0.1-0.5 s",
    )
    alpha: bool = flag(
        False,
        "--alpha",
        action="store_true",
        help="keep the captured alpha channel in the PNG",
    )
    scale: int | None = flag(
        None,
        "--scale",
        choices=(1, 2, 3),
        help="with --native: render at this scale",
        convert=int,
    )


SCREENSHOT = Command[ScreenshotArgs, Host, Result | None](
    name="screenshot",
    args_type=ScreenshotArgs,
    handler=LazyHandler("observation", "core_only"),
    routes=frozenset((Route.LOCAL, Route.MEMBER, Route.REMOTE, Route.CODE_MODE)),
    examples=(
        "frostline screenshot",
        "frostline screenshot /var/lib/frostline/shots/home.png",
        "frostline screenshot - > s.png   (PNG on stdout)",
    ),
    code_mode=CodeMode(
        ((("path", "string"), ("native?", "boolean"), ("scale?", "1 | 2 | 3")),),
        "FrostlineResult & { artifact: FrostlineArtifact }",
        doc="Save a PNG to out/ in the caller artifact area for sharing or comparison.",
    ),
    manifest_routes={
        "screenshot": {
            "cli": ["screenshot"],
            "scope": "drive",
            "pos": ["PO"],
            "min_pos": 1,
            "flags": {"--native": "F", "--scale": "W"},
            "writes": True,
        }
    },
    manifest_verbs={
        "screenshot": {
            "parser": "frostline.parser",
            "json": "global",
            "human": "frostline_human.RENDER.screenshot.r_screenshot",
            "mcp": {},
            "guard": {
                "device_gate": "owner",
                "screen": True,
                "shared_box": "member",
                "stdin": False,
                "default_deadline_s": 60,
                "serve_scope": ["drive"],
            },
            "errors": {
                "relaunch-abandoned": RELAUNCH_ABANDONED,
            },
            "kit": [
                "frostline.py",
                "frostline_commands/host.py",
                "frostline_commands/observation.py",
                "frostline_commands/schema.py",
                "frostline_core.py",
                "frostline_guard.py",
                "frostline_human.py",
                "frostline_parser.py",
            ],
            "policy": ["screenshot", "free"],
            "skill": True,
            "cli_only": "Use code mode for typed device operations.",
        }
    },
)


@dataclass(frozen=True, slots=True)
class LookArgs:
    image: bool = flag(
        False,
        "--image",
        action="store_true",
        help="include the presented 1x image inline in JSON",
    )
    zoom: str | None = flag(
        None,
        "--zoom",
        metavar="LABEL|ID|x,y,w,h",
        help="include one small native 3x crop inline in JSON",
    )
    labels: int = flag(
        DEFAULT_LABEL_LIMIT,
        "--labels",
        metavar="N",
        help="label limit (default %(default)s, prioritizes controls; 0 skips the tree read)",
        convert=int,
    )
    all_labels: bool = flag(
        False,
        "--all-labels",
        action="store_true",
        help="lift the limit of 50 labels: list every label the default look keeps (covered views, keyboard keys, identifier-only text and repeats stay left out and are named in labels_note; add --raw to list those too)",
    )
    raw: bool = flag(
        False,
        "--raw",
        action="store_true",
        help="turn the filter off: list every named node as the tree has it, with no note. By default a look lists what a person sees once: it leaves out views covered by a sheet or another view (text drawn outside its parent's edges reads covered too: --raw shows it), keyboard keys, text that is only an identifier, and repeats of a text already listed (nodes_hidden counts each; labels_note says what was left out). The limit of 50 labels still applies: add --all-labels to lift it",
    )
    only: str | None = flag(
        None,
        "--only",
        choices=("buttons", "fields", "text", "all"),
        help='short rows instead of labels: generation-pinned ref (@e1~s1), label, role and tap centre of the buttons, fields or text on the screen; an unlabeled control gets a ref and a description. Then `tap @e2~s1`, `type @e3~s1 "text"` (an old ref fails closed with the current rows)',
    )
    broker_frame: bool = flag(
        False, "--broker-frame", action="store_true", visibility=Visibility.HIDDEN
    )
    perception_wire: bool = flag(
        False, "--perception-wire", action="store_true", visibility=Visibility.HIDDEN
    )
    remember_frame: bool = flag(
        False, "--remember-frame", action="store_true", visibility=Visibility.HIDDEN
    )
    inline_png: bool = flag(
        False, "--inline-png", action="store_true", visibility=Visibility.HIDDEN
    )


LOOK = Command[LookArgs, Host, Result](
    name="look",
    args_type=LookArgs,
    handler=LazyHandler("observation", "core_only"),
    routes=frozenset((Route.LOCAL, Route.MEMBER, Route.REMOTE, Route.CODE_MODE)),
    summary="read labels, roles, frames and the screen verdict. Request an image or detail crop",
    examples=(
        "frostline look --json",
        "frostline look --image --json",
        'frostline look --zoom "Continue" --json',
        "frostline screenshot evidence.png --native",
    ),
    code_mode=CodeMode(
        (
            (
                ("image?", "boolean"),
                ("labels?", "number"),
                ("only?", '"buttons" | "fields" | "text" | "all"'),
                ("zoom?", "string | FrostlineRect"),
                ("diff?", "boolean"),
            ),
        ),
        "FrostlineLook",
        doc="Perceive the screen. Zoom takes an exact label, accessibility id or region in points. Choose one image, zoom or diff mode.",
    ),
    manifest_routes={
        "look": {
            "cli": ["look"],
            "scope": "drive",
            "pos": [],
            "flags": {
                "--zoom": "T",
                "--labels": "N:200",
                "--all-labels": "F",
                "--only": "W",
            },
            "screen": True,
        }
    },
    manifest_verbs={
        "look": {
            "parser": "frostline.parser",
            "json": "global",
            "human": "frostline_human.RENDER.look.r_look",
            "mcp": {},
            "guard": {
                "device_gate": "owner",
                "screen": True,
                "shared_box": "member",
                "stdin": False,
                "default_deadline_s": 300,
                "serve_scope": ["drive"],
            },
            "errors": {
                "relaunch-abandoned": RELAUNCH_ABANDONED,
            },
            "kit": [
                "frostline.py",
                "frostline_commands/host.py",
                "frostline_commands/observation.py",
                "frostline_commands/schema.py",
                "frostline_core.py",
                "frostline_guard.py",
                "frostline_human.py",
                "frostline_parser.py",
            ],
            "policy": ["look", "free"],
            "skill": True,
            "cli_only": "Use code mode for typed device operations.",
        }
    },
)


@dataclass(frozen=True, slots=True)
class TapArgs:
    x: float | str | None = flag(None, "x", nargs="?", convert=Converter.COORD_OR_REF)
    y: float | None = flag(None, "y", nargs="?", convert=float)
    hold: int | None = flag(
        None,
        "--hold",
        help="press length in ms of app time (default 80; 40 with --count 2)",
        convert=int,
    )
    count: int = flag(
        1,
        "--count",
        help="2: a double tap, both taps in one gesture so UIKit sees them as one",
        choices=(1, 2),
        convert=int,
    )
    gap: int | None = flag(
        None,
        "--gap",
        help="with --count 2: ms of app time between the taps (default 90)",
        convert=int,
    )
    text: str | None = flag(
        None,
        "--text",
        help="tap this visible text: a ui-tree label first, else OCR of the current frame (lab 4 L4-0109)",
    )
    contains: bool = flag(
        False,
        "--contains",
        action="store_true",
        help="with --text: the text may be part of a longer label or line",
    )
    nth: int | None = flag(
        None,
        "--nth",
        help="with --text: which match when several places show it (0 = top-left first)",
        convert=int,
    )
    wait: float | str = flag(
        0,
        "--wait",
        help="with --text: keep looking up to S app seconds (wall:S = host seconds)",
        convert=Converter.DURATION,
    )
    ocr_only: bool = flag(
        False,
        "--ocr-only",
        action="store_true",
        help="with --text: skip the ui-tree, read the frame only",
    )


TAP = Command[TapArgs, Host, Result](
    name="tap",
    args_type=TapArgs,
    handler=LazyHandler("tap", "run"),
    routes=frozenset((Route.LOCAL, Route.MEMBER, Route.REMOTE, Route.CODE_MODE)),
    examples=(
        "frostline tap 200 400",
        "frostline tap 200 400 --hold 600   (long press)",
        'frostline tap --text "Continue"   (a ui-tree label, else OCR of the frame; L4-0109)',
        "frostline tap @e2~s1   (a ref from look --only or the last action; fails closed when stale)",
    ),
    code_mode=CodeMode(
        args=(
            (("x", "number"), ("y", "number"), ("hold_ms?", "number")),
            (("ref", "string"), ("hold_ms?", "number")),
            (
                ("label", "string"),
                ("contains?", "boolean"),
                ("index?", "number"),
                ("wait?", "number"),
                ("hold_ms?", "number"),
            ),
        ),
        reply="FrostlineResult",
        doc='Tap an element by its exact accessibility label (contains: true matches a substring, index picks the Nth match, wait is seconds to wait for it to appear), by ref from d.look({only: "all"}), or at x, y in points. hold_ms makes a long press. Short forms: d.tap("Save"), d.tap(120, 300).',
    ),
    manifest_routes={
        "tap": {
            "cli": ["tap"],
            "scope": "drive",
            "pos": ["C", "N"],
            "flags": {
                "--hold": "N",
                "--count": "N",
                "--gap": "N",
                "--text": "T",
                "--contains": "F",
                "--nth": "N",
                "--wait": "N",
                "--ocr-only": "F",
                "--expect-visible": "T+",
                "--expect-gone": "T+",
                "--expect-change": "F",
                "--expect-navigated": "F",
                "--expect-contains": "F",
                "--expect-timeout": "W",
                "--step": "W",
                "--no-wait": "F",
                "--settle-timeout": "W",
                "--strict": "F",
            },
        },
        "tap-text": {
            "cli": ["tap", "--ocr-only"],
            "scope": "drive",
            "pos": [],
            "flags": {
                "--hold": "N",
                "--text": "T",
                "--contains": "F",
                "--nth": "N",
                "--wait": "N",
                "--ocr-only": "F",
                "--expect-visible": "T+",
                "--expect-gone": "T+",
                "--expect-change": "F",
                "--expect-navigated": "F",
                "--expect-contains": "F",
                "--expect-timeout": "W",
                "--step": "W",
                "--no-wait": "F",
                "--settle-timeout": "W",
                "--strict": "F",
            },
            "required_flags": ["--text"],
        },
    },
    manifest_verbs={
        "tap": {
            "parser": "frostline.parser",
            "json": "global",
            "human": "frostline_human.RENDER.tap.r_point",
            "mcp": {},
            "guard": {
                "device_gate": "owner",
                "screen": True,
                "shared_box": "member",
                "stdin": False,
                "default_deadline_s": 60,
                "serve_scope": ["drive"],
            },
            "kit": [
                "frostline.py",
                "frostline_commands/host.py",
                "frostline_commands/schema.py",
                "frostline_commands/tap.py",
                "frostline_core.py",
                "frostline_domain/__init__.py",
                "frostline_domain/budget.py",
                "frostline_domain/lifecycle.py",
                "frostline_domain/machine.py",
                "frostline_domain/model.py",
                "frostline_domain/settle.py",
                "frostline_domain/tap.py",
                "frostline_guard.py",
                "frostline_human.py",
                "frostline_parser.py",
                "frostline_tapjudge.py",
            ],
            "policy": ["tap", "free"],
            "skill": True,
            "cli_only": "Use code mode for typed device operations.",
        }
    },
)


@dataclass(frozen=True, slots=True)
class StatsArgs:
    seconds: float = flag(
        5.0,
        "--seconds",
        metavar="N",
        help="the window, in wall seconds (default 5; 0.2 to 600)",
        convert=float,
    )


STATS = Command[StatsArgs, Host, Result](
    name="stats",
    args_type=StatsArgs,
    handler=LazyHandler("observation", "stats"),
    routes=frozenset((Route.LOCAL, Route.MEMBER, Route.REMOTE)),
    summary="is it smooth, is it leaking: one measured window with the app's frame rate (apps that draw with Metal), what the screen showed (labelled: not the app's rate), and memory and CPU of every process of the device",
    examples=(
        "frostline stats --seconds 5 --json",
        "frostline up Game; frostline stats --seconds 10   (the app's own frame rate, for an app that draws with Metal)",
    ),
    manifest_routes={
        "stats": {
            "cli": ["stats"],
            "scope": "drive",
            "pos": [],
            "flags": {"--seconds": "N:600"},
        }
    },
    manifest_verbs={
        "stats": {
            "parser": "frostline.parser",
            "json": "global",
            "human": "frostline_human.render:fallback",
            "mcp": {},
            "guard": {
                "device_gate": "owner",
                "screen": True,
                "shared_box": "member",
                "stdin": False,
                "default_deadline_s": 300,
                "serve_scope": ["drive"],
            },
            "kit": [
                "frostline.py",
                "frostline_commands/host.py",
                "frostline_commands/observation.py",
                "frostline_commands/schema.py",
                "frostline_core.py",
                "frostline_guard.py",
                "frostline_human.py",
                "frostline_parser.py",
                "frostline_sessions.py",
                "frostline_stats.py",
            ],
            "policy": ["stats", "free"],
            "skill": False,
            "not_in_skill": "See the CLI help for this command.",
            "cli_only": "Use code mode for typed device operations.",
        }
    },
)


@dataclass(frozen=True, slots=True)
class UiTreeArgs:
    all: bool = flag(
        False,
        "--all",
        action="store_true",
        help="every view, not only labelled ones, and every element of a long list or table, unbanded (the default reads only the visible rows of a long table). Still bounded: lists over 4000 elements are not read, a slow container is cut, and one read stops after 1.5 s. Slow on a long list (a 3000-row table: about 1 s of the app's main thread)",
    )
    compact: bool = flag(
        False,
        "--compact",
        action="store_true",
        help="JSON: short rows in screen order (label, centre, frame, button)",
    )
    text: bool = flag(
        False,
        "--text",
        action="store_true",
        help="readable rows (label, button, tap centre) even when stdout is not a terminal",
    )
    hit: bool = flag(
        False,
        "--hit",
        action="store_true",
        help="lab 2 t115: every visible node also gets hit (XCUITest isHittable) and hit_by / hit_by_cls (what receives a touch at its centre); costs a hit test per node",
    )
    diff: bool = flag(
        False,
        "--diff",
        action="store_true",
        help="only what changed since the previous ui-tree read: added, removed, moved",
    )


UI_TREE = Command[UiTreeArgs, Host, Result](
    name="ui-tree",
    args_type=UiTreeArgs,
    handler=LazyHandler("observation", "core_only"),
    routes=frozenset((Route.LOCAL, Route.MEMBER, Route.REMOTE)),
    summary="what is on screen: labelled elements with their tap centres (readable rows in a terminal or with --text; JSON in a pipe or with --json)",
    examples=(
        "frostline ui-tree",
        "frostline ui-tree --text   (readable rows also in a pipe: an agent's shell)",
        "frostline ui-tree --json | jq '.nodes[] | .label'",
    ),
    manifest_routes={
        "ui-tree": {
            "cli": ["ui-tree"],
            "scope": "drive",
            "pos": [],
            "flags": {"--all": "F", "--compact": "F", "--diff": "F"},
        }
    },
    manifest_verbs={
        "ui-tree": {
            "parser": "frostline.parser",
            "json": "global",
            "human": "frostline_human.render:fallback",
            "mcp": {},
            "guard": {
                "device_gate": "owner",
                "screen": True,
                "shared_box": "member",
                "stdin": False,
                "default_deadline_s": 60,
                "serve_scope": ["drive"],
            },
            "kit": [
                "frostline.py",
                "frostline_commands/host.py",
                "frostline_commands/observation.py",
                "frostline_commands/schema.py",
                "frostline_core.py",
                "frostline_guard.py",
                "frostline_human.py",
                "frostline_parser.py",
            ],
            "policy": ["ui-tree", "free"],
            "skill": True,
            "cli_only": "Use code mode for typed device operations.",
        }
    },
)


@dataclass(frozen=True, slots=True)
class ShotArgs:
    name: str | None = flag(None, "name")


SHOT = Command[ShotArgs, Host, Result | None](
    name="_shot",
    args_type=ShotArgs,
    handler=LazyHandler("observation", "shot"),
    routes=frozenset((Route.LOCAL, Route.MEMBER, Route.REMOTE)),
    manifest_verbs={
        "_shot": {
            "parser": "frostline.parser",
            "json": "global",
            "human": "frostline_human.render:fallback",
            "mcp": {},
            "guard": {
                "device_gate": "exempt",
                "screen": True,
                "shared_box": "member",
                "stdin": False,
                "default_deadline_s": 300,
                "serve_scope": [],
            },
            "kit": [
                "frostline.py",
                "frostline_commands/host.py",
                "frostline_commands/observation.py",
                "frostline_commands/schema.py",
                "frostline_core.py",
                "frostline_guard.py",
                "frostline_human.py",
                "frostline_parser.py",
                "frostline_users.py",
            ],
            "policy": None,
            "skill": False,
            "cli_only": "This route has no dedicated tool in the current MCP surface.",
            "not_in_skill": "Internal entry point.",
        }
    },
)


@dataclass(frozen=True, slots=True)
class BlobArgs:
    action: str | None = flag(
        None, "action"
    )  # stat | put | get | need | assemble; frostline-core's handler checks it
    sha: str | None = flag(None, "sha")
    size: int | None = flag(None, "--size", convert=int)
    offset: int | None = flag(None, "--offset", convert=int)


# The member blob store (design W2-serve §2): served natively by frostline-core (impl go, cmd/frostline-core
# blob_handler.go). serve runs it as the member for remote uploads; the Python CLI never executes it.
BLOB = Command[BlobArgs, Host, Result | None](
    name="_blob",
    args_type=BlobArgs,
    handler=LazyHandler("observation", "blob"),
    routes=frozenset((Route.LOCAL, Route.MEMBER, Route.REMOTE)),
    manifest_verbs={
        "_blob": {
            "parser": "frostline.parser",
            "json": "global",
            "human": "frostline_human.render:fallback",
            "mcp": {},
            "guard": {
                "device_gate": "exempt",
                "screen": False,
                "shared_box": "member",
                "stdin": True,
                "default_deadline_s": 300,
                "serve_scope": [],
            },
            "kit": [
                "frostline.py",
                "frostline_commands/host.py",
                "frostline_commands/observation.py",
                "frostline_commands/schema.py",
                "frostline_core.py",
                "frostline_guard.py",
                "frostline_human.py",
                "frostline_parser.py",
            ],
            "policy": None,
            "skill": False,
            "cli_only": "This route has no dedicated tool in the current MCP surface.",
            "not_in_skill": "Internal entry point.",
        }
    },
)


@dataclass(frozen=True, slots=True)
class OwnerArgs:
    action: str | None = flag(
        None, "action"
    )  # get | set | clear | list; frostline-core's handler checks it
    kind: str | None = flag(None, "kind")  # device | run
    name: str | None = flag(None, "name", nargs="?")
    owner: str | None = flag(None, "owner", nargs="?")


# The ownership authority (REVIEW-1660 finding 4, root ruling 11-26 "one state store"): served natively by frostline-core
# from its service-only SQLite store (cmd/frostline-core owner_store.go). The service account and root may call it; a
# frostline-admin running a CLI tree directly may get, list, and set only a run, with their own account, that is unowned
# or already theirs. The Python CLI reaches it through frostline_users.read_owner/claim and never executes it.
OWNER = Command[OwnerArgs, Host, Result | None](
    name="_owner",
    args_type=OwnerArgs,
    handler=LazyHandler("observation", "owner"),
    routes=frozenset((Route.LOCAL,)),
    manifest_verbs={
        "_owner": {
            "parser": "frostline.parser",
            "json": "global",
            "human": "frostline_human.render:fallback",
            "mcp": {},
            "guard": {
                "device_gate": "exempt",
                "screen": False,
                "shared_box": "runtime/admin",
                "stdin": False,
                "default_deadline_s": 300,
                "serve_scope": [],
            },
            "kit": [
                "frostline.py",
                "frostline_commands/host.py",
                "frostline_commands/observation.py",
                "frostline_commands/schema.py",
                "frostline_core.py",
                "frostline_guard.py",
                "frostline_human.py",
                "frostline_parser.py",
            ],
            "policy": None,
            "skill": False,
            "cli_only": "This route has no dedicated tool in the current MCP surface.",
            "not_in_skill": "Internal entry point.",
        }
    },
)


@dataclass(frozen=True, slots=True)
class SessionArgs:
    action: str | None = flag(
        None, "action"
    )  # get | put | merge | list | boot-put | boot-get; frostline-core's handler checks it
    device: str | None = flag(
        None, "device", nargs="?"
    )  # a device name, @solo, or (boot-*) a run id
    doc: str | None = flag(None, "--doc")  # JSON text
    fields: str | None = flag(None, "--fields")  # JSON list (merge)
    expect: str | None = flag(None, "--expect")  # JSON object (merge)


# The session authority (W2-lifecycle design 2.1): the device session record and the run's boot record live in the core's
# SQLite store, served natively by frostline-core (cmd/frostline-core session_store.go). The service account and root (and a
# frostline-admin running a CLI tree directly) may call it; the Python CLI reaches it through frostline_sessions and never
# executes it.
SESSION = Command[SessionArgs, Host, Result | None](
    name="_session",
    args_type=SessionArgs,
    handler=LazyHandler("observation", "session"),
    routes=frozenset((Route.LOCAL,)),
    manifest_verbs={
        "_session": {
            "parser": "frostline.parser",
            "json": "global",
            "human": "frostline_human.render:fallback",
            "mcp": {},
            "guard": {
                "device_gate": "exempt",
                "screen": False,
                "shared_box": "runtime/admin",
                "stdin": False,
                "default_deadline_s": 300,
                "serve_scope": [],
            },
            "kit": [
                "frostline.py",
                "frostline_commands/host.py",
                "frostline_commands/observation.py",
                "frostline_commands/schema.py",
                "frostline_core.py",
                "frostline_guard.py",
                "frostline_human.py",
                "frostline_parser.py",
            ],
            "policy": None,
            "skill": False,
            "cli_only": "This route has no dedicated tool in the current MCP surface.",
            "not_in_skill": "Internal entry point.",
        }
    },
)


@dataclass(frozen=True, slots=True)
class EnrollArgs:
    action: str | None = flag(
        None, "action"
    )  # mint | check | redeem | revoke | manifest; frostline-core's handler checks it
    value: str | None = flag(
        None, "value"
    )  # mint: the member's account name; check, redeem: the invite code


# One-time invites for a member's own serve (design W2-serve §4): served natively by frostline-core (cmd/frostline-core
# enroll_handler.go). An admin mints a code for a member; the member's serve redeems it as that member. The Python CLI never
# executes it.
ENROLL = Command[EnrollArgs, Host, Result | None](
    name="_enroll",
    args_type=EnrollArgs,
    handler=LazyHandler("observation", "enroll"),
    routes=frozenset((Route.LOCAL, Route.MEMBER)),
    manifest_verbs={
        "_enroll": {
            "parser": "frostline.parser",
            "json": "global",
            "human": "frostline_human.render:fallback",
            "mcp": {},
            "guard": {
                "device_gate": "exempt",
                "screen": False,
                "shared_box": "member",
                "stdin": False,
                "default_deadline_s": 300,
                "serve_scope": [],
            },
            "kit": [
                "frostline.py",
                "frostline_commands/host.py",
                "frostline_commands/observation.py",
                "frostline_commands/schema.py",
                "frostline_core.py",
                "frostline_guard.py",
                "frostline_human.py",
                "frostline_parser.py",
            ],
            "policy": None,
            "skill": False,
            "cli_only": "This route has no dedicated tool in the current MCP surface.",
            "not_in_skill": "Internal entry point.",
        }
    },
)


@dataclass(frozen=True, slots=True)
class EvidenceArgs:
    name: str | None = flag(None, "name")


EVIDENCE = Command[EvidenceArgs, Host, Result | None](
    name="_evidence",
    args_type=EvidenceArgs,
    handler=LazyHandler("observation", "evidence"),
    routes=frozenset((Route.LOCAL, Route.MEMBER, Route.REMOTE)),
    manifest_verbs={
        "_evidence": {
            "parser": "frostline.parser",
            "json": "global",
            "human": "frostline_human.render:fallback",
            "mcp": {},
            "guard": {
                "device_gate": "owner",
                "screen": False,
                "shared_box": "member",
                "stdin": False,
                "default_deadline_s": 300,
                "serve_scope": [],
            },
            "kit": [
                "frostline.py",
                "frostline_commands/host.py",
                "frostline_commands/observation.py",
                "frostline_commands/schema.py",
                "frostline_core.py",
                "frostline_guard.py",
                "frostline_human.py",
                "frostline_parser.py",
            ],
            "policy": None,
            "skill": False,
            "cli_only": "This route has no dedicated tool in the current MCP surface.",
            "not_in_skill": "Internal entry point.",
        }
    },
)


COMMANDS = {
    command.name: command
    for command in (
        SCREENSHOT,
        LOOK,
        TAP,
        STATS,
        UI_TREE,
        SHOT,
        BLOB,
        OWNER,
        SESSION,
        EVIDENCE,
    )
}
