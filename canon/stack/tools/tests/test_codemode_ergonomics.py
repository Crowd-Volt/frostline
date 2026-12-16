"""Code mode answers the way agents write (agent-checks round 2): the catalog side.

Every call is described and declared in fl.d.ts, every declared short form is one the prelude takes, every suggested call
names a documented method, and every one-string short form is declared. The guest side (refusals, short forms on the wire,
unknown names, the run's result) is Go: canon/go/codemode/run/guest_ergonomics_linux_test.go.
"""

import json
import re
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))

import frostline_code_mode as CODE  # noqa: E402

TOOLS = HERE.parent
DECLARED = (TOOLS / "fl.d.ts").read_text(encoding="utf-8")


class TypedCalls(unittest.TestCase):
    def test_every_call_is_described_and_declared(self) -> None:
        for entry in CODE.entries():
            self.assertTrue(entry["description"])
            self.assertIn(entry["signature"].split(".")[-1], DECLARED)

    def test_every_declared_short_form_is_one_the_prelude_takes(self) -> None:
        """12-11: push and privacy declared (bundle, payload) forms that type-checked and then threw at run time."""
        prelude = (TOOLS / "prelude.js").read_text(encoding="utf-8")
        table = re.search(
            r"const LEADING = Object\.freeze\(\{(.*?)\}\);", prelude, re.S
        )
        assert table is not None
        leading = {
            key.strip('"'): value
            for key, value in re.findall(r'("[\w.]+"|\w+): "(\w+)"', table.group(1))
        }
        self.assertEqual(leading.get("device.openUrl"), "url")
        # the prelude shapes these by hand (shaped, device handles, event handlers)
        own = {"tap", "swipe", "wait", "on", "when", "all"}
        for path, method in CODE.surface()["methods"].items():
            for overload in method.get("overloads") or []:
                first = overload.split(":", 1)[0].strip().rstrip("?")
                if not overload.strip() or first == "options" or path in own:
                    continue
                with self.subTest(path=path, overload=overload):
                    self.assertEqual(leading.get(path), first)
                    self.assertRegex(
                        overload, rf"^{first}: [^,]+(, options\??: \{{.*\}})?$"
                    )


class Suggestions(unittest.TestCase):
    def test_every_suggested_call_names_a_documented_method(self) -> None:
        """a suggestion must not send the script to a method that does not exist"""
        table = json.dumps(CODE.surface()["guesses"])
        documented = {entry["path"][2:] for entry in CODE.entries()}
        suggested = set(re.findall(r"\bd\.([A-Za-z]+(?:\.[A-Za-z]+)?)\(", table))
        self.assertEqual(suggested - documented, set())
        self.assertGreater(len(suggested), 15)

    def test_every_one_string_short_form_is_declared(self) -> None:
        """The DJ team, 11-29: where one required option is a string it can come first (the guest side is Go's
        TestGuestErgonomicsOneRequiredStringCanComeFirstOnEveryMethod); fl.d.ts declares that form."""
        surface = CODE.surface()
        types = surface["types"]

        def text(shape: object) -> bool:
            if isinstance(shape, list):
                return all(text(part) for part in shape)
            if not isinstance(shape, str):
                return False
            return (
                shape == "string"
                or shape.startswith('"')
                or (shape in types and text(types[shape]))
            )

        rule = {}
        for path, method in surface["methods"].items():
            if (
                "capability" in method
                or not isinstance(method["args"], dict)
                or path == "on"
            ):
                continue
            required = [key for key in method["args"] if not key.endswith("?")]
            if len(required) == 1 and text(method["args"][required[0]]):
                rule[path] = required[0]
        self.assertGreater(len(rule), 12)
        for path, key in rule.items():
            with self.subTest(declared=path):
                self.assertRegex(
                    DECLARED,
                    rf"\b{path.split('.')[-1]}\({key}: [^;\n]*(, options\??: \{{.*)?\)",
                )


if __name__ == "__main__":
    unittest.main()
