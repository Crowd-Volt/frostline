"""Code Mode parity: every CLI operation is a d.* method, or the catalog says why a script may not have it.

The catalog is canon/stack/tools/verbs.json. An operation with an `agent` block is a d.* method (exposure core or namespace);
every other operation is `exposure: cli-only` and carries `cli_only`, the one-line reason a script cannot call it (an installer,
credentials, the caller's scope or the jail). Adding a verb without either fails here, so the CLI and Code Mode cannot drift.
The same holds for flags: each public flag of a d.* operation is reached by one of its method's `options` ({argument: flag},
a list of flags where one argument chooses among several) or is listed in the agent block's `cli_only_flags` with its reason.
"""

import contextlib
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import frostline_run as run
from test_flow_maestro import F

TOOLS = Path(__file__).resolve().parents[1]
CATALOG = json.loads((TOOLS / "verbs.json").read_text(encoding="utf-8"))
OPERATIONS = CATALOG["operations"]
EXAMPLES = TOOLS / "examples/run"
ROUTES = {
    name: route
    for operation in OPERATIONS.values()
    for name, route in operation.get("routes", {}).items()
}

# the stock strings the catalog carried before each reason was written: they say nothing about why a script may not call a verb
NOT_A_REASON = frozenset(
    (
        "Use code mode for typed device operations.",
        "This route has no dedicated tool in the current MCP surface.",
        "MCP uses the code-mode surface.",
        "Runtime or local installation entry point.",
        "Use the typed d.frame methods in code mode.",
        "Use d.record in execute.",
        "Use frostline net probe to check a declared or observed backend.",
        "MCP resources and fl.artifacts use the same bounded store.",
    )
)


# flags every verb has, which a script never names: the broker sets --json, and a call's budget is the run's
EVERY_VERB = frozenset(("--help", "--json", "--deadline"))
# operations whose flags another change decides: name the change
PENDING = {
    "look": "the Code Mode d.look scale:native lane owns look's options",
}


def grammar(path: str) -> list[dict]:
    """an operation's CLI arguments: its own, else (an action of a verb, `frame stats`) its verb's, which its actions share"""
    return (
        OPERATIONS[path].get("args")
        or OPERATIONS.get(path.split()[0], {}).get("args")
        or []
    )


def public_flags(path: str) -> list[str]:
    """the long flags of an operation's own CLI grammar that its help shows (an action's shared ones are its verb's to list)"""
    flags = []
    for argument in OPERATIONS[path].get("args") or ():
        names = [name for name in argument.get("flags") or () if name.startswith("--")]
        if names and argument.get("help") not in (None, "==SUPPRESS=="):
            flags.append(names[-1])
    return [flag for flag in flags if flag not in EVERY_VERB]


def reached(agent: dict) -> dict[str, str]:
    """{--flag: the argument that reaches it} of a method's options"""
    out = {}
    for key, flags in (agent.get("options") or {}).items():
        for flag in [flags] if isinstance(flags, str) else flags:
            out["--" + flag.removeprefix("!").split("=")[0].replace("_", "-")] = (
                key  # the broker names a flag in kebab case; a pinned token (!NAME=TOKEN) reaches NAME
            )
    return out


