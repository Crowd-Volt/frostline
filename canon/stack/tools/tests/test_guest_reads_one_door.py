"""Host code opens a path below a guest write root only through a guest-file door.

Below its write roots the guest can put a symbolic link, a FIFO or a sparse file at any name, or swap a folder, so a plain
open, read, copy, map, lock or listing of such a path can bring a host file's bytes into the run, wait forever or fill
memory. guest_policy.WRITE_ROOTS is the one table of those roots: run.py's --allow-output grants must be exactly its rows,
and the names it lists are how host code reaches a path below one. Every file call whose path is built from one of those
names (directly, through a local variable, or through a product function that opens its argument or returns such a path)
is in a door, in a reviewed opener (OPENERS), in ALLOWED with why it is safe, or in OPEN_UNTIL_FIXED until its fix lands.

Not covered: a stat (it moves no bytes and cannot wait; the read after it is what is caught), a read of a descriptor that
is already open (a follow loop), and a path that comes from a record field under another name."""

import ast
import functools
import importlib.util
import re
import unittest
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from functools import cache, cached_property
from pathlib import Path
from types import ModuleType

REPO = Path(__file__).resolve().parents[4]
POLICY = REPO / "runtime/arm-cpu-query/guest_policy.py"
RUNNER = "runtime/app-runner/run.py"
SCANNED = (
    "canon/stack/tools/*.py",
    "canon/stack/tools/frostline_commands/*.py",
    "canon/stack/runner/*.py",
    "runtime/app-runner/*.py",
    "runtime/arm-cpu-query/*.py",
    "runtime/arm-hello/hello.py",
)

# Modules whose `prefix` is an install or build prefix, never a device's: there the name says nothing.
INSTALL_PREFIX = {
    "tools/dnssd_reuse.py": "the DNS-SD build's install prefix",
    "tools/kit_native_prebuilt.py": "a native prebuilt's build prefix",
    "tools/kit_verify.py": "the kit's own folders",
    "tools/frostline_ext.py": "the kit's extension folders",
    "tools/frostline_store.py": "the kit store's folders",
    "tools/frostline_update.py": "the kit store's folders",
    "runner/launch.py": "launch_prefix, a unit name's prefix",
}
# Modules of which only some functions are product code: run.py loads hello.py for these (h.Server, h.make_prefix,
# h.snapshot_tasks); the rest of it is the arm-hello probe's own command line, run on a prefix of its own.
ONLY = {"runtime/arm-hello/hello.py": {"Server", "make_prefix", "snapshot_tasks"}}

# The doors: the functions that open a guest path by the guest-file rules (beneath a host-owned anchor, no link in any
# component, without waiting, then fstat: a regular file of one link and the expected owner, read to a cap). "*" is a
# whole module of them. A call to one of these is never a file call, and what it returns is not a guest path.
DOORS: dict[str, set[str] | str] = {
    "tools/frostline_runs.py": {
        "_guest_anchor",
        "_anchor_of",
        "_why_fd",
        "_open_guest",
        "open_guest_dir",
        "open_guest_at",
        "open_guest_file",
        "guest_file_refusal",
        "read_guest_json",
        "read_guest_file",
    },
    "tools/frostline_openat.py": "*",
    RUNNER: {
        "guest_root",
        "guest_dir",
        "guest_parent",
        "_guest_temp",
        "guest_write",
        "guest_read",
        "guest_log",
        "guest_unlink",
        "guest_rmtree",
        "guest_rename",
        "guest_mkdir",
        "guest_symlink",
        "_guest_copy_meta",
        "guest_copytree",
        "guest_lstat",
    },
}
DOOR_CALLS = {
    "open_guest_dir",
    "open_guest_at",
    "open_guest_file",
    "guest_file_refusal",
    "read_guest_json",
    "read_guest_file",
    "openat2",
    "open_beneath",
    "dir_beneath",
    "write_beneath",
    "unlink_beneath",
    "read_beneath",
    "guest_root",
    "guest_dir",
    "guest_parent",
    "guest_write",
    "guest_read",
    "guest_log",
    "guest_unlink",
    "guest_rmtree",
    "guest_rename",
    "guest_mkdir",
    "guest_symlink",
    "guest_copytree",
    "guest_lstat",
}

# file:function -> (its number of such calls, why they are safe): "host: " a host-owned file reached through a guest-named
# variable, "checked: " a call that cannot follow a link at the name, wait on a FIFO or read past a bound, "before: " a
# call made before any guest has run in a fresh run folder. A function listed here that opens its parameter is a reviewed
# opener: a call into it is no finding. The count is pinned, so a new call in a listed function is reviewed too.
# Reviewed openers: a guest path handed to one is opened by the guest-file rules, so its callers need no entry. Each
# shows up once, as "opens its parameter", so a renamed or deleted one is noticed.
OPENERS: dict[str, str] = {
    "tools/frostline_core.py:control_dir": "host: R/control/<run name>, O_NOFOLLOW, this user's 0700 folder",
    "tools/frostline_core.py:_marker": "checked: O_NOFOLLOW|O_NONBLOCK, fstat'd regular, a bounded read",
    "tools/frostline_fwdnames.py:open_run_dir": "checked: the prefix O_NOFOLLOW, then one component at a time without links, owner and device checked",
    "tools/frostline_tree.py:directory_fd": "checked: from / one component at a time, O_PATH|O_NOFOLLOW",
    "tools/frostline_mount.py:open_walk": "checked: from the state root one component at a time, O_NOFOLLOW, owner checked",
    "tools/frostline_gc.py:_trim_one": "checked: O_NOFOLLOW|O_NONBLOCK, fstat'd before it is trimmed",
    "tools/frostline_shutdown.py:read_bounded": "checked: O_NOFOLLOW|O_NONBLOCK, regular with one link, at most LIMIT bytes",
    "tools/frostline_demand.py:_open_regular": "checked: O_NOFOLLOW|O_NONBLOCK, fstat'd regular",
    "tools/frostline_runs.py:helper_logs": "checked: lists the app run itself (a write root, never replaced), names only",
    "tools/frostline_errors.py:helper_stderr_line": "checked: lists the app run itself; each log read through read_guest_file",
    "tools/monitor.py:_open_guest_stderr": "checked: O_NOFOLLOW|O_NONBLOCK, a regular file only (the monitor keeps its own copy of the door)",
}

