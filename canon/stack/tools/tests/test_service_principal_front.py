"""REVIEW-1799b P1: the service-side CLI is the service user, so a Go-served verb it runs through the installed front reached the
core as the service principal, which no owner rule binds (`frostline take OUT --step 'remove bob/X'` removed bob's private app).

The front now names the account a service-side call is made for (SUDO_USER, written by sudo or by the core; go/cmd/frostline,
wire `acting_for`) and the core decides the call as that account's. Three things stay in this tree:
  * a take's steps are the screen's own (input and observation on the take's own device), never an account or box verb;
  * the kit's own background work calls the front with no account in its environment, so it stays the kit's;
  * every call of the front in this tree, and every direct core call (USERS.core_call), is audited here: a new one fails this test
    until it is classified.
Run: cd canon/stack/tools && PYTHONPATH=tests python3 -m unittest tests.test_service_principal_front -v"""

import argparse
import ast
import importlib.util
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from types import ModuleType
from typing import Any
from unittest import mock

HERE = Path(__file__).resolve().parent
TOOLS = HERE.parent
sys.path.insert(0, str(TOOLS))
sys.path.insert(0, str(HERE))
import frostline_frame as FR  # noqa: E402
import frostline_users as USERS  # noqa: E402
from owner_store_fake import owner_store  # noqa: E402


def load(
    argv: list[str], caller: str, admin: bool = False
) -> tuple[ModuleType, list[mock._patch], str]:
    """frostline_core as `sudo -u frostline frostline ARGV` is for CALLER on a team box (the top-level CLI of a member)"""
    state = tempfile.mkdtemp(prefix="fl-spf-")
    os.environ.setdefault("FROSTLINE_HOME", str(TOOLS.parent))
    os.environ["FROSTLINE_STATE"] = state
    spec = importlib.util.spec_from_file_location(
        f"fl_spf_{caller}_{len(argv)}", TOOLS / "frostline_core.py"
    )
    assert spec is not None and spec.loader is not None
    core = importlib.util.module_from_spec(spec)
    old, sys.argv = sys.argv, ["frostline", *argv]
    patches = [
        mock.patch.object(USERS, "caller", return_value=caller),
        mock.patch.object(USERS, "multi_user", return_value=True),
        mock.patch.object(
            USERS,
            "is_admin",
            side_effect=lambda u: u is None or (admin and u == caller),
        ),
        mock.patch.object(
            USERS, "user_uid", side_effect=lambda u: {"alice": 1002}.get(u)
        ),
        mock.patch.object(USERS, "default_device", side_effect=lambda u, *a, **k: u),
    ]
    for p in patches:
        p.start()
    held = os.environ.pop(USERS.GATE_ENV, None)
    os.environ.pop("FROSTLINE_DEVICE", None)
    try:
        spec.loader.exec_module(core)
    finally:
        sys.argv = old
        os.environ.pop(USERS.GATE_ENV, None)
        os.environ.pop("FROSTLINE_DEVICE", None)
        if held is not None:
            os.environ[USERS.GATE_ENV] = held
    return core, patches, state