# methods whose options no one CLI call carries as written: the broker's store, the agent's machine, a gesture's route per
# kind, a take the prelude starts and stops
NOT_A_CLI_CALL = frozenset(("artifacts", "machine", "gesture", "record"))
# arguments a method needs before an option can be shown, beyond its required ones: {path: args}, {(path, option): args}
NEEDS = {
    "up": {"app": "demo"},
    "tap": {"target": "OK"},
    "type": {"text": "hi", "into": "Name"},
    "key": {"name": "home"},
    "swipe": {"x1": 10, "y1": 20, "x2": 30, "y2": 40, "holdMs": 100},
    "wait": {"label": "OK"},
    ("tap", "count"): {
        "target": {"x": 5, "y": 5}
    },  # a double tap at a point; a label's taps are calls of their own
    ("swipe", "curve"): {"holdMs": None},
    ("swipe", "fingers"): {"holdMs": None},
    **{
        ("wait", key): {"label": None, "still": True}
        for key in ("still", "ms", "orAfter", "whole", "region", "ignore")
    },
    **{("wait", key): {"label": None, "for": "quiet"} for key in ("for", "hold")},
    "net probe": {"url": "https://example.test"},
    "device open-url": {"url": "https://example.test"},
    "test flow": {"file": "flow.yaml"},
    "fork": {"url": "https://example.test"},
    "device location": {"change": "route", "points": "27.7,85.3 27.8,85.4"},
}
# a value of the form the CLI parses, where a word would not do
VALUES = {
    "--region": ["0,0,100,100"],
    "--ignore": ["0,0,10,10"],
    "--pixel": ["10,10=FFFFFF"],
    "--status-bar-time": "9:41",
    "--location": "27.7,85.3",
    "--max-tests-per-session": "auto",
    "--until": "first-ui",
    "--hz": 30,
    "--time-scale": 2,
    "--ms": 100,
    "--out": "out/frames",
    "--junit": "out/junit.xml",
    "--output": "out/flow",
    "--url": "https://example.test",
    "--count": 2,
    "--after": "1s",
}
# required arguments by their declared type
BY_TYPE = {
    "string": "demo",
    "integer": 1,
    "number": 1,
    "boolean": True,
    "true": True,
    "string[]": ["demo"],
    "Point": {"x": 1, "y": 1},
    "Appearance": "dark",
    "TapTarget": "OK",
    "ForkEnds": "run",
    "WaitFor": "quiet",
    "LocationAction": "route",
}


def sample(path: str, flag: str, declared: object) -> object:
    """a value of DECLARED (the method's type) that the CLI parses for FLAG"""
    if flag in VALUES:
        return VALUES[flag]
    if isinstance(declared, list):
        first = declared[0]
        return (
            json.loads(first)
            if first.startswith('"') or first[0].isdigit()
            else BY_TYPE[str(first)]
        )
    return BY_TYPE[str(declared)]


class FlagsReachTheCli(unittest.TestCase):
    """each option of a method that calls the CLI puts its flag on the CLI's command line, and the CLI parses that line"""

    def setUp(self) -> None:
        self.root = Path(
            self.enterContext(tempfile.TemporaryDirectory(prefix="lab-parity-"))
        )
        self.enterContext(
            mock.patch.object(run, "artifact_root", return_value=self.root)
        )
        # found_by: a run show of the device's own last run, which an agent's run list reads first (agent_runs)
        self.cli = mock.Mock(
            return_value={
                "ok": True,
                "state": "ready",
                "devices": [],
                "found_by": "this device's last session",
            }
        )

    def test_every_option_is_on_the_command_line(self) -> None:
        for path, operation in OPERATIONS.items():
            agent = operation.get("agent") or {}
            if path in PENDING or agent.get("custom") in NOT_A_CLI_CALL:
                continue
            raw = agent.get("args") or {}
            shapes: list[dict] = raw if isinstance(raw, list) else [raw]
            declared = {
                key.rstrip("?"): value
                for shape in shapes
                for key, value in shape.items()
            }
            required = {
                key: value for key, value in shapes[0].items() if not key.endswith("?")
            }
            for key, flag in (agent.get("options") or {}).items():
                if not isinstance(flag, str):
                    continue
                with self.subTest(path=path, option=key):
                    name = "--" + flag.removeprefix("!").replace("_", "-")
                    value = (
                        False
                        if flag.startswith("!")
                        else sample(path, name, declared[key])
                    )
                    options = {k: sample(path, k, v) for k, v in required.items()}
                    options |= (
                        NEEDS.get(path, {}) | NEEDS.get((path, key), {}) | {key: value}
                    )
                    options = {k: v for k, v in options.items() if v is not None}
                    self.cli.reset_mock()
                    broker = run.Broker(
                        self.cli, run_id="parity", device="d2", journal=False
                    )
                    reply = broker.handle(
                        {
                            "op": "device",
                            "args": {"path": agent["path"], "options": options},
                        }
                    )
                    self.assertTrue(self.cli.called, reply)
                    argv = self.cli.call_args.args[0][3:]
                    self.assertTrue(
                        any(
                            word == name or word.startswith(name + "=") for word in argv
                        ),
                        argv,
                    )
                    F.parser().parse_args(argv)


