"""com.apple.SafariBookmarksSyncAgent, a service that is there and does nothing (runningboard_stub.m cv_quiet_service_start). While it was
missing, Safari ended with signal 11 now and then as it started. The service runs on a phone only, so these read the source."""

import re
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parents[1]
STUB = (HERE / "runningboard_stub.m").read_text()
DISPLAY = (HERE / "display.c").read_text()
WIRE = (HERE / "bootstrap_wire.h").read_text()
BODY = STUB[STUB.index("int cv_quiet_service_start(") :]
BODY = BODY[: BODY.index("\n}\n")]


class QuietServiceTest(unittest.TestCase):
    def test_a_connection_is_kept_until_its_client_ends_it(self):
        # a connection that ends is what Safari cannot stand: nothing here may end one
        self.assertNotIn("xpc_connection_cancel", BODY)
        self.assertLess(
            BODY.index("[quiet_peers addObject:peer]"),
            BODY.index("xpc_connection_resume(peer)"),
        )
        self.assertEqual(BODY.count("removeObjectIdenticalTo:peer"), 1)
        self.assertIn(
            "if (message == XPC_ERROR_CONNECTION_INVALID) [quiet_peers removeObjectIdenticalTo:peer];",
            BODY,
        )

    def test_nothing_is_answered(self):
        # a request that is let go unanswered fails at once at the caller; an empty answer would be a claim about somebody's iCloud
        self.assertNotIn("xpc_dictionary_create_reply", BODY)
        self.assertNotIn("xpc_connection_send", BODY)

    def test_the_service_has_its_name_and_the_registry_has_room_for_all(self):
        self.assertIn("cv_quiet_service_start(uis_copy_listener_port,&qs):-1;", DISPLAY)
        self.assertIn(
            'bootstrap_registry_add("com.apple.SafariBookmarksSyncAgent",qs)', DISPLAY
        )
        names = set(re.findall(r'bootstrap_registry_add\("([^"]+)"', DISPLAY))
        self.assertLessEqual(
            len(names), int(re.search(r"#define BOOTSTRAP_REGISTRY_MAX (\d+)", WIRE)[1])
        )


if __name__ == "__main__":
    unittest.main()
