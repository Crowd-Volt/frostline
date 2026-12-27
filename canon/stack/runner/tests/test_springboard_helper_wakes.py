"""SpringBoard's helper, through which a UI test sees a system alert, is there before the test asks (runtime/app-runner/ax_systemwide.m).

It is a demand job, and a demand job starts with the first message to its name, not with a look-up. The system-wide helper only looked the
name up, so the job never started: `springboard.buttons["Allow"]` found nothing while the alert stood on the screen, and every test that
answers a permission prompt failed at that step (MEASURED: five apps of five).

The first test compiles the helper's own fl_wake_job against a stand-in for mach_msg; the second reads that the look-up is followed by it.
"""

import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]
HELPER = (ROOT / "runtime/app-runner/ax_systemwide.m").read_text()
INJECTOR = (ROOT / "runtime/arm-iohid-transport/iohid_touch_injector.m").read_text()
CC = shutil.which("cc")

HARNESS = r"""
#include <stdint.h>
#include <stdio.h>
typedef uint32_t mach_port_t; typedef int kern_return_t;
typedef struct { uint32_t msgh_bits, msgh_size; mach_port_t msgh_remote_port, msgh_local_port, msgh_voucher_port; int msgh_id; } mach_msg_header_t;
#define MACH_PORT_NULL 0
#define MACH_MSG_TYPE_COPY_SEND 19
#define MACH_MSGH_BITS(remote, local) ((remote) | ((local) << 8))
#define MACH_SEND_MSG 1
#define MACH_RCV_MSG 2
#define MACH_SEND_TIMEOUT 0x10
static int calls, options, wait_ms, full;
static uint32_t size;
static mach_msg_header_t sent;
static int mach_msg(mach_msg_header_t *m, int o, uint32_t s, uint32_t r, mach_port_t from, uint32_t ms, mach_port_t tell) {
    (void)r; (void)from; (void)tell; calls++; options = o; size = s; wait_ms = (int)ms; sent = *m; return full ? 0x10000004 : 0;
}
@WAKE@
int main(void) {
    int first = fl_wake_job(77);
    printf("sent=%d to=%u bits=%u size=%d options=%#x wait=%d says=%d\n", calls, sent.msgh_remote_port, sent.msgh_bits, size == sizeof(sent) && sent.msgh_size == size, options, wait_ms, first);
    full = 1; printf("full=%#x calls=%d\n", fl_wake_job(77), calls);
    return 0;
}
"""


class SpringBoardHelperWakes(unittest.TestCase):
    @unittest.skipUnless(CC, "needs a C compiler")
    def test_one_message_that_waits_for_nothing(self) -> None:
        at = HELPER.index("static kern_return_t fl_wake_job(")
        wake = HELPER[at : HELPER.index("\n}\n", at) + 3]
        with tempfile.TemporaryDirectory() as folder:
            source, program = Path(folder, "wake.c"), Path(folder, "wake")
            source.write_text(HARNESS.replace("@WAKE@", wake))
            subprocess.run([str(CC), "-Wall", "-Werror", "-o", str(program), str(source)], check=True)
            said = subprocess.run([str(program)], capture_output=True, text=True, check=True).stdout
        self.assertEqual(said, "sent=1 to=77 bits=19 size=1 options=0x11 wait=0 says=0\nfull=0x10000004 calls=2\n")

    def test_the_lookup_is_followed_by_the_message(self) -> None:
        looks = [m.start() for m in re.finditer(r"bootstrap_look_up\(bootstrap_port, \"org\.frostline\.", HELPER)]
        self.assertEqual(len(looks), 1)
        after = HELPER[looks[0] : looks[0] + 300]
        self.assertRegex(after, r"kr \? 0 : fl_wake_job\(sbport\)")

    def test_a_touch_that_an_alert_had_is_confirmed(self) -> None:
        """testmanagerd waits up to 5 s after each touch for the word of whoever had it. DisplayHost has an alert's touches: it tells the helper
        at every end of one, on a button or beside it, and the helper says it as an app does (MEASURED: a tap on Allow 5.4 s without, 0.3 with)."""
        had = INJECTOR[INJECTOR.index("if(alert_contact||(active&&!synth_touching&&synth_alert_modal())){") :]
        had = had[: had.index("goto done;")]
        up = had[had.index("if(phase==2){") :]
        self.assertLess(up.index("cv_system_alert_consume("), up.index("notify_post(FL_ALERT_TOUCH_ENDED)"))
        self.assertNotRegex(had, r"if\(taken")
        at = HELPER.index("notify_register_dispatch(FL_ALERT_TOUCH_ENDED,")
        self.assertRegex(HELPER[at : at + 500], r'p_AXPushNotificationToSystemForBroadcast\(4002, .*@\{@"event": @"TouchEventsCompleted"\}\)')
        self.assertLess(at, HELPER.index("CFRunLoopRun();", at))
        for name in ("arm-iohid-transport/iohid_touch_injector.m", "app-runner/ax_systemwide.m"):
            self.assertIn('#include "../arm-display/screen_geometry.h"', (ROOT / "runtime" / name).read_text())


if __name__ == "__main__":
    unittest.main()