# the one exception: an option that sends exactly one token of a CLI-only flag, {(path, flag): (option, token)}
PINNED_TOKENS = {("up", "--variant"): ("park", "nopark")}
# flags a script must never pass, whatever a later change makes an option: secrets, host paths and host resources, another
# session's device, run or record. Each is in its method's cli_only_flags and in none of its options.
MUST_STAY_CLI_ONLY = {
    "up": "--secrets --secret-env --secret-arg --cpus --slots --take-over-data --app --dev --variant",
    "relaunch": "--app",
    "down": "--all --session",
    "logs": "--all --run --service --launcher --cursor --since --head",
    "autopsy": "--run",
    "type": "--secret",
    # wait --for is d.wait({for}) by root's 12-14 ruling, under serve's pinned rule on the words: a pinned token waits for no run,
    # and only an unpinned admin for a host file (test_codemode_wait_for)
    "state.clear": "--all",
    "test.xctest": "--cpus --slots --variant --same-path --same-path-rw",
    "test.flow": "--secrets --env --env-file --devices --config",
    "report": "--run --redact --out",
}
# the arguments each door needs before the flag under test
DOOR_NEEDS = {
    "up": {"app": "demo"},
    "tap": {"target": "OK"},
    "type": {"text": "hi"},
    "key": {"name": "home"},
    "swipe": {"x1": 1, "y1": 1, "x2": 2, "y2": 2},
    "wait": {"label": "OK"},
    "net.probe": {"url": "https://e.test"},
    "test.flow": {"file": "f.yaml"},
    "state.clear": {"app": "demo"},
    "test.xctest": {"project": "p"},
    "app.remove": {"name": "demo"},
}
PINNED = {
    "scopes": ["drive", "install"],
    "devices": ["d2"],
    "name": "fx",
    "hash": "f" * 64,
}


def camel(flag: str) -> str:
    head, *rest = flag.removeprefix("--").split("-")
    return head + "".join(word.capitalize() for word in rest)