# file:function -> (count, why) for guest-named file calls that are safe: "host:" the path is host-owned after all,
# "checked:" the call itself keeps the guest rules (O_EXCL, O_NOFOLLOW beneath a pinned folder, names only), "before:"
# it runs before the app's code has run in a fresh prefix.
ALLOWED: dict[str, tuple[int, str]] = {
    # run.py's setup: the prefix is made fresh and empty (asserted) and filled before the app's first generation starts
    "runtime/app-runner/run.py:main": (
        59,  # -1: the app store's shas moved to lsd_store_whole (the account's own folder); -1: the frameworks' shas moved to checked_file; -3: the name service, its two logs and the reads of its folder R/arm-dnssd/runs moved to dns_sd_start and dns_sd_ready; -2: no second copy of DisplayHost in the device's bin; +1 icons_start: the runtime's drawn icons, written through guest_write into the home; +1 questions_start: the icons of the system's questions, the same way; +1 #2881: end_on_term(control), R/control/<run name> (host-owned, made by control_dir), in setup; -4: the provider shas moved to main.provider_dylib; +1 steal-shims: chmod 0755 of /bin/FrostlineBluetooth in the fresh prefix, as for /bin/FrostlineLocation
        "before: main's setup, every call above the _generations() hand-off",
    ),
    "runtime/app-runner/run.py:dns_sd_start": (
        2,
        "before: main's setup calls it once, before a program of the device runs; both logs are made with O_EXCL",
    ),
    "runtime/app-runner/run.py:main.attach_stable": (
        3,
        "host: R/.sr-lock-* and R/.sr-live-* beside the namespaces, not under one",
    ),
    "runtime/app-runner/run.py:main.cached_compile": (
        13,
        "before: a runtime build step of main's setup",
    ),
    "runtime/app-runner/run.py:main.cached_link": (
        10,
        "before: a runtime build step of main's setup",
    ),
    "runtime/app-runner/run.py:main.command": (
        4,
        "before: a runtime build step of main's setup",
    ),
    "runtime/app-runner/run.py:main.verify": (
        2,
        "before: the runtime's receipt, a step of main's setup that ends before the device's view is made",
    ),
    "runtime/app-runner/run.py:main.install_provider": (
        2,
        "before: copies a provider into the fresh prefix",
    ),
    "runtime/app-runner/run.py:main.provider_dylib": (
        1,
        "before: the sha of the provider it just copied into the fresh prefix",
    ),
    "runtime/app-runner/run.py:main.prebuilt_key": (
        1,
        "before: a runtime build step of main's setup",
    ),
    "runtime/app-runner/run.py:main.prebuilt_replay": (
        4,
        "before: a runtime build step of main's setup",
    ),
    "runtime/app-runner/run.py:main.prebuilt_store_step": (
        5,
        "before: a runtime build step of main's setup",
    ),
    "runtime/app-runner/run.py:copy_hosted_test_bundle": (
        1,
        "before: the XCTest copy main makes before the app starts",
    ),
    "runtime/app-runner/run.py:demand_page_init": (
        1,
        "before: seeds the fresh frames folder before DisplayHost starts",
    ),
    "runtime/app-runner/run.py:seed_frames": (
        2,
        "before: reads the fresh frames folder main just filled",
    ),
    "runtime/app-runner/run.py:scene_regions_entry": (
        2,  # the record, and the posture a phone with two screens starts in
        "before: writes the fresh frames folder before DisplayHost starts",
    ),
    "runtime/arm-hello/hello.py:make_prefix": (4, "before: builds the fresh prefix"),
    "runtime/app-runner/run.py:_resume_command.command": (
        2,
        "checked: O_EXCL creates (x) in the app run, which never follow a planted link",
    ),
    "runtime/app-runner/run.py:device_host_start": (
        2,
        "checked: O_EXCL creates (x) in the app run, which never follow a planted link",
    ),
    "runtime/app-runner/run.py:take_runner_lock": (
        2,
        "checked: O_EXCL|O_NOFOLLOW create, then a lock on that new descriptor",
    ),
    "runtime/app-runner/run.py:FrameStep.run": (
        1,
        "checked: the frames folder O_NOFOLLOW; plan files listed by name and read beneath that descriptor",
    ),
    "runtime/app-runner/run.py:prune_old_generations": (
        2,
        "checked: removes by descriptor beneath a pinned folder",
    ),
    "runtime/app-runner/device_channel.py:write_host_hint": (
        1,
        "checked: O_DIRECTORY|O_NOFOLLOW folder, written beneath it",
    ),
    "tools/frostline_core.py:record_tree_changed": (
        1,
        "checked: O_NOFOLLOW|O_NONBLOCK, fstat'd, a bounded read",
    ),
    "tools/frostline_core.py:cmd_trust.in_device": (
        1,
        "checked: trust_roots.filed reads the device store through read_guest_file",
    ),
    "tools/frostline_core.py:cmd_supervise": (
        1,
        "host: the supervisor's own control descriptor",
    ),
    "tools/frostline_core.py:show_to_tree": (
        1,
        "host: what the mount service shows beside the prefix; O_PATH and no last link, to compare two mounts, never read",
    ),
    "tools/frostline_mount.py:mount_verb": (
        1,
        "checked: lists a folder by its pinned descriptor",
    ),
    "tools/frostline_exec.py:Maps._sweep": (
        1,
        "checked: names only; each lock opened beneath the prefix and taken LOCK_NB",
    ),
    "tools/frostline_exec.py:run": (1, "host: tees into the caller's capture folder"),
    "tools/frostline_record.py:NativeRecorder.convert": (
        1,
        "host: the recording's own output folder (out/frames)",
    ),
    "tools/frostline_region_record.py:contact_strip": (
        1,
        "host: a region take's own folder",
    ),
    "tools/frostline_region_record.py:crop_take": (
        1,
        "host: a region take's own folder",
    ),
    "tools/frostline_runs.py:limit_log_files": (
        2,
        "checked: names only; each log read through read_guest_file",
    ),
    "tools/frostline_runs.py:services": (
        1,
        "checked: names only, links skipped; each log read through the door",
    ),
    "tools/frostline_runs.py:run_limits": (
        1,
        "checked: recorded_cgroup reads result.json through read_guest_json",
    ),
    "tools/frostline_runs.py:stage_reap": (
        1,
        "host: STATE/control/<run name>, O_NOFOLLOW",
    ),
    "tools/frostline_warm_pool.py:_standby_stop_now": (
        1,
        "host: the standby's R/control folder",
    ),
    "tools/frostline_warm_pool.py:_supervise_standby": (
        1,
        "host: the standby's R/control folder",
    ),
}