class TakeStepsAreTheScreensOwn(unittest.TestCase):
    def setUp(self) -> None:
        self.enterContext(owner_store())
        self.core, patches, state = load(["take", "out"], "alice")
        self.addCleanup(lambda: [p.stop() for p in patches])
        self.addCleanup(shutil.rmtree, state, True)

    def steps(self, *text: str) -> list[list[str]]:
        return FR.take_steps(self.core, argparse.Namespace(step=list(text), flow=None))

    def test_a_member_cannot_make_an_account_or_box_verb_a_step(self) -> None:
        # the probes of REVIEW-1799b P1 first, then every other verb that is not the screen's
        for text in (
            "remove bob/Probe",
            "apps --json",
            "add /tmp/x.app",
            "add /tmp/x.app --shared",
            "devices",
            "ps",
            "logs",
            "setup",
            "update",
            "doctor",
            "exec -- id",
            "run -c 1",
            "data clear",
            "snapshot restore x",
            "forward ls",
            "push-file x y",
            "trust add-root x",
            "gc",
            "net probe",
            "test x",
            "report",
            "autopsy",
            "stats",
            "_cache-build",
            "_down-step",
            "_up-step",
            "_supervise",
            "ls-prep",
            "prewarm",
            "bench",
            "mcp",
            "serve",
            "token ls",
            "team",
            "frostline remove bob/Probe",
        ):
            with self.subTest(text):
                with self.assertRaises(self.core.Fail) as caught:
                    self.steps(text)
                self.assertEqual(caught.exception.kind, "usage")

    def test_a_step_names_no_file_the_service_user_would_write_or_read(self) -> None:
        # REVIEW-1807 B1: a step runs the installed front as the service user in `/`; the front writes (screenshot) or opens
        # (multitouch) exactly the path it is given, so a step with a path replaces any service-writable file
        # (tap-state.sqlite, another member's app data) or reads any service-readable one
        victim = "/var/lib/frostline/frostline-agent/core-store.sqlite"
        secret = "/var/lib/frostline/apps/bob/Secret.app/Info.plist"
        for text in (
            f"screenshot {victim}",
            "screenshot out.png",
            "screenshot ../out.png",
            "screenshot -",
            f"screenshot --native {victim}",
            f"screenshot --scale 2 {victim}",
            f"screenshot -- {victim}",
            "screenshot --scale /etc/passwd",
            "screenshot --scale",
            "screenshot --path out.png",
            "screenshot --scale=2=x",
            f"multitouch {secret}",
            "multitouch 1 2",
            "tap-text Done",  # not a verb
        ):
            with self.subTest(text):
                with self.assertRaises(self.core.Fail) as caught:
                    self.steps(text)
                self.assertEqual(caught.exception.kind, "usage")

    def test_what_reaches_the_front_of_a_screenshot_step_carries_no_path(self) -> None:
        steps = self.steps("screenshot --native --scale 2")
        with mock.patch.object(self.core, "INSTALLED", True):
            argv = [self.core.via_front(["py", "-B", "cli"], s) for s in steps]
        self.assertEqual(
            argv, [[self.core.KIT_FRONT, "screenshot", "--native", "--scale", "2"]]
        )

    def test_no_allowlisted_step_has_an_argument_that_names_a_file(self) -> None:
        # the verb JSON says which arguments are files (io_kind); only the screenshot path is one, and take_steps refuses it
        import json

        paths = []
        for verb in sorted(FR.TAKE_STEP_VERBS):
            doc = json.loads((TOOLS / "verbs" / f"{verb}.json").read_text())
            for arg in doc["grammar"]["arguments"]:
                if arg.get("io_kind"):
                    paths.append((verb, arg["name"]))
        self.assertEqual(paths, [("screenshot", "path")])

    def test_what_a_take_does_to_the_screen_is_still_a_step(self) -> None:
        for text in (
            'tap-label "General"',
            "tap 20 30",
            "type hunter2",
            "key return",
            "swipe 10 10 10 200",
            "pinch 100 100 50 50",
            "back",
            "rotate landscape",
            "wait-stable 500",
            "wait-for Done",
            "expect --visible Done",
            "find Done",
            "look",
            "ui-tree",
            "screenshot",
            "screenshot --native --alpha --scale 2",
            "screenshot --scale=0.5 --hard-timeout 30",
            "frostline tap-label General",
            "tap-label -- --force",
            "type -- --device",
        ):
            with self.subTest(text):
                self.assertTrue(self.steps(text))

    def test_a_step_runs_on_the_takes_own_device_as_the_caller(self) -> None:
        # a verb option that names another device, the whole box or an admin's override moves a step off the take's own
        # session: the Python verbs run as gated children, which skip the owner gate, and a device word is read anywhere
        for text in (
            "tap --device bob 1 2",
            "tap --device=bob 1 2",
            "key return --solo",
            "rotate landscape --device bob",
            "tap 1 2 --force",
            "ui-tree --run-owner-only",
        ):
            with self.subTest(text):
                with self.assertRaises(self.core.Fail) as caught:
                    self.steps(text)
                self.assertEqual(caught.exception.kind, "usage")

    def test_the_probe_of_the_review_is_refused_before_anything_runs(self) -> None:
        argv_run = mock.Mock()
        with mock.patch.object(self.core.subprocess, "run", argv_run):
            with self.assertRaises(self.core.Fail):
                self.steps("remove bob/Probe", "apps --json", "add /tmp/x.app")
        argv_run.assert_not_called()


class TheKitsOwnCallsNameNoAccount(unittest.TestCase):
    """a front call the kit makes for itself on a reserved device inside a member's launch must not carry her name: the core
    would decide it as hers and refuse a reserved device"""

    def test_ending_the_background_recording_runs_with_no_caller_in_its_environment(
        self,
    ) -> None:
        core, patches, state = load(["up", "x"], "alice")
        self.addCleanup(lambda: [p.stop() for p in patches])
        self.addCleanup(shutil.rmtree, state, True)
        seen: dict[str, Any] = {}

        def run(argv: list[str], **kw: object) -> mock.Mock:
            seen["argv"], seen["env"] = argv, kw.get("env")
            return mock.Mock(returncode=0)

        live = {"id": "bgcache-1", "state": "ready"}
        env = {"SUDO_USER": "alice", "FROSTLINE_CALLER": "alice", "PATH": "/usr/bin"}
        with (
            mock.patch.dict(os.environ, env),
            mock.patch.object(core, "INSTALLED", True),
            mock.patch.object(core, "_bg_generating", return_value=False),
            mock.patch.object(core, "_bg_record", return_value={}),
            mock.patch.object(core.SS, "read", return_value=live),
            mock.patch.object(core, "supervisor_alive", return_value=True),
            mock.patch.object(core.subprocess, "run", run),
        ):
            result = core._bg_stop_recording()
        self.assertEqual(seen["argv"][0], core.KIT_FRONT, result)
        self.assertIsNotNone(
            seen["env"],
            "the call inherits the member's environment, so the core would decide it as hers",
        )
        self.assertNotIn("SUDO_USER", seen["env"])
        self.assertNotIn("FROSTLINE_CALLER", seen["env"])