class CliOnlyFlagsNeverReachTheCli(unittest.TestCase):
    """the refusals themselves, not only the bookkeeping: a CLI-only flag reaches no command line through any door"""

    def setUp(self) -> None:
        self.root = Path(
            self.enterContext(tempfile.TemporaryDirectory(prefix="fl-doors-"))
        )
        self.enterContext(
            mock.patch.object(run, "artifact_root", return_value=self.root)
        )
        self.enterContext(
            mock.patch.object(
                run.AUTH, "room", side_effect=lambda *_, **__: contextlib.nullcontext()
            )
        )
        reply = {"ok": True, "state": "ready", "devices": [{"device": "d2"}]}
        self.cli = mock.Mock(return_value=reply | {"lines": [], "redacted": True})

    def test_the_flags_that_must_stay_cli_only_are_no_option(self) -> None:
        agents = {
            (operation.get("agent") or {}).get("path"): operation.get("agent")
            for operation in OPERATIONS.values()
        }
        for path, flags in MUST_STAY_CLI_ONLY.items():
            agent = agents.get(path)
            if (
                agent is None
            ):  # fail, never skip: a renamed method must not leave its flags unguarded
                self.fail(f"no method d.{path}: update MUST_STAY_CLI_ONLY")
            for flag in flags.split():
                with self.subTest(path=path, flag=flag):
                    self.assertIn(flag, agent.get("cli_only_flags", {}))
                    if (path, flag) in PINNED_TOKENS:
                        continue  # test_a_pinned_token_sends_only_its_token
                    self.assertNotIn(flag, reached(agent))

    def test_a_pinned_token_sends_only_its_token(self) -> None:
        """d.up park: false is the one option that reaches a CLI-only flag, and only with the token nopark: true or absent sends
        nothing, anything else is a typed refusal before any call (root 12-13 ruling B)"""
        agents = {
            op["agent"]["path"]: op["agent"]
            for op in OPERATIONS.values()
            if op.get("agent")
        }
        for (path, flag), (key, token) in PINNED_TOKENS.items():
            self.assertEqual(
                {
                    k: v
                    for k, v in agents[path]["options"].items()
                    if v.removeprefix("!").split("=")[0] == flag[2:]
                },
                {key: f"!{flag[2:]}={token}"},
            )
        sent = []
        for value in (False, True, None, "nopark", 0):
            self.cli.reset_mock()
            broker = run.Broker(self.cli, run_id="pinned", device="d2", journal=False)
            options = {"app": "demo"} | ({} if value is None else {"park": value})
            reply = broker.handle(
                {"op": "device", "args": {"path": "up", "options": options}}
            )
            sent.append(
                [
                    w
                    for w in self.cli.call_args.args[0][3:]
                    if w.startswith("--variant") or w == "nopark"
                ]
                if self.cli.called
                else reply.get("error")
            )
        self.assertEqual(sent[:3], [["--variant=nopark"], [], []])
        self.assertEqual(sent[3:], ["usage", "usage"])

    def test_no_door_puts_a_cli_only_flag_on_the_command_line(self) -> None:
        for operation in OPERATIONS.values():
            agent = operation.get("agent") or {}
            for flag in agent.get("cli_only_flags") or {}:
                path, word = agent["path"], flag.removeprefix("--")
                base = DOOR_NEEDS.get(path, {})
                doors: list[dict] = []
                for key in {camel(flag), word.replace("-", "_"), word, flag}:
                    for value in ("x", True):
                        doors.append(
                            {
                                "op": "device",
                                "args": {"path": path, "options": base | {key: value}},
                            }
                        )
                for holder in ("flags", "options", "opts"):
                    doors.append(
                        {
                            "op": "device",
                            "args": {
                                "path": path,
                                "options": base | {holder: {word: "x"}},
                            },
                        }
                    )
                if (
                    raw := agent.get("direct")
                    or agent.get("custom")
                    or agent.get("route")
                ):
                    doors.append({"op": raw, "args": base | {camel(flag): "x"}})
                    doors.append({"op": raw, "args": base | {"flags": {word: "x"}}})
                if agent.get("fanout"):
                    group = {
                        "path": path,
                        "options": base | {camel(flag): True},
                        "devices": ["d2"],
                    }
                    doors.append({"op": "group", "args": group})
                for policy in (None, PINNED):
                    for door in doors:
                        with self.subTest(
                            path=path,
                            flag=flag,
                            policy=bool(policy),
                            door=json.dumps(door),
                        ):
                            self.cli.reset_mock()
                            broker = run.Broker(
                                self.cli,
                                run_id="doors",
                                device="d2",
                                journal=False,
                                token_policy=policy,
                            )
                            broker.handle(json.loads(json.dumps(door)))
                            argv = [
                                word
                                for call in self.cli.call_args_list
                                for word in call.args[0]
                            ]
                            self.assertFalse(
                                [
                                    w
                                    for w in argv
                                    if w == flag or w.startswith(flag + "=")
                                ],
                                argv,
                            )

    def test_a_text_option_never_takes_a_flag(self) -> None:
        """a word or text option on the catalog's generic path refuses a value that starts with --, before any call (kinds W
        and T; the hand-translated ones attach their value with =)"""
        for operation in OPERATIONS.values():
            agent = operation.get("agent") or {}
            hand = run.ARG_KEYS.get(
                agent.get("direct") or agent.get("custom") or "", ""
            )
            kinds = {
                flag: kind
                for name in operation.get("routes", {})
                for flag, kind in ROUTES[name]["flags"].items()
            }
            for key, flag in (agent.get("options") or {}).items():
                if not isinstance(flag, str) or key in hand.split():
                    continue
                kind = kinds.get("--" + flag, "")
                if kind.startswith(
                    "L"
                ):  # free text that may start with --: only the app's own arguments, bound with =
                    self.assertEqual((agent["path"], key), ("up", "appArgs"))
                if kind not in ("W", "T"):
                    continue
                with self.subTest(path=agent["path"], option=key):
                    self.cli.reset_mock()
                    broker = run.Broker(
                        self.cli, run_id="doors", device="d2", journal=False
                    )
                    needs = DOOR_NEEDS.get(agent["path"], {})
                    options = needs | {key: "--x"}
                    door = {
                        "op": "device",
                        "args": {"path": agent["path"], "options": options},
                    }
                    self.assertFalse(broker.handle(door).get("ok"))
                    self.cli.assert_not_called()