# file:function -> (count, the fix that moves it onto a door). Temporary: this map only shrinks, and must end empty.
OPEN_UNTIL_FIXED: dict[str, tuple[int, str]] = {
    # globs that remain after the door fixes merged; no fix branch yet
    "tools/frostline_record.py:frame_budget": (
        1,
        "no branch yet: the generation glob",
    ),
    "tools/frostline_core.py:hosted_trees": (
        1,
        "no branch yet: the ready-file glob",
    ),
    # the monitor's stderr drain reads an open descriptor and is not a call this test sees
    # run.py, no fix branch yet
    "runtime/app-runner/run.py:_generations": (
        1,
        "no branch yet: the app policy checks (#2783), the observer sha checks and their frames globs, standby's job log",
    ),
    "runtime/arm-hello/hello.py:Server.__exit__": (
        1,
        "no branch yet: server.log and dserver.log tails (fix/guest-runner-copies fixes run.py's twin only)",
    ),
    # host tools, no fix branch yet
    "tools/frostline_core.py:flow_frame": (
        3,
        "no branch yet: display.present and display.rgba through _flow_read_file, no O_NOFOLLOW",
    ),
    "tools/frostline_framelogs.py:context_id": (
        1,
        "no branch yet: the frames glob and the stat of what it finds",
    ),
}

# The file calls: dotted name -> the positional arguments that are paths (a path keyword of the same name counts too).
CALLS: dict[str, tuple[int, ...]] = {
    "open": (0,),
    "io.open": (0,),
    "os.open": (0,),
    "gzip.open": (0,),
    "tarfile.open": (0,),
    "shutil.copy": (0, 1),
    "shutil.copy2": (0, 1),
    "shutil.copyfile": (0, 1),
    "shutil.copytree": (0, 1),
    "shutil.move": (0, 1),
    "mmap.mmap": (0,),
    "fcntl.flock": (0,),
    "fcntl.lockf": (0,),
    "glob.glob": (0,),
    "glob.iglob": (0,),
    "os.listdir": (0,),
    "os.scandir": (0,),
    "os.walk": (0,),
}
# pathlib methods (and a DirEntry's stat): the receiver is the path
METHODS = {
    "open",
    "read_text",
    "read_bytes",
    "write_text",
    "write_bytes",
    "glob",
    "rglob",
    "iterdir",
}
GUEST = "guest"
RETURNS_LINES = 40  # a function longer than this is not read for the path it answers (path helpers are short)
GUEST_NODE = ast.Name(
    id="<a module function's guest path>"
)  # stands for what such a call answers
# calls whose answer is (or holds) their argument's path: builders, openers, containers
CARRY = {
    "Path",
    "pathlib.Path",
    "pathlib.PurePath",
    "str",
    "os.fspath",
    "os.fsencode",
    "os.path.join",
    "os.path.dirname",
    "os.path.realpath",
    "os.path.abspath",
    "os.path.normpath",
    "open",
    "io.open",
    "os.open",
    "os.fdopen",
    "os.dup",
    "sorted",
    "list",
    "tuple",
    "reversed",
    "next",
    "iter",
    "max",
    "min",
    "enumerate",
    "contextlib.ExitStack.enter_context",
}
CARRY_METHODS = {
    "joinpath",
    "with_name",
    "with_suffix",
    "resolve",
    "absolute",
    "expanduser",
    "glob",
    "rglob",
    "iterdir",
    "open",
    "format",
    "enter_context",
    "fileno",
}


def load_policy() -> ModuleType:
    spec = importlib.util.spec_from_file_location("guest_policy_table", POLICY)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@dataclass(frozen=True, eq=True)
class Tokens:
    """the table's names. A word (frames, app_run) matches a whole word of an identifier (frames_dir, self.prefix) and a
    record's key (s['frames'], s.get('app_run')); a file name (display.present) matches a path component, and one ending
    in .g or -g a prefix of one (frames.g2, server-g1); exact are names that are a root only in the file that grants it"""

    words: tuple[tuple[str, ...], ...]
    paths: tuple[str, ...]
    exact: frozenset[str]

    def text(self, lowered: str) -> bool:
        """whether lowered source text holds any of the names at all (a quick filter)"""
        return any(w in lowered for w in self.needles)

    @cached_property
    def needles(self) -> tuple[str, ...]:
        return tuple(
            {"_".join(w) for w in self.words}
            | {p.lower() for p in self.paths}
            | {e.lower() for e in self.exact}
        )

    @cache  # noqa: B019 - a few Tokens per run
    def name(self, ident: str) -> bool:
        if ident in self.exact:
            return True
        parts = tuple(p for p in ident.lower().split("_") if p)
        return any(
            parts[i : i + len(w)] == w
            for w in self.words
            for i in range(len(parts) - len(w) + 1)
        )

    def path(self, text: str) -> bool:
        for c in re.split(r"[/%{}]", text):
            for t in self.paths:
                if c == t or (t[-2:] in (".g", "-g") and c.startswith(t)):
                    return True
        return False


def tokens(table: tuple, file: str) -> Tokens:
    names = [
        n
        for _, _, ns in table
        for n in ns
        if not (n == "prefix" and file in INSTALL_PREFIX)
    ]
    words = tuple(tuple(n.split("_")) for n in names if re.fullmatch(r"[a-z_]+", n))
    paths = tuple(n for n in names if not re.fullmatch(r"[a-z_]+", n))
    exact: set[str] = set()
    if (
        file == RUNNER
    ):  # in run.py the grant's own variable names its root (run, dns_namespace, msl_requests)
        for grant, _, _ in table:
            exact |= set(re.findall(r"[A-Za-z_]\w*", grant)) - {"str", "get"}
    return Tokens(words, paths, frozenset(exact))


def imports(source: str) -> dict[str, str]:
    """every import of the module, its functions' own too, by the name it binds (a function's import counts module-wide)"""
    out = {}
    for m in re.finditer(
        r"^[ \t]*import ([\w.]+)(?: as (\w+))?[ \t]*(?:#.*)?$", source, re.M
    ):
        out[m[2] or m[1]] = m[1]
    for m in re.finditer(
        r"^[ \t]*from ([\w.]+) import ([\w, \t]+?)[ \t]*(?:#.*)?$", source, re.M
    ):
        for part in m[2].split(","):
            name, _, alias = part.strip().partition(" as ")
            if name:
                out[alias.strip() or name] = m[1] + "." + name
    for m in re.finditer(r"^[ \t]*(\w+) = load\('(\w+)', ([^\n]*)", source, re.M):
        path = re.search(
            r"(\w+)\.py'", m[3]
        )  # run.py's own loader: NAME = load('module', ROOT / 'dir/file.py')
        out[m[1]] = path[1] if path else m[2]
    return out


def dotted(node: ast.expr, aliases: dict[str, str]) -> str | None:
    parts = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if not isinstance(node, ast.Name):
        return None
    parts.append(aliases.get(node.id, node.id))
    return ".".join(reversed(parts))