# Every place this tree runs the installed front, and for whom. A call for a person keeps SUDO_USER in its environment (the front
# names that account to the core, which decides it as theirs); a kit job has none. A call that is not in this table fails the
# test: classify it here, or run it through one of these.
CALLER = "for the caller: the environment keeps SUDO_USER"
KIT = "the kit's own: the environment has no SUDO_USER or FROSTLINE_CALLER"
# The other way to reach the core as the service uid: USERS.core_call, the CLI's own socket call, which sends no acting_for (REVIEW-1807
# N3). It carries the CLI's own store verbs, never a member's verb, so the core decides it as the service: kit authority, by design.
# The CLI is the gate for them (owner rules in Python); a new direct call must be classified here too.
DIRECT = "a direct core socket call as the service, no acting_for: the CLI's own store or query, never a member's verb"
AUDITED = {
    (
        "frostline_users.py",
        "owner_call",
    ): DIRECT,  # _owner get/list/set: the ownership store the CLI's owner rules read and write (read_owner, record_owner)
    (
        "frostline_sessions.py",
        "_call",
    ): DIRECT,  # _session: the session store of the CLI's own lifecycle
    (
        "frostline_sessions.py",
        "ps",
    ): DIRECT,  # ps: the whole box's process query; callers filter it for a member (live/scan/down --all: own devices, counts, no others)
    (
        "frostline_commands/lifecycle.py",
        "_warm_launch",
    ): CALLER,  # add's warm-up screenshot; the core runs it as the member
    (
        "frostline_commands/lifecycle.py",
        "_cmd_test",
    ): CALLER,  # the test iteration's own stop
    (
        "frostline_core.py",
        "_bg_stop_recording",
    ): KIT,  # a foreground launch ends the background order recording (bgcache)
    (
        "frostline_core.py",
        "take_over_exec_host",
    ): CALLER,  # her own idle exec host (read_owner == CALLER)
    (
        "frostline_core.py",
        "down_own",
    ): CALLER,  # the stop of a session the command started; kit jobs run it under their own environment
    (
        "frostline_core.py",
        "_down_own_session",
    ): CALLER,  # open-url's stop of her foreground session
    (
        "frostline_core.py",
        "_capture_child",
    ): CALLER,  # take, frame and record steps: verbs the screen's own (take_steps)
    ("frostline_core.py", "cmd_prewarm"): CALLER,  # the installer's prewarm: an admin's
    (
        "frostline_core.py",
        "_bg_keyboard",
    ): KIT,  # the first-keyboard profile: drops SUDO_USER and FROSTLINE_CALLER itself
    ("frostline_core.py", "main"): CALLER,  # bench (an admin's census)
    (
        "frostline_report.py",
        "<live ui-tree>",
    ): CALLER,  # a report's live tree: the caller's own session
}
FRONT_NAMES = {"KIT_FRONT", "SEARCH_FRONT", "via_front", "core_call"}


def sites_in(node: ast.AST, rel: Path, fn: str = "<module>") -> set[tuple[str, str]]:
    """the (file, function) of every use of the installed front inside NODE"""
    found: set[tuple[str, str]] = set()
    for child in ast.iter_child_nodes(node):
        name = (
            child.name
            if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef))
            else fn
        )
        ident = (
            child.id if isinstance(child, ast.Name) else getattr(child, "attr", None)
        )
        if ident in FRONT_NAMES and name not in ("<module>", "via_front"):
            found.add((str(rel), name))
        if (
            isinstance(child, ast.Constant)
            and isinstance(child.value, str)
            and "libexec/frostline-client/frostline-linux-arm64" in child.value
            and name != "<module>"
        ):
            found.add(
                (
                    str(rel),
                    "<live ui-tree>" if rel.name == "frostline_report.py" else name,
                )
            )
        found |= sites_in(child, rel, name)
    return found


def front_sites() -> set[tuple[str, str]]:
    found: set[tuple[str, str]] = set()
    for path in sorted(TOOLS.rglob("*.py")):
        rel = path.relative_to(TOOLS)
        if rel.parts[0] in ("tests", "verbs", "resident-worker"):
            continue
        found |= sites_in(ast.parse(path.read_text()), rel)
    found.discard(
        ("frostline_run.py", "catalog_search")
    )  # `_search`: the front answers it itself, no call to the core
    return found


class EveryFrontCallIsAudited(unittest.TestCase):
    def test_no_front_call_is_unclassified(self) -> None:
        sites = front_sites()
        self.assertEqual(
            sorted(sites - set(AUDITED)),
            [],
            "a call of the installed front that is not audited: say whether it is made for a caller (SUDO_USER stays in its "
            "environment, so the core decides it as theirs) or is the kit's own (no SUDO_USER), and add it to AUDITED",
        )
        self.assertEqual(
            sorted(set(AUDITED) - sites), [], "an audited call that no longer exists"
        )


if __name__ == "__main__":
    unittest.main()
