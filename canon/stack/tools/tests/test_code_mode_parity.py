"""Code Mode parity: every CLI operation is a d.* method, or the catalog says why a script may not have it.

The catalog is canon/stack/tools/verbs.json. An operation with an `agent` block is a d.* method (exposure core or namespace);
every other operation is `exposure: cli-only` and carries `cli_only`, the one-line reason a script cannot call it (an installer,
credentials, the caller's scope or the jail). Adding a verb without either fails here, so the CLI and Code Mode cannot drift.
The same holds for flags: each public flag of a d.* operation is reached by one of its method's `options` ({argument: flag},
a list of flags where one argument chooses among several) or is listed in the agent block's `cli_only_flags` with its reason.
"""

import json
import os
import shutil
import subprocess
import unittest
from pathlib import Path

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


# the broker checks (the flags reach the CLI, a CLI-only one never does) are in canon/go/codemode/run/misc_parity_linux_test.go
class CliOnlyFlagsStayCliOnly(unittest.TestCase):
    """the flags a script must never pass are no option of any method"""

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
                        continue  # TestParityAPinnedTokenSendsOnlyItsToken (Go)
                    self.assertNotIn(flag, reached(agent))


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