def callee(call: ast.Call) -> str | None:
    f = call.func
    return (
        f.id
        if isinstance(f, ast.Name)
        else f.attr
        if isinstance(f, ast.Attribute)
        else None
    )


Labels = frozenset[str | int]


# nodes with nothing below them a visit wants (a name's or a constant's children are only its context)
LEAVES = (
    ast.Name,
    ast.Constant,
    ast.expr_context,
    ast.operator,
    ast.cmpop,
    ast.boolop,
    ast.unaryop,
    ast.alias,
    ast.Pass,
)


class Function:
    """one function's flow-insensitive taint: which names hold a guest path (GUEST) or come from parameter N; and its
    calls, each with the innermost function it is in"""

    def __init__(
        self,
        qual: str,
        node: ast.AST,
        params: list[str],
        module: "Module",
        attrs: set[str] | None = None,
    ) -> None:
        self.module, self.toks, self.aliases = module, module.toks, module.aliases
        self.attrs = (
            attrs if attrs is not None else set()
        )  # self.X the class sets to a guest path
        self.taint: dict[str, Labels] = {
            p: frozenset({i}) for i, p in enumerate(params)
        }
        self.calls: list[tuple[ast.Call, str]] = []
        bound: list[tuple[list[str], ast.AST]] = []

        self.sets: list[tuple[str, ast.AST]] = []  # self.X = value

        def bind(target: ast.AST, value: ast.AST) -> None:
            if (
                isinstance(target, ast.Attribute)
                and isinstance(target.value, ast.Name)
                and target.value.id == "self"
            ):
                self.sets.append((target.attr, value))
            elif isinstance(target, ast.Name):
                bound.append(([target.id], value))
            elif isinstance(target, ast.Starred):
                bind(target.value, value)
            elif isinstance(target, (ast.Tuple, ast.List)):
                if isinstance(value, (ast.Tuple, ast.List)) and len(value.elts) == len(
                    target.elts
                ):
                    for t, v in zip(target.elts, value.elts, strict=True):
                        bind(t, v)  # a, b = x, y: each its own
                else:
                    for t in target.elts:
                        bind(t, value)

        def visit(n: ast.AST, owner: str) -> None:
            for c in ast.iter_child_nodes(n):
                if isinstance(c, LEAVES):
                    continue
                if isinstance(c, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                    visit(c, owner + "." + c.name)
                    continue
                if isinstance(c, ast.Call):
                    self.calls.append((c, owner))
                elif isinstance(c, ast.Assign):
                    for t in c.targets:
                        bind(t, c.value)
                elif (
                    isinstance(c, (ast.AnnAssign, ast.AugAssign, ast.NamedExpr))
                    and c.value is not None
                ):
                    bind(c.target, c.value)
                elif isinstance(c, (ast.For, ast.AsyncFor, ast.comprehension)):
                    bind(c.target, c.iter)
                elif isinstance(c, (ast.With, ast.AsyncWith)):
                    for i in c.items:
                        if i.optional_vars is not None:
                            bind(i.optional_vars, i.context_expr)
                visit(c, owner)

        visit(node, qual)
        self.bound = bound
        self.settle()

    def settle(self) -> None:
        self.leaves: dict[int, tuple[frozenset[str], bool]] = {}
        bound = self.bound
        for _ in range(8):
            changed = False
            for names, value in bound:
                lab = self.labels(value)
                for name in names:
                    if lab - self.taint.get(name, frozenset()):
                        self.taint[name] = self.taint.get(name, frozenset()) | lab
                        changed = True
            if not changed:
                break

    def labels(self, e: ast.AST) -> Labels:
        names, guest = self.leaf(e)
        out: set[str | int] = {GUEST} if guest else set()
        for n in names:
            out |= self.taint.get(n, frozenset())
        return frozenset(out)

    def opened(self, e: ast.AST, seen: frozenset[str] = frozenset()) -> bool:
        """whether descriptor E was opened from a guest path, through any call (a lock's file): every argument of a call
        on the way counts, and names are followed through their assignments"""
        for n in ast.walk(e):
            if isinstance(n, ast.Call) and callee(n) in DOOR_CALLS:
                return False
            if isinstance(n, ast.Name) and n.id not in seen:
                if self.toks.name(n.id) or GUEST in self.taint.get(n.id, frozenset()):
                    return True
                if any(
                    self.opened(v, seen | {n.id})
                    for names, v in self.bound
                    if n.id in names
                ):
                    return True
            elif isinstance(n, ast.Attribute) and (
                self.toks.name(n.attr) or n.attr in self.attrs
            ):
                return True
        return False

    def pathish(self, e: ast.AST, seen: frozenset[str] = frozenset()) -> bool:
        """whether E builds a path (a / b, Path(), os.path.join, a string with a slash), itself or through a name bound
        to one: only such an answer of a module function is a guest path (a list of PIDs from a session is not)"""
        for n in ast.walk(e):
            if isinstance(n, ast.BinOp) and isinstance(n.op, ast.Div):
                return True
            if isinstance(n, ast.Call) and dotted(n.func, self.aliases) in (
                "Path",
                "pathlib.Path",
                "os.path.join",
            ):
                return True
            if (
                isinstance(n, ast.Constant)
                and isinstance(n.value, str)
                and "/" in n.value
            ):
                return True
            if isinstance(n, ast.Subscript) and self.key(n.slice):
                return True
            if isinstance(n, ast.Name) and n.id not in seen:
                if any(
                    self.pathish(v, seen | {n.id})
                    for names, v in self.bound
                    if n.id in names
                ):
                    return True
        return False

    def carried(self, c: ast.Call) -> list[ast.AST]:
        """what of a call its answer carries: a path builder's or an opener's arguments (and a path method's receiver), a
        record's key; any other call answers something else, unless its own name says it is a guest path (frames(s))"""
        f = c.func
        name = dotted(f, self.aliases)
        if callee(c) in DOOR_CALLS:
            return []  # a door's answer is no guest path
        if isinstance(f, ast.Attribute) and f.attr == "get" and c.args:
            return [ast.Subscript(value=f.value, slice=c.args[0])]
        if name in CARRY or (isinstance(f, ast.Attribute) and f.attr in CARRY_METHODS):
            return [
                *c.args,
                *(k.value for k in c.keywords),
                *([f.value] if isinstance(f, ast.Attribute) else []),
            ]
        if (back := self.module.carries(c)) is not None:
            args, guest = back
            return [*args, *([GUEST_NODE] if guest else []), f]
        return [f]

    def key(self, e: ast.AST) -> bool:
        return (
            isinstance(e, ast.Constant)
            and isinstance(e.value, str)
            and self.toks.name(e.value)
        )

    def leaf(self, e: ast.AST) -> tuple[frozenset[str], bool]:
        """the names E reads and whether it spells a table name itself; a door's answer is no guest path"""
        if (got := self.leaves.get(id(e))) is not None:
            return got
        names: set[str] = set()
        guest = False
        stack = [e]
        while stack:
            n = stack.pop()
            if n is GUEST_NODE:
                guest = True
                continue
            if isinstance(
                n, (ast.Lambda, ast.FunctionDef, ast.AsyncFunctionDef, ast.Compare)
            ):
                continue
            if isinstance(n, ast.Call):
                stack += self.carried(n)
                continue
            if isinstance(n, ast.comprehension):
                stack.append(
                    n.iter
                )  # its if-clauses choose items, they are none of them
                continue
            if isinstance(n, ast.IfExp):
                stack += [n.body, n.orelse]
                continue
            if isinstance(n, ast.Name):
                names.add(n.id)
                guest = guest or self.toks.name(n.id)
            elif isinstance(n, ast.Attribute):
                mine = (
                    isinstance(n.value, ast.Name)
                    and n.value.id == "self"
                    and n.attr in self.attrs
                )
                guest = guest or mine or self.toks.name(n.attr)
            elif isinstance(n, ast.Constant):
                guest = guest or (isinstance(n.value, str) and self.toks.path(n.value))
            elif isinstance(n, ast.Subscript):
                guest = guest or self.key(n.slice)
            if not isinstance(n, (ast.Name, ast.Constant)):
                stack.extend(
                    c for c in ast.iter_child_nodes(n) if not isinstance(c, LEAVES[2:])
                )
        got = (frozenset(names), guest)
        self.leaves[id(e)] = got
        return got


@dataclass(frozen=True)
class Hit:
    key: str  # file:function
    line: int
    what: str
    via: str | None = None  # the module function a call hands the guest path to


def path_args(call: ast.Call, spec: tuple[int, ...]) -> list[ast.expr]:
    out = [
        call.args[i]
        for i in spec
        if i < len(call.args) and not isinstance(call.args[i], ast.Starred)
    ]
    out += [
        k.value
        for k in call.keywords
        if k.arg in ("file", "path", "src", "dst", "fd", "dir_fd", "top", "pathname")
    ]
    return out


def beneath(call: ast.Call) -> bool:
    """os.open of one name by a folder's descriptor that neither follows a link at the name nor waits on what it finds
    there: the folder's own open is the call that is judged"""
    kw = {k.arg for k in call.keywords}
    flags = ast.unparse(call.args[1]) if len(call.args) > 1 else ""
    return (
        "dir_fd" in kw
        and "O_NOFOLLOW" in flags
        and any(f in flags for f in ("O_NONBLOCK", "O_EXCL", "O_DIRECTORY", "O_PATH"))
    )


def nonblocking_lock(name: str | None, call: ast.Call) -> bool:
    """a lock that cannot wait: a guest that holds it only makes this call fail"""
    return name in ("fcntl.flock", "fcntl.lockf") and "LOCK_NB" in ast.unparse(call)


def follows(call: ast.Call) -> bool:
    return not any(
        k.arg == "follow_symlinks"
        and isinstance(k.value, ast.Constant)
        and k.value.value is False
        for k in call.keywords
    )


def scopes(tree: ast.Module) -> Iterator[tuple[str, ast.AST, list[str]]]:
    """(qualname, node, parameters) of the module's own statements, each top-level function and each method; a nested
    function is part of the scope it is in (it shares its names) and its calls are named by its own qualname"""
    top = [
        n
        for n in tree.body
        if not isinstance(n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef))
    ]
    yield "<module>", ast.Module(body=top, type_ignores=[]), []
    for node in tree.body:
        inner = node.body if isinstance(node, ast.ClassDef) else [node]
        for f in inner:
            if isinstance(f, (ast.FunctionDef, ast.AsyncFunctionDef)):
                qual = (
                    node.name + "." + f.name
                    if isinstance(node, ast.ClassDef)
                    else f.name
                )
                a = f.args
                yield qual, f, [p.arg for p in a.posonlyargs + a.args + a.kwonlyargs]


