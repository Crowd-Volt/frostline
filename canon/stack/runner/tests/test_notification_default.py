"""The first notification settings of an app that never asked (runtime/arm-display/notification_settings.m, defaultSectionForID).

Apple's own default data provider makes them. Its initializer has one argument more on iOS 27, and the call goes through
objc_msgSend with a cast, so no compiler checks the number. Where neither initializer exists, BulletinBoard's general default is
taken: it says "authorized", so an app's question was answered yes and no sheet came (seen on 27.2 and 27.3).
"""

import os
import plistlib
import re
import unittest
from pathlib import Path

SOURCE = (
    Path(__file__).resolve().parents[4] / "runtime/arm-display/notification_settings.m"
)


@unittest.skipUnless(SOURCE.is_file(), "runtime sources are outside this copy")
class NotificationDefaultTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        text = SOURCE.read_text()
        start = text.index("- (id)defaultSectionForID:(NSString *)sectionID {")
        cls.body = text[start : text.index("\n}\n", start)]

    def test_each_initializer_gets_as_many_arguments_as_it_names(self) -> None:
        names = dict(
            re.findall(
                r'SEL (init\w*) = sel_registerName\("(initWith[^"]+)"\);', self.body
            )
        )
        self.assertEqual(
            {k: v.count(":") for k, v in names.items()}, {"init": 10, "init27": 11}
        )
        self.assertEqual(names["init27"].replace("pipelineAdapter:", ""), names["init"])
        calls = re.findall(
            r"\(\(id \(\*\)\(id, SEL((?:, id)+)\)\)objc_msgSend\)\(\[dpClass alloc\], (init\w*)((?:, \w+)+)\)",
            self.body,
        )
        self.assertEqual([name for _, name, _ in calls], ["init", "init27"])
        for cast, name, given in calls:
            arguments = given.split(", ")[1:]
            self.assertEqual(
                (cast.count("id"), len(arguments)), (names[name].count(":"),) * 2, name
            )
            self.assertEqual((arguments[0], arguments[-1]), ("desc", "q"), name)
            self.assertIn(
                f"if ([dpClass instancesRespondToSelector:{name}])", self.body
            )

    def test_the_general_default_never_says_authorized(self) -> None:
        fallback = self.body[
            self.body.index("if (!info) {") : self.body.index("if (!info) return nil;")
        ]
        self.assertIn('"defaultSectionInfoForType:"', fallback)
        self.assertRegex(
            fallback, r'sel_registerName\("setAuthorizationStatus:"\), 0\)'
        )
        self.assertEqual(self.body.count('"defaultSectionInfoForType:"'), 1)


@unittest.skipUnless(SOURCE.is_file(), "runtime sources are outside this copy")
class WhoIsAskedTest(unittest.TestCase):
    """A program of iOS that asks nobody on a Mac puts no question in front of an app here either."""

    def test_the_rule_is_asked_before_the_question_is_shown(self) -> None:
        text = SOURCE.read_text()
        start = text.index("- (void)requestAuthorizationWithOptions:")
        body = text[start : text.index("\n}\n", start)]
        rule = body.index("if (ns_asks_nobody(bid)) {")
        self.assertIn(
            "[self record:YES options:options bundle:bid then:completion]; return; }",
            body[rule : body.index("\n", rule)],
        )
        self.assertLess(body.index("if (status != 0"), rule)
        self.assertLess(rule, body.index("PERMISSION_ALERT_ALLOW"))

    def test_the_runtime_names_the_programs_in_the_files_that_are_read(self) -> None:
        store = Path(os.environ.get("FROSTLINE_STORE", "/var/lib/frostline-store"))
        roots = sorted(store.glob("cache/runtimes/ios-26.5-*/RuntimeRoot"))
        if not roots:
            self.skipTest("no iOS 26.5 runtime here")
        rule = SOURCE.read_text().split("static BOOL ns_asks_nobody(", 1)[1]
        file = re.search(r'@"(/System/Library/[^"]+)"', rule).group(1)
        key = re.findall(r'says\[@"(\w+)"\]', rule)[0]
        for name, quiet in (("PassbookUIService", True), ("Passbook", None)):
            words = plistlib.loads(
                Path(f"{roots[0]}{file.replace('%@', f'com.apple.{name}')}").read_bytes()
            )
            self.assertIs(words["UNUserNotificationCenter"].get(key), quiet, name)


if __name__ == "__main__":
    unittest.main()
