"""iOS's calendar service is started for an app that declares the calendar, before the app asks (runtime/linux-ui-observer/early_calendar.h).

The service needs 0.65 s from its first message to its first answer, and an app that asks while its script is loaded stands still that long. The first
test compiles the header as it is against stand-ins for CoreFoundation and the kernel; the second reads where the app calls it."""

import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

RUNTIME = Path(__file__).resolve().parents[4] / "runtime"
HEADER = RUNTIME / "linux-ui-observer/early_calendar.h"
OBSERVER = (RUNTIME / "app-runner/ui_observer.m").read_text()
CC = shutil.which("cc")

CORE_FOUNDATION = """
#include <string.h>
typedef const char *CFStringRef; typedef const char **CFDictionaryRef;
#define CFSTR(s) (s)
static const void *CFDictionaryGetValue(CFDictionaryRef d, CFStringRef k) { for (; *d; d++) if (!strcmp(*d, k)) return *d; return 0; }
"""
MACH = """
#include <stdint.h>
typedef uint32_t mach_port_t; typedef int kern_return_t;
typedef struct { uint32_t msgh_bits, msgh_size; mach_port_t msgh_remote_port, msgh_local_port, msgh_voucher_port; int msgh_id; } mach_msg_header_t;
#define MACH_PORT_NULL 0
#define MACH_MSG_TYPE_MOVE_SEND 17
#define MACH_MSGH_BITS(remote, local) ((remote) | ((local) << 8))
#define MACH_SEND_MSG 1
#define MACH_SEND_TIMEOUT 0x10
extern mach_port_t bootstrap_port;
mach_port_t mach_task_self(void);
kern_return_t mach_port_deallocate(mach_port_t, mach_port_t);
kern_return_t mach_msg(mach_msg_header_t *, int, uint32_t, uint32_t, mach_port_t, uint32_t, mach_port_t);
"""
PROGRAM = r"""
#include "early_calendar.h"
mach_port_t bootstrap_port = 7;
static int absent, full, given_back;
mach_port_t mach_task_self(void) { return 1; }
kern_return_t mach_port_deallocate(mach_port_t t, mach_port_t p) { given_back += t == 1 && p == 77; return 0; }
kern_return_t bootstrap_look_up(mach_port_t b, const char *name, mach_port_t *out) {
    printf("  asks %u for %s\n", b, name); if (absent) return 1102; *out = 77; return 0;
}
kern_return_t mach_msg(mach_msg_header_t *m, int o, uint32_t s, uint32_t r, mach_port_t from, uint32_t ms, mach_port_t tell) {
    printf("  sends to %u bits %u whole %d options %#x waits %u\n", m->msgh_remote_port, m->msgh_bits, s == sizeof(*m) && m->msgh_size == s && !r && !from && !tell, o, ms);
    return full ? 0x10000004 : 0;
}
static void app(const char *what, const char **info) { printf("%s\n", what); fl_early_calendar(info); }
int main(void) {
    setvbuf(stdout, 0, _IONBF, 0); dup2(1, 2);
    app("nothing readable", 0);
    app("no calendar", (const char *[]){"CFBundleIdentifier", "NSRemindersUsageDescription", 0});
    app("calendar", (const char *[]){"CFBundleIdentifier", "NSCalendarsUsageDescription", 0});
    app("full access", (const char *[]){"NSCalendarsFullAccessUsageDescription", 0});
    app("write only", (const char *[]){"NSCalendarsWriteOnlyAccessUsageDescription", 0});
    absent = 1; app("a phone without the service", (const char *[]){"NSCalendarsUsageDescription", 0});
    absent = 0; full = 1; app("a full queue", (const char *[]){"NSCalendarsUsageDescription", 0});
    printf("given back %d\n", given_back);
    return 0;
}
"""
ASKS = "  asks 7 for com.apple.calaccessd\n"
SENDS = "  sends to 77 bits 17 whole 1 options 0x11 waits 0\n"
SAYS = "linux-ui-observer early-calendar kr=%s\n"


class EarlyCalendar(unittest.TestCase):
    @unittest.skipUnless(CC, "needs a C compiler")
    def test_only_an_app_that_declares_it_starts_the_service(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            top = Path(folder)
            for name, text in (("CoreFoundation/CoreFoundation.h", CORE_FOUNDATION), ("mach/mach.h", MACH), ("run.c", "#include <unistd.h>\n" + PROGRAM)):
                (top / name).parent.mkdir(exist_ok=True)
                (top / name).write_text(text)
            shutil.copy(HEADER, top)
            subprocess.run([str(CC), "-Wall", "-Werror", "-I", folder, "-o", str(top / "run"), str(top / "run.c")], check=True)
            said = subprocess.run([str(top / "run")], capture_output=True, text=True, check=True).stdout
        started = ASKS + SENDS + SAYS % "0"
        self.assertEqual(
            said,
            "nothing readable\nno calendar\ncalendar\n" + started + "full access\n" + started + "write only\n" + started
            + "a phone without the service\n" + ASKS + SAYS % "0x44e" + "a full queue\n" + ASKS + SENDS + SAYS % "0x10000004" + "given back 1\n",
        )

    def test_the_app_sends_it_before_its_own_code_runs(self) -> None:
        call = "fl_early_calendar(CFBundleGetInfoDictionary(CFBundleGetMainBundle()));"
        self.assertEqual(OBSERVER.count(call), 1)
        self.assertRegex(OBSERVER, r'fl_milestone\("observer-installed", NULL\);\n\s*' + re.escape(call))


if __name__ == "__main__":
    unittest.main()