class Module:
    """one product module's scan: its functions' taint, which parameters of each reach a file call (its sinks) and which
    its answer carries (its returns), across the modules of REGISTRY it imports by name"""

    def __init__(
        self, file: str, source: str, table: tuple, registry: dict[str, "Module"]
    ) -> None:
        self.file, self.registry, self.helpers = file, registry, frozenset[str]()
        self.toks = tokens(table, file)
        self.source, self.lines = source, source.lower().splitlines()
        self.aliases = imports(source)
        self.doors = DOORS.get(file, set())
        self.analysed: dict[str, Function] = {}
        self.sinks: dict[str, dict[int, str]] = {}
        self.returning: dict[str, Labels] = {}
        self.hits: list[Hit] = []

    @functools.cached_property
    def nodes(self) -> dict[str, tuple[ast.AST, list[str]]]:
        """its functions, parsed the first time anything asks (most modules never are)"""
        return {q: (node, params) for q, node, params in scopes(ast.parse(self.source))}

    def door(self, q: str) -> bool:
        return self.doors == "*" or q in self.doors

    def fn(self, q: str) -> Function:
        if q in self.analysed:
            return self.analysed[q]
        node, params = self.nodes[q]
        if "." not in q:
            self.analysed[q] = Function(q, node, params, self)
            return self.analysed[q]
        cls, attrs = (
            q.split(".")[0] + ".",
            set[str](),
        )  # a class: what its methods store in self.X first
        methods = [m for m in self.nodes if m.startswith(cls)]
        for m in methods:
            self.analysed[m] = Function(
                m, self.nodes[m][0], self.nodes[m][1], self, attrs
            )
        for _ in range(3):
            grew = {
                a
                for m in methods
                for a, v in self.analysed[m].sets
                if GUEST in self.analysed[m].labels(v)
            } - attrs
            if not grew:
                break
            attrs |= grew
            for m in methods:
                self.analysed[m].settle()
        return self.analysed[q]

    def target(self, c: ast.Call) -> tuple["Module", str] | None:
        """the module function a call runs: a top-level function of this module, or one of an imported product module"""
        f = c.func
        if (
            isinstance(f, ast.Name)
            and f.id in self.nodes
            and "." not in f.id
            and f.id != "<module>"
        ):
            return self, f.id
        if isinstance(f, ast.Attribute) and isinstance(f.value, ast.Name):
            other = self.registry.get(self.aliases.get(f.value.id, ""))
            if other is not None and f.attr in other.nodes:
                return other, f.attr
        return None

    def direct(self, c: ast.Call) -> tuple[str, list[ast.expr]] | None:
        name = dotted(c.func, self.aliases)
        if (
            name in CALLS
            and follows(c)
            and not (name == "os.open" and beneath(c))
            and not nonblocking_lock(name, c)
        ):
            return name, path_args(c, CALLS[name])
        f = c.func
        if (
            isinstance(f, ast.Attribute)
            and f.attr in METHODS
            and name not in CALLS
            and follows(c)
        ):
            return "." + f.attr + "()", [f.value]
        return None

    @staticmethod
    def arguments(
        c: ast.Call, params: list[str], want: set[int] | dict[int, str]
    ) -> list[ast.expr]:
        pairs = [(i, a) for i, a in enumerate(c.args) if not isinstance(a, ast.Starred)]
        pairs += [(params.index(k.arg), k.value) for k in c.keywords if k.arg in params]
        return [a for i, a in pairs if i in want]

    def through(
        self, c: ast.Call, f: Function, want: str | int
    ) -> tuple[str, list[ast.expr], str] | None:
        """a call that hands an argument carrying WANT (GUEST, or a parameter) to a module function whose parameter
        reaches a file call"""
        if not (c.args or c.keywords) or (t := self.target(c)) is None:
            return None
        if not any(
            want in f.labels(a)
            if isinstance(want, str)
            else any(isinstance(x, int) for x in f.labels(a))
            for a in [*c.args, *(k.value for k in c.keywords)]
        ):
            return None
        mod, q = t
        reach = mod.sink(q)
        if not reach:
            return None
        return q + "()", self.arguments(c, mod.nodes[q][1], reach), mod.file + ":" + q

    def carries(self, c: ast.Call) -> tuple[list[ast.expr], bool] | None:
        """for a call into a module function: the arguments its answer carries, and whether it answers a guest path itself"""
        if (t := self.target(c)) is None:
            return None
        mod, q = t
        back = mod.returns(q)
        return self.arguments(
            c, mod.nodes[q][1], {i for i in back if isinstance(i, int)}
        ), GUEST in back

    def returns(self, q: str) -> Labels:
        if q in self.returning:
            return self.returning[q]
        self.returning[q] = frozenset()  # a recursive call answers nothing more
        node = self.nodes[q][0]
        if (
            self.door(q)
            or (getattr(node, "end_lineno", 0) or 0) - getattr(node, "lineno", 0)
            > RETURNS_LINES
        ):
            return self.returning[q]
        f = self.fn(q)
        out = frozenset().union(
            *(
                f.labels(r.value)
                for r in ast.walk(node)
                if isinstance(r, ast.Return) and r.value and f.pathish(r.value)
            )
        )
        self.returning[q] = out
        return out

    def sink(self, q: str) -> dict[int, str]:
        """the parameters of top-level function Q that reach a file call"""
        if q in self.sinks:
            return self.sinks[q]
        self.sinks[q] = {}  # a recursive call reaches nothing more
        params = self.nodes[q][1]
        if self.door(q) or not params:
            return self.sinks[q]
        f = self.fn(q)
        if q in self.helpers:
            if any(self.direct(c) or self.through(c, f, 0) for c, _ in f.calls):
                self.hits.append(
                    Hit(
                        self.file + ":" + q,
                        getattr(self.nodes[q][0], "lineno", 0),
                        "opens its parameter",
                    )
                )
            return self.sinks[q]
        out: dict[int, str] = {}
        for c, _ in f.calls:
            got = self.direct(c) or self.through(c, f, 0)
            for a in got[1] if got else []:
                for i in (x for x in f.labels(a) if isinstance(x, int)):
                    out[i] = params[i]
        self.sinks[q] = out
        return out

    def scan(self) -> list[Hit]:
        """every file call on a guest-named path outside a door, and every call that hands one to a module function whose
        parameter reaches a file call. The helpers (OPENERS) are reviewed openers: a call into one is no finding, and each
        is reported once as opening its parameter."""
        if not self.helpers and not self.toks.text(self.source.lower()):
            return []  # no table name anywhere in it
        for q in self.helpers & set(self.nodes):
            self.sink(q)
        only = ONLY.get(self.file)
        for q, (node, _) in self.nodes.items():
            if (
                self.door(q)
                or q in self.helpers
                or only is not None
                and q.split(".")[0] not in only
            ):
                continue
            start, end = (
                getattr(node, "lineno", 1),
                getattr(node, "end_lineno", len(self.lines)),
            )
            if q == "<module>":
                start, end = 1, len(self.lines)
            if not self.toks.text("\n".join(self.lines[start - 1 : end])):
                continue  # no table name in it: nothing it opens is guest-named
            f = self.fn(q)
            for c, owner in f.calls:
                got = self.direct(c)
                via = None
                if got is None and (t := self.through(c, f, GUEST)) is not None:
                    got, via = (t[0], t[1]), t[2]
                if got is None:
                    continue
                lock = got[0] in ("fcntl.flock", "fcntl.lockf")
                if (
                    GUEST in frozenset().union(*(f.labels(a) for a in got[1]))
                    or lock
                    and f.opened(got[1][0])
                ):
                    self.hits.append(
                        Hit(self.file + ":" + owner, c.lineno, got[0], via)
                    )
        return self.hits


