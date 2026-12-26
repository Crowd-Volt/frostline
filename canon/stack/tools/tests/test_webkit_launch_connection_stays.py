"""WebKit's page process closes the connection it was started over as soon as it is set up, and the app sends the address of the
network process over that same connection, for which the page's main thread waits up to five seconds. Sent just before or after the
close, the message was lost or came over a connection that nobody could take: a page that began five seconds late. So the web part
keeps that one connection open. The rule is cut out of the source and run; the rest reads where it is put in. The page's time itself
is measured on a device."""

import subprocess
import tempfile
import unittest
from pathlib import Path

BRIDGE = (
    Path(__file__).resolve().parents[4] / "runtime/linux-webkit-bridge/webkit_bridge.m"
)
FAKES = r"""
#include <stdio.h>
#include <stddef.h>
typedef int *xpc_connection_t;
#define __bridge
#define WKB_LOG(...) ((void)0)
static int closed[3];
static void xpc_connection_cancel(xpc_connection_t c) { if (c) closed[*c]++; else puts("nothing closed"); }
"""
RUN = r"""
int main(void) {
    int one = 1, two = 2;
    wkb_xpc_connection_cancel(NULL);      /* before any connection is there */
    wkb_xpc_connection_cancel(&two);
    wkb_launch_peer = &one;
    wkb_xpc_connection_cancel(&one);
    wkb_xpc_connection_cancel(&two);
    printf("%d %d\n", closed[1], closed[2]);
    return 0;
}
"""


def part(text: str, start: str, end: str) -> str:
    i = text.index(start)
    return text[i : text.index(end, i) + len(end)]


class WebkitLaunchConnectionStaysTest(unittest.TestCase):
    def setUp(self) -> None:
        self.text = BRIDGE.read_text()

    def test_only_the_connection_the_process_was_started_over_stays_open(self) -> None:
        rule = part(self.text, "static xpc_connection_t wkb_launch_peer;", "\n}\n")
        with tempfile.TemporaryDirectory() as tmp:
            source, program = Path(tmp) / "t.c", Path(tmp) / "t"
            source.write_text(FAKES + rule + RUN)
            subprocess.run(
                ["cc", "-Wall", "-Werror", "-o", program, source], check=True
            )
            said = subprocess.run([program], check=True, capture_output=True, text=True)
        self.assertEqual(said.stdout, "nothing closed\n0 2\n")

    def test_it_is_the_first_one_and_known_before_webkit_has_it(self) -> None:
        serve = part(
            self.text,
            "static int wkb_helper_serve(const char *service, const char *via) {",
            "\n}\n",
        )
        self.assertIn(
            "if (!wkb_launch_peer) wkb_launch_peer = (xpc_connection_t)peer;\n            handler(peer);",
            serve,
        )
        self.assertEqual(self.text.count("wkb_launch_peer = "), 1)
        # the page closes it on its main thread, so it is taken there too
        self.assertIn("create_mach_service(service, dispatch_get_main_queue(), ", serve)

    def test_webkit_in_a_helper_gets_it_and_the_app_does_not(self) -> None:
        rebind = part(self.text, "static void wkb_rebind_cancel(void) {", "\n}\n")
        self.assertIn(
            'wkb_rebind("/WebKit.framework/WebKit", (const void *)dlsym(RTLD_DEFAULT, "xpc_connection_cancel"), '
            "(const void *)&wkb_xpc_connection_cancel)",
            rebind,
        )
        start = part(
            self.text,
            "__attribute__((constructor)) static void wkb_init(void) {",
            "\n}\n",
        )
        helper = part(start, 'if (getenv("FROSTLINE_WK_SERVICE")) {', "return;")
        self.assertIn("wkb_rebind_cancel();", helper)
        self.assertEqual(self.text.count("wkb_rebind_cancel();"), 1)


if __name__ == "__main__":
    unittest.main()