class CodeModeParity(unittest.TestCase):
    def test_every_public_flag_is_an_option_or_says_why_not(self) -> None:
        for path, operation in OPERATIONS.items():
            agent = operation.get("agent")
            if agent is None or path in PENDING:
                continue
            with self.subTest(path=path):
                flags, options = public_flags(path), reached(agent)
                why_not = agent.get("cli_only_flags", {})
                for flag in flags:
                    if flag in options and (agent["path"], flag) not in PINNED_TOKENS:
                        self.assertNotIn(
                            flag,
                            why_not,
                            f"{path} {flag}: an option needs no cli_only_flags reason",
                        )
                        continue
                    reason = why_not.get(flag)
                    self.assertIsInstance(
                        reason,
                        str,
                        f"{path} {flag}: add an option of d.{agent['path']} or a cli_only_flags reason",
                    )
                    self.assertGreater(
                        len(reason.split()),
                        3,
                        f"{path} {flag}: say why a script may not pass it",
                    )
                self.assertFalse(
                    set(why_not) - set(flags),
                    f"{path}: cli_only_flags names no public flag",
                )
                names = {
                    name
                    for argument in grammar(path)
                    for name in argument.get("flags") or ()
                }
                self.assertFalse(
                    set(options) - names, f"{path}: an option names no flag of the CLI"
                )

    def test_every_operation_is_a_method_or_says_why_not(self) -> None:
        for path, operation in OPERATIONS.items():
            with self.subTest(path=path):
                if "agent" in operation:
                    self.assertIn(operation["exposure"], ("core", "namespace"))
                    self.assertNotIn(
                        "cli_only",
                        operation,
                        "a d.* method needs no cli_only reason: remove it",
                    )
                    continue
                self.assertEqual(operation["exposure"], "cli-only")
                reason = operation.get("cli_only")
                self.assertIsInstance(
                    reason,
                    str,
                    f"{path}: add a d.* method (an agent block) or a cli_only reason",
                )
                self.assertTrue(
                    reason.strip(),
                    f"{path}: add a d.* method (an agent block) or a cli_only reason",
                )
                self.assertNotIn(
                    reason, NOT_A_REASON, f"{path}: say why a script may not call it"
                )

    def test_a_route_bound_method_names_a_route(self) -> None:
        for path, operation in OPERATIONS.items():
            agent = operation.get("agent") or {}
            if "route" in agent:
                with self.subTest(path=path):
                    self.assertIn(agent["route"], ROUTES)

    def test_every_namespace_is_described(self) -> None:
        namespaces = CATALOG["code_mode"]["surface"]["namespaces"]
        used = {
            op["agent"]["path"].split(".")[0]
            for op in OPERATIONS.values()
            if op.get("exposure") == "namespace"
        }
        self.assertEqual(used, set(namespaces))


@unittest.skipUnless(
    os.environ.get("FROSTLINE_TEST_DEVICE") and shutil.which("frostline"),
    "needs a device that is up: FROSTLINE_TEST_DEVICE=NAME and the installed frostline",
)
class OnADevice(unittest.TestCase):
    """The examples that exercise each method a parity PR added, run end to end on a real device (a lab sets the device)."""

    # each example a parity PR added, and what its answer must hold
    EXAMPLES = {
        "box-reads.js": (
            "default_type",
            "release",
            "health",
            "fps",
            "unknown_capability",
        ),
        "launch-options.js": ('"condition": "usage"', '"strict_tap": "no-effect"'),
        "report-and-remove.js": (
            '"artifact_kind": "report"',
            '"remove_missing": "not-found"',
        ),
    }

    def test_the_parity_examples(self) -> None:
        for name, keys in self.EXAMPLES.items():
            with self.subTest(example=name):
                done = subprocess.run(
                    [
                        "frostline",
                        "--device",
                        os.environ["FROSTLINE_TEST_DEVICE"],
                        "--json",
                        "run",
                        str(EXAMPLES / name),
                    ],
                    capture_output=True,
                    text=True,
                    timeout=600,
                    check=False,
                )
                out = json.loads(done.stdout.strip().splitlines()[-1])
                self.assertTrue(out.get("ok"), out)
                text = json.dumps(out)
                for key in keys:
                    self.assertIn(key, text)


if __name__ == "__main__":
    unittest.main()