def module_name(rel: str) -> str:
    return (
        rel.removesuffix(".py").split("/", 1)[1].replace("/", ".")
        if rel.startswith(("tools/", "runner/"))
        else Path(rel).stem
    )


def scan_all(
    sources: dict[str, str], table: tuple, helpers: dict[str, frozenset[str]]
) -> list[Hit]:
    """every module's hits; a call into a function already found is that function's finding, not a second one"""
    registry: dict[str, Module] = {}
    mods = []
    for rel, source in sources.items():
        m = Module(rel, source, table, registry)
        m.helpers = helpers.get(rel, frozenset())
        registry.setdefault(module_name(rel), m)
        mods.append(m)
    hits = [h for m in mods for h in m.scan()]
    found = {
        h.key.partition(":")[0] + ":" + h.key.partition(":")[2].split(".")[0]
        for h in hits
    }
    return [h for h in hits if h.via is None or h.via not in found]


def scan(file: str, source: str, table: tuple) -> list[Hit]:
    """one module alone (the self-test)"""
    return scan_all({file: source}, table, {})


def product_files() -> Iterator[tuple[str, Path]]:
    """the product Python the guard reads, by its name in the maps (canon/stack/ dropped)"""
    for pattern in SCANNED:
        for p in sorted(REPO.glob(pattern)):
            if p.name.startswith("test_"):
                continue
            rel = p.relative_to(REPO).as_posix()
            yield rel.removeprefix("canon/stack/"), p


