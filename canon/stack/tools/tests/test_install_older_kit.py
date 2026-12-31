"""install.sh over an older kit: `frostline update --rollback` runs the ACTIVE kit's installer over the kit from before it, so each word that it
says to a kit's own program must be one that the older kit knows, or the installer asks first. RELEASED is what the published kits know.
When a release is out, add its line; when a call gets a new word, this file is red until the installer asks.
Run: python3 -m unittest canon/stack/tools/tests/test_install_older_kit.py"""

import json
import re
import subprocess
import tempfile
import unittest
from pathlib import Path

CANON = Path(__file__).resolve().parents[3]
INSTALL = (CANON / "stack/kit/install.sh").read_text()
STORE = {
    "build": "--min-free-gb --xctest-platform",
    "publish": "--account --state --dry-run",
    "attach": "--account --uid --no-unit",
    "detach": "--account --uid",
    "check": "",
    "prune": "--uid --account --state --prefix --kits --dry-run --active-only --want-free",
}
OTHERS = {
    "frostline_guard_uninstall.py": {"": ""},
    "frostline_ksm.py": {"enable": "--persist", "disable": "--no-persist"},
    "frostline_launch.py": {"sync": "", "enter": "", "core": "--state"},
    "frostline_nsd.py": {"fair-shares": "", "forward-guard": ""},
    "frostline_setup.py": {"": "--refresh-custody --json"},
    "frostline_views.py": {"": "--release-stable"},
    "readahead.py": {"boot-replay": ""},
    "userns-setup.sh": {"": "--account --kits --kit"},
}
RELEASED = {
    "0.4.0": {"frostline_store.py": STORE, **OTHERS},
    "0.5.0": {
        "frostline_store.py": {**STORE, "remove": "--key --prefix"},
        **OTHERS,
    },
}
# not said to an older kit: prepare_store and clean_ended ask the kit first; `remove` is said by a kit's installer to its own kit
# (setup --remove)
NOT_SAID = {
    ("frostline_store.py", "prepare"),
    ("frostline_store.py", "remove"),
    ("frostline_unit.py", "ended"),
}
CALL = re.compile(
    r"""(frostline_\w+\.py|readahead\.py|userns-setup\.sh|\$store_tool|\$tool)["']?((?:[ ]+[^|&;)>]*)?)"""
)


def calls() -> set[tuple[str, str, str]]:
    """(program, its word or "", an option or "") for each place where install.sh runs a program of a kit"""
    found = set()
    for line in INSTALL.replace("\\\n", " ").splitlines():
        if line.lstrip().startswith("#"):
            continue
        for part in re.findall(
            r"\b(?:run_cache_prune|prune_shared_caches)\b([^|;]*)", line
        ):
            for option in re.findall(r"(?<![\w-])--[a-z][\w-]*", part.split(" #")[0]):
                found.add(("frostline_store.py", "prune", option))
        if not re.search(r"python3 |\bbash |ExecStart=", line):
            continue
        for program, said in CALL.findall(line):
            program = "frostline_store.py" if program.startswith("$") else program
            said = said.split(" -- ")[0]
            word = re.match(r" +([a-z][a-z-]*)(?=[ \"']|$)", said)
            options = re.findall(r"(?<![\w-])--[a-z][\w-]*", said)
            if word or options:
                name = word.group(1) if word else ""
                found |= {(program, name, o) for o in options or [""]}
    return found


def function(name: str) -> str:
    found = re.search(rf"^{name}\(\) ?\{{.*?^\}}\n", INSTALL, re.S | re.M)
    assert found, name
    return found.group(0)


# a store tool that knows what a released one knows, and writes down what it was asked to do
TOOL = """import argparse, json, sys
ap = argparse.ArgumentParser(); sub = ap.add_subparsers(dest="cmd", required=True)
for word, options in json.loads({words!r}).items():
    p = sub.add_parser(word)
    for option in options.split(): p.add_argument(option)
    if word == "build": p.add_argument("rest", nargs="*")
print("did", ap.parse_args().cmd)
"""


