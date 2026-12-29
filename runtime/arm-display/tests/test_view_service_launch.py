"""FrontBoard's request for the process of a view service (runningboard_stub.m rb_vs_launch_answer). DisplayHost's RunningBoard answers every
process on one queue, and the search for that process held it for 4 s a request. It runs on a phone only, so this reads the source."""

import re
import unittest
from pathlib import Path

STUB = (Path(__file__).resolve().parents[1] / "runningboard_stub.m").read_text()


def body(signature):
    text = STUB[STUB.rindex(signature + "(xpc_connection_t") :]
    return text[: text.index("\n}\n")]


class ViewServiceLaunchTest(unittest.TestCase):
    def test_nothing_sleeps_on_the_queue_that_answers_everybody(self):
        code = re.sub(r"/\*.*?\*/", "", STUB, flags=re.S)
        self.assertNotRegex(code, r"\b(usleep|nanosleep|sleep)\(")

    def test_the_search_goes_on_later_and_ends(self):
        look = body("static void rb_vs_launch_answer")
        self.assertIn("if (!found && tries > 0) {", look)
        self.assertRegex(look, r"dispatch_after\(.*100 \* NSEC_PER_MSEC\), rb_queue, .*tries - 1\);")
        # one answer, and none before the search has ended
        self.assertEqual(look.count("rb_reply("), 1)
        self.assertLess(look.index("return;"), look.index("rb_reply("))

    def test_the_handler_leaves_the_answer_to_it(self):
        asked = body("static void rb_handle_message")
        asked = asked[asked.index("rb_vs_launch_answer(peer, event, ctx, bid, pid, xpcLaunch ? 0 : 40);") :]
        self.assertTrue(asked.split("\n")[1].strip() == "deferLookup = -1;")


if __name__ == "__main__":
    unittest.main()