def grants(source: str) -> list[str]:
    """the text of each --allow-output grant in run.py's guest argv: the argument after the flag, or the iterable of a
    starred generator or list that yields ('--allow-output', d)"""
    tree = ast.parse(source)
    out = []
    for n in ast.walk(tree):
        if not isinstance(n, ast.List):
            continue
        flags = [
            e
            for e in n.elts
            if isinstance(e, ast.Constant) and e.value == "--allow-output"
        ]
        if not flags or not any(
            isinstance(e, ast.Call) and "guest_guard" in ast.unparse(e) for e in n.elts
        ):
            continue
        for i, e in enumerate(n.elts):
            if e in flags:
                out.append(ast.unparse(n.elts[i + 1]))
            elif isinstance(e, ast.Starred) and "'--allow-output'" in ast.unparse(e):
                v = e.value
                if isinstance(v, ast.GeneratorExp):
                    out.append(ast.unparse(v.generators[0].iter))
                else:
                    out.append(ast.unparse(v))
    return out


# run.py's main makes the prefix p fresh and empty, then fills it by path (mkdir, copytree, symlink, chmod) before it hands
# off to _generations(), which starts the first darlingserver and so the guest's first code. After that the guest can
# plant a link or a FIFO at any name in p, so a by-path write there would follow it: every one stays above the hand-off.
HAND_OFF = "_generations"
PREFIX_WRITE_METHODS = frozenset(
    {
        "mkdir",
        "write_text",
        "write_bytes",
        "symlink_to",
        "hardlink_to",
        "touch",
        "unlink",
        "rename",
        "replace",
        "chmod",
        "rmdir",
    }
)
PREFIX_WRITE_CALLS = frozenset(
    {
        "shutil.copytree",
        "shutil.copy",
        "shutil.copy2",
        "shutil.copyfile",
        "shutil.move",
        "shutil.rmtree",
        "os.makedirs",
        "os.mkdir",
        "os.symlink",
        "os.link",
        "os.rename",
        "os.replace",
        "os.unlink",
        "os.remove",
        "os.chmod",
        "os.rmdir",
        "os.mknod",
    }
)
# The prefix writes this pin is for, as (call, path): the launchd root's /Volumes, the app copy, the device time zone.
PINNED_PREFIX_WRITES = (
    ("mkdir", "Path(prefix) / 'Volumes'"),
    ("mkdir", "Path(prefix) / 'Volumes/SystemRoot'"),
    ("shutil.copytree", "app_copy"),
    ("shutil.copytree", "_tz_dst"),
    ("mkdir", "_tz_db"),
    ("symlink_to", "_tz_link"),
)


def own_nodes(fn: ast.AST) -> list[ast.AST]:
    """fn's nodes, not those of the functions, lambdas and classes defined in it."""
    out: list[ast.AST] = []
    todo = list(ast.iter_child_nodes(fn))
    while todo:
        n = todo.pop()
        if isinstance(
            n, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ClassDef)
        ):
            continue
        out.append(n)
        todo.extend(ast.iter_child_nodes(n))
    return out


def prefix_writes(source: str) -> tuple[list[int], list[tuple[int, str, str]]]:
    """main's hand-off lines and its by-path writes below the prefix, as (line, call, path). A path is below the prefix
    when it is the name prefix, or a /, .parent, Path() or os.path.join of one, or a local name assigned one."""
    main = next(
        n
        for n in ast.parse(source).body
        if isinstance(n, ast.FunctionDef) and n.name == "main"
    )
    nodes = own_nodes(main)
    names = {"prefix"}

    def below(e: ast.AST) -> bool:
        if isinstance(e, ast.Name):
            return e.id in names
        if isinstance(e, ast.BinOp) and isinstance(e.op, ast.Div):
            return below(e.left)
        if isinstance(e, ast.Attribute) and e.attr == "parent":
            return below(e.value)
        if (
            isinstance(e, ast.Call)
            and e.args
            and ast.unparse(e.func) in ("Path", "str", "os.path.join")
        ):
            return below(e.args[0])
        return False

    pairs: list[tuple[ast.expr, ast.expr]] = []
    for n in nodes:
        if isinstance(n, ast.Assign):
            pairs += [(t, n.value) for t in n.targets]
        elif isinstance(n, ast.For):
            # for link, to in ((a / 'x', '...'), ...): each element binds the target
            elts = (
                n.iter.elts if isinstance(n.iter, (ast.Tuple, ast.List)) else [n.iter]
            )
            pairs += [(n.target, e) for e in elts]
    grew = True
    while grew:
        grew = False
        for t, v in pairs:
            bound = (
                list(zip(t.elts, v.elts, strict=False))
                if isinstance(t, ast.Tuple) and isinstance(v, ast.Tuple)
                else [(t, v)]
            )
            for a, b in bound:
                if isinstance(a, ast.Name) and a.id not in names and below(b):
                    names.add(a.id)
                    grew = True
    hand_off = sorted(
        n.lineno
        for n in nodes
        if isinstance(n, ast.Call)
        and isinstance(n.func, ast.Name)
        and n.func.id == HAND_OFF
    )
    writes = []
    for n in nodes:
        if not isinstance(n, ast.Call):
            continue
        f = n.func
        if (
            isinstance(f, ast.Attribute)
            and f.attr in PREFIX_WRITE_METHODS
            and below(f.value)
        ):
            writes.append((n.lineno, f.attr, ast.unparse(f.value)))
        elif ast.unparse(f) in PREFIX_WRITE_CALLS:
            writes += [
                (n.lineno, ast.unparse(f), ast.unparse(a)) for a in n.args if below(a)
            ]
    return hand_off, sorted(writes)


def moved_past_hand_off(source: str, call: str, path: str) -> str:
    """source with the statement of main that makes the pinned write (call, path) moved to just after the hand-off."""
    tree = ast.parse(source)
    main = next(
        n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "main"
    )

    def makes(stmt: ast.AST, pred: Callable[[ast.Call], bool]) -> bool:
        return any(isinstance(c, ast.Call) and pred(c) for c in ast.walk(stmt))

    def is_write(c: ast.Call) -> bool:
        f = c.func
        if (
            isinstance(f, ast.Attribute)
            and f.attr == call
            and ast.unparse(f.value) == path
        ):
            return True
        return ast.unparse(f) == call and any(ast.unparse(a) == path for a in c.args)

    def is_hand_off(c: ast.Call) -> bool:
        return isinstance(c.func, ast.Name) and c.func.id == HAND_OFF

    def innermost(pred: Callable[[ast.Call], bool]) -> tuple[list[ast.stmt], int]:
        body, i = main.body, -1
        while True:
            hits = [k for k, s in enumerate(body) if makes(s, pred)]
            if not hits:
                return body, i
            here = body[hits[0]]
            inner = [
                getattr(here, f)
                for f in ("body", "orelse", "finalbody", "handlers")
                if getattr(here, f, None)
            ]
            deeper = next((b for b in inner if any(makes(s, pred) for s in b)), None)
            if deeper is None:
                return body, hits[0]
            body, i = deeper, -1

    w_body, w_i = innermost(is_write)
    stmt = w_body.pop(w_i)
    if not w_body:
        w_body.append(ast.Pass())
    h_body, h_i = innermost(is_hand_off)
    h_body.insert(h_i + 1, stmt)
    return ast.unparse(tree)