class OlderKit(unittest.TestCase):
    def steps(
        self, tool: str | None, one_account: str = "0"
    ) -> subprocess.CompletedProcess[str]:
        """the installer's three store steps in their order, over a kit whose store tool is TOOL (None: this tree's kit)"""
        with tempfile.TemporaryDirectory() as d:
            prefix = CANON
            if tool is not None:
                prefix = Path(d)
                (prefix / "stack/tools").mkdir(parents=True)
                (prefix / "stack/tools/frostline_store.py").write_text(tool)
            script = f"""set -euo pipefail
PREFIX='{prefix}' ACCOUNT=ada ACCOUNT_UID=7 ONE_ACCOUNT={one_account} TEAM=0
log() {{ echo "log: $*"; }}
others_here() {{ :; }}
store_owner() {{ :; }}
doit() {{ echo "step: $1"; shift; {'"$@" || exit 1' if tool is not None else ":"}; }}
{function("prepare_store")}prepare_store
doit build python3 -B "$PREFIX/stack/tools/frostline_store.py" build --min-free-gb 5 --
doit attach python3 -B "$PREFIX/stack/tools/frostline_store.py" attach --account "$ACCOUNT"
"""
            return subprocess.run(
                ["bash", "-c", script], capture_output=True, text=True, timeout=60
            )

    def test_each_word_the_installer_says_is_one_that_released_kits_know(self) -> None:
        said = calls()
        # the reader above still finds the calls it is there for
        for known in (
            ("frostline_store.py", "attach", "--account"),
            ("frostline_store.py", "prune", "--want-free"),
            ("frostline_store.py", "prepare", "--others"),
            ("frostline_nsd.py", "fair-shares", ""),
            ("userns-setup.sh", "", "--kit"),
        ):
            self.assertIn(known, said)
        for release, programs in RELEASED.items():
            for program, word, option in sorted(said):
                if (program, word) in NOT_SAID:
                    continue
                with self.subTest(release=release, call=f"{program} {word} {option}"):
                    words = programs.get(program, {})
                    self.assertIn(word, words)
                    self.assertIn(option, ["", *words[word].split()])

    def test_the_way_back_to_a_released_kit_leaves_the_unknown_step_out(self) -> None:
        for release, programs in RELEASED.items():
            with self.subTest(release=release):
                words = json.dumps(programs["frostline_store.py"])
                done = self.steps(TOOL.format(words=words))
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                self.assertEqual(done.stdout.count('no step "prepare"'), 1)
                self.assertIn("did build\nstep: attach\ndid attach\n", done.stdout)
                self.assertNotIn("How the store is shown", done.stdout)

    def test_a_kit_that_knows_the_step_never_goes_without_it(self) -> None:
        done = self.steps(None)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("step: How the store is shown to ada", done.stdout)
        self.assertNotIn("log:", done.stdout)

    def test_any_other_failure_of_the_step_stays_an_error(self) -> None:
        words = json.dumps({**STORE, "prepare": "--account --others"})
        fails = TOOL.format(words=words) + "sys.exit(ap.parse_args().cmd == 'prepare')"
        for what, tool in {
            "the step fails": fails,
            "the tool does not start": "import not_there_at_all",
            "the tool cannot be read as Python": "def (",
        }.items():
            with self.subTest(what):
                done = self.steps(tool)
                self.assertEqual(done.returncode, 1)
                self.assertNotIn("log:", done.stdout)
                self.assertNotIn("step: build", done.stdout)

    def test_one_account_is_never_passed_over(self) -> None:
        words = json.dumps(RELEASED["0.5.0"]["frostline_store.py"])
        done = self.steps(TOOL.format(words=words), one_account="1")
        self.assertEqual(done.returncode, 1)
        self.assertNotIn("step: build", done.stdout)


if __name__ == "__main__":
    unittest.main()
