"""A notification added again under the same identifier takes the place of the one before (runtime/arm-display/notification_settings.m).

Each added request has a timer of its own, and a timer whose request is no longer the one that waits must do nothing. The question
was asked by value, so an equal request, as an app adds at every start for its daily reminder, answered for all the older timers: a
repeating notification came once per add, and one that comes once came at the time of the first add. No Objective-C compiler runs
here, so this reads the source; the behaviour needs a device.
"""

import re
import unittest
from pathlib import Path

SOURCE = (
    Path(__file__).resolve().parents[4] / "runtime/arm-display/notification_settings.m"
)


@unittest.skipUnless(SOURCE.is_file(), "runtime sources are outside this copy")
class NotificationSameIdTest(unittest.TestCase):
    def method(self, head: str) -> str:
        text = SOURCE.read_text()
        start = text.index(head)
        body = text[start : text.index("\n}\n", start)]
        return re.sub(r"/\*.*?\*/", "", body, flags=re.S)

    def test_a_timer_asks_for_its_own_request_before_anything_else(self) -> None:
        body = self.method("- (void)schedule:(id)req bundle:(NSString *)bid {")
        fires = body[body.index("dispatch_source_set_event_handler(") :]
        gate = "if ([list indexOfObjectIdenticalTo:req] == NSNotFound) return;"
        self.assertEqual(fires.count(gate), 1)
        for step in ("removeObject", "deliver:req", "schedule:req"):
            self.assertLess(fires.index(gate), fires.index(step), step)
        self.assertNotIn("containsObject:", body)
        self.assertNotIn("removeObject:", body)

    def test_a_notification_comes_on_time(self) -> None:
        """dispatch_after lets a timer come a tenth of its wait late: 63.5 s for 60, up to a minute for a daily reminder"""
        body = self.method("- (void)schedule:(id)req bundle:(NSString *)bid {")
        self.assertNotIn("dispatch_after(", body)
        self.assertRegex(
            body,
            r"dispatch_source_create\(DISPATCH_SOURCE_TYPE_TIMER, 0, DISPATCH_TIMER_STRICT, _q\);\s+"
            r"dispatch_source_set_timer\(timer, .*, DISPATCH_TIME_FOREVER, 50 \* NSEC_PER_MSEC\);",
        )
        handler = body[body.index("dispatch_source_set_event_handler(") :]
        self.assertLess(
            handler.index("dispatch_source_cancel(timer);"), handler.index("return;")
        )
        self.assertIn("});\n    dispatch_resume(timer);", handler)

    def test_a_delivered_notification_replaces_the_one_with_its_identifier(
        self,
    ) -> None:
        body = self.method("- (NSString *)deliver:(id)req bundle:(NSString *)bid")
        gone = re.search(
            r'for \(id n in \[d copy\]\) if \(\[ns_send0\(ns_send0\(n, "request"\), "identifier"\) isEqual:ident\]\) '
            r"\[d removeObjectIdenticalTo:n\];",
            body,
        )
        self.assertIsNotNone(gone, "the older entry stays in the list")
        self.assertLess(gone.start(), body.index("[d addObject:note];"))
        self.assertIn('id ident = ns_send0(req, "identifier");', body[: gone.start()])


if __name__ == "__main__":
    unittest.main()