class GuestRootsOnePlace(unittest.TestCase):
    def test_run_py_grants_exactly_the_table_s_roots(self) -> None:
        table = load_policy().WRITE_ROOTS
        found = grants((REPO / RUNNER).read_text())
        self.assertTrue(
            found,
            "found run.py's guest argv (the list with guest_guard and --allow-output)",
        )
        for g in found:
            rows = [row for row in table if row[0] in g]
            self.assertEqual(
                len(rows),
                1,
                f"run.py grants {g!r}: add its row to guest_policy.WRITE_ROOTS, with the names paths below it are reached by",
            )
        for grant, _, _ in table:
            self.assertEqual(
                sum(grant in g for g in found),
                1,
                f"guest_policy.WRITE_ROOTS row {grant!r} is not one of run.py's grants",
            )


class GuestReadsOneDoor(unittest.TestCase):
    def setUp(self) -> None:
        self.table = load_policy().WRITE_ROOTS

    def test_a_plain_open_of_a_guest_path_is_found(self) -> None:
        src = (
            "def plain(prefix):\n"
            "    return open(prefix / 'frames' / 'x').read()\n"
            "def door(prefix):\n"
            "    return FRU.read_guest_file(prefix / 'frames' / 'x', 10)\n"
            "def through_a_name(state):\n"
            "    p = Path(state['app_run']) / 'result.json'\n"
            "    return p.read_bytes()\n"
            "def digest(path):\n"
            "    with open(path, 'rb') as f:\n"
            "        return f.read()\n"
            "def via_a_helper(s):\n"
            "    return digest(Path(s['frames']) / 'ui-1')\n"
            "def host(out):\n"
            "    return open(out / 'result.json').read()\n"
        )
        keys = sorted({h.key for h in scan("tools/x.py", src, self.table)})
        self.assertEqual(
            keys,
            [
                "tools/x.py:plain",
                "tools/x.py:through_a_name",
                "tools/x.py:via_a_helper",
            ],
        )

    def test_every_guest_path_file_call_is_a_door_or_listed(self) -> None:
        sources = {rel: p.read_text() for rel, p in product_files()}
        helpers = {
            rel: frozenset(
                k.split(":", 1)[1] for k in OPENERS if k.split(":", 1)[0] == rel
            )
            for rel in sources
        }
        hits = scan_all(sources, self.table, helpers)
        found: dict[str, list[Hit]] = {}
        for h in hits:
            found.setdefault(h.key, []).append(h)
        listed = (
            {k: (1, why) for k, why in OPENERS.items()} | ALLOWED | OPEN_UNTIL_FIXED
        )
        unlisted = sorted(set(found) - set(listed))
        self.assertEqual(
            unlisted,
            [],
            "these open a path below a guest write root by a plain call:\n"
            + "\n".join(
                f"  {k} line {found[k][0].line} {found[k][0].what}" for k in unlisted
            )
            + "\nopen it through a door: frostline_runs.read_guest_file / open_guest_file / open_guest_dir + open_guest_at /"
            " read_guest_json (tools), or run.py's guest_read / guest_dir / guest_write; a host-owned file reached through a"
            " guest-named variable goes in ALLOWED with why",
        )
        changed = sorted(
            f"{k}: {len(found.get(k, []))} calls, pinned at {n} ({', '.join(str(h.line) for h in found.get(k, []))})"
            for k, (n, _) in listed.items()
            if len(found.get(k, [])) != n
        )
        self.assertEqual(
            changed,
            [],
            "a listed function's guest-named file calls changed: review each, then the count",
        )
        self.assertEqual(set(ALLOWED) & set(OPEN_UNTIL_FIXED), set())
        self.assertEqual(set(OPENERS) & (set(ALLOWED) | set(OPEN_UNTIL_FIXED)), set())
        for k, why in [
            *OPENERS.items(),
            *((k, why) for k, (_, why) in ALLOWED.items()),
        ]:
            self.assertRegex(why, r"^(host|checked|before): ", k)


class PrefixFilledBeforeTheGuest(unittest.TestCase):
    def test_main_writes_the_prefix_by_path_only_before_the_first_generation(
        self,
    ) -> None:
        source = (REPO / RUNNER).read_text()
        hand_off, writes = prefix_writes(source)
        self.assertEqual(
            len(hand_off), 1, f"main hands off to {HAND_OFF}() exactly once"
        )
        late = [w for w in writes if w[0] > hand_off[0]]
        self.assertEqual(
            late,
            [],
            f"main writes the prefix by path after {HAND_OFF}() (line {hand_off[0]}) has started the guest: move it above"
            " the hand-off, or write through guest_write / guest_mkdir / guest_symlink",
        )
        found = {(call, path) for _, call, path in writes}
        self.assertEqual(
            [w for w in PINNED_PREFIX_WRITES if w not in found],
            [],
            "a pinned prefix write is no longer found",
        )
        # ALLOWED keeps main's guest-named file calls as "before:", which holds only above the hand-off
        hits = [
            h
            for h in scan(RUNNER, source, load_policy().WRITE_ROOTS)
            if h.key == f"{RUNNER}:main"
        ]
        self.assertTrue(hits)
        self.assertEqual([(h.line, h.what) for h in hits if h.line > hand_off[0]], [])

    def test_a_pinned_write_moved_past_the_hand_off_is_found(self) -> None:
        source = (REPO / RUNNER).read_text()
        for call, path in (
            PINNED_PREFIX_WRITES[0],
            PINNED_PREFIX_WRITES[2],
            PINNED_PREFIX_WRITES[3],
        ):
            with self.subTest(call=call, path=path):
                hand_off, writes = prefix_writes(
                    moved_past_hand_off(source, call, path)
                )
                self.assertEqual(len(hand_off), 1)
                late = {(c, p) for line, c, p in writes if line > hand_off[0]}
                self.assertIn((call, path), late)


if __name__ == "__main__":
    unittest.main()
