"""A setting typed before a command reaches Frostline only when verbs.json env_keep names it: the front cuts the caller's environment to
that list, and the core refuses a call with any other name. A name that our texts tell people to set and that the list lacks is dropped
without a word. MEASURED 2026-12-23: FROSTLINE_SW_OPACITY_PAIR=0 before `frostline up`, and the display host drew as if nobody had set it.
So each such name is in the list, or here with its reason.
Run: python3 -m unittest canon/stack/tools/tests/test_env_keep.py"""

import ast
import json
import re
import unittest
from fnmatch import fnmatchcase
from pathlib import Path

REPO = Path(__file__).resolve().parents[4]
KEEP = json.loads((REPO / "canon/stack/tools/verbs.json").read_text())["env_keep"]
RUNNER = REPO / "runtime/app-runner/run.py"
UI_TESTS = REPO / "runtime/app-runner/UI_TESTS.md"
METAL = REPO / "runtime/indium-metal/README.md"

CORE = "a setting of the core, for every call of the account: its administrator sets it on the service"
OWN = "read by the command itself, before or beside the core"
MADE = "set by Frostline, not by a person"
APP = "a variable of the app: FROSTLINE_CHILD_ENV_ goes before its name"

# Names in the texts that are not passed on, each with the reason; NAME_* is a family.
NOT_PASSED = {
    "FROSTLINE_HOME": MADE,
    "FROSTLINE_STATE": MADE,
    "FROSTLINE_NSGUARD": MADE,
    "FROSTLINE_POSTURES": MADE,
    "FROSTLINE_CACHE": "a folder: the machine's set-up chooses it",
    "FROSTLINE_MAX_DEVICES": CORE,
    "FROSTLINE_MIN_FREE_GB": CORE,
    "FROSTLINE_SHARE_BOOST": CORE,
    "FROSTLINE_VERDICTS": CORE,
    "FROSTLINE_GC_PIN": f"{OWN} (`gc`); the clean-up that a launch does has its pins in gc-pins.json",
    "FROSTLINE_SKILL_REFRESH": OWN,
    "FROSTLINE_UPDATE_WARM_S": OWN,
    "FROSTLINE_VERSION": "read by the installer",
    "FROSTLINE_RELEASE_URL": "read by the installer and by `frostline update`",
    "FROSTLINE_DIR": "read by the installer",
    "FROSTLINE_INDIUM_*": APP,
    "FROSTLINE_IRIDIUM_*": APP,
    "FROSTLINE_XCT_SWIFT_NAMES": "a variable of the test's own environment (`--env` or `.xctestrun`), read by the XCTest helper",
}


def passed(name: str) -> bool:
    return any(fnmatchcase(name, kept) for kept in KEEP)


def user_texts() -> list[Path]:
    """what a person or an agent reads to find a setting; not the protocol, the build or the release"""
    tops = [REPO / "README.md", REPO / "SKILL.md", UI_TESTS, METAL]
    return [*tops, *REPO.glob("docs/**/*.md"), *REPO.glob("canon/docs/*.md")]


def named() -> dict[str, str]:
    """{name: the first text it stands in}"""
    found: dict[str, str] = {}
    for text in user_texts():
        for name in re.findall(r"\bFROSTLINE_[A-Z0-9_]*[A-Z0-9]\b", text.read_text()):
            found.setdefault(name, str(text.relative_to(REPO)))
    return found


def rollback_switches() -> list[str]:
    """the names in the runner's table of switches (run.py ROLLBACK_SWITCHES), each of which it takes by its plain name"""
    for node in ast.parse(RUNNER.read_text()).body:
        if isinstance(node, ast.Assign) and any(
            isinstance(t, ast.Name) and t.id == "ROLLBACK_SWITCHES"
            for t in node.targets
        ):
            return [row[0] for row in ast.literal_eval(node.value)]
    return []


@unittest.skipUnless(RUNNER.is_file(), "the runner's source is not in this copy")
class EnvKeep(unittest.TestCase):
    def test_every_name_in_the_texts_is_passed_or_says_why_not(self) -> None:
        self.assertTrue(named())
        self.assertEqual(
            {
                name: text
                for name, text in named().items()
                if not passed(name)
                and not any(fnmatchcase(name, out) for out in NOT_PASSED)
            },
            {},
            "a text names a setting that the core never sees: add it to env_keep in verbs.json, or mend the text and give the reason here",
        )

    def test_the_two_lists_share_no_name_and_hold_no_old_one(self) -> None:
        texts = named()
        for out in NOT_PASSED:
            self.assertFalse(passed(out), out)
            self.assertTrue([n for n in texts if fnmatchcase(n, out)], f"{out}: gone")

    def test_every_drawing_switch_of_the_runner_is_passed(self) -> None:
        table = rollback_switches()
        self.assertIn("FROSTLINE_SW_BENT", table)
        self.assertIn("FROSTLINE_SW_OPACITY_PAIR", table)
        table += [  # the runner's own
            "FROSTLINE_ICON_SET",
            "FROSTLINE_QUESTION_ICONS",
            "FROSTLINE_HELD_CACHES",
        ]
        self.assertEqual(
            [name for name in table if not passed(name)],
            [],
            "a row of run.py's ROLLBACK_SWITCHES is dropped before a launch: add it to env_keep in verbs.json",
        )

    def test_every_name_in_the_list_is_read_somewhere(self) -> None:
        read: set[str] = set()
        for top in ("canon/stack", "canon/go", "runtime"):
            for path in (REPO / top).rglob("*"):
                if (
                    path.suffix in (".py", ".go", ".c", ".m", ".h", ".sh")
                    and "/tests/" not in path.as_posix()
                    and not path.name.endswith(("_test.go", "_gen.go"))
                    and path.is_file()
                ):
                    text = path.read_text(errors="replace")
                    read.update(re.findall(r"\bFROSTLINE_[A-Z0-9_]+", text))
        plain = [n for n in KEEP if n.startswith("FROSTLINE_") and n[-1] != "*"]
        self.assertEqual([n for n in plain if n not in read], [])

    def test_the_metal_switches_say_how_they_are_typed(self) -> None:
        self.assertIn("FROSTLINE_CHILD_ENV_FROSTLINE_INDIUM_TRACE=1", METAL.read_text())


if __name__ == "__main__":
    unittest.main()
