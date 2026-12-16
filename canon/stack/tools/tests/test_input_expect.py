"""REVIEW-1764: `swipe` and `key` are Go and keep --expect-* (judged in Go: service/verbs/observe/around.go). Code Mode's typed
`expect` on d.key and a drag is Go too (codemode/run core_verbs_linux_test.go, codemode/runverbs ported_test.go). What is
Python here: the help that must not list what the two verbs refuse."""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from test_expect import fl


class RefusedFlagsAreNotAdvertised(unittest.TestCase):
    """REVIEW-1764 S2: help and help --json do not list what swipe and key refuse."""

    REFUSED = {
        "--only",
        "--verify-settle",
        "--surprise-key",
        "--surprise-config",
        "--keep-target",
    }

    def test_help_and_help_json_list_expect_but_none_of_the_refused(self) -> None:
        import frostline_cliux as CU

        parser = fl.parser()
        for verb in ("swipe", "key"):
            listed = {
                flag
                for v in CU.help_json(parser, only=verb)["verbs"]
                for a in v["args"]
                for flag in a.get("flags", ())
            }
            text = CU.public_verbs(parser)[verb].format_help()
            self.assertEqual(listed & self.REFUSED, set(), verb)
            self.assertEqual({f for f in self.REFUSED if f in text}, set(), verb)
            self.assertLessEqual({"--expect-visible", "--expect-timeout"}, listed, verb)
            self.assertEqual(
                {
                    "--expect-change",
                    "--expect-gone",
                    "--expect-navigated",
                    "--expect-contains",
                }
                & listed,
                set(),
                verb,
            )
        listed = {
            flag
            for v in CU.help_json(parser, only="tap")["verbs"]
            for a in v["args"]
            for flag in a.get("flags", ())
        }
        self.assertLessEqual(
            {"--only", "--step", "--strict"}, listed
        )  # tap still takes them


if __name__ == "__main__":
    unittest.main()
