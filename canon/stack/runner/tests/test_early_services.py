"""An app that declares Health finds iOS's health service running when it asks (runtime/linux-ui-observer/early_services.h).

The service needs 0.6 s and more to its first answer, and an app that opens its next page with that answer stands still that long after a tap. The
first test compiles the header as it is against stand-ins for CoreFoundation and the kernel; the others read where it is called and heard."""

import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from test_early_calendar import CC, CORE_FOUNDATION, MACH

RUNTIME = Path(__file__).resolve().parents[4] / "runtime"
HEADER = RUNTIME / "linux-ui-observer/early_services.h"
PROGRAM = r"""
#include "early_services.h"
mach_port_t bootstrap_port = 7;
kern_return_t bootstrap_look_up(mach_port_t b, const char *name, mach_port_t *out) { (void)out; printf("  asks %u for %s\n", b, name); return 1102; }
static void app(const char *what, const char **info) { printf("%s\n", what); fl_early_services(info); }
int main(void) {
    setvbuf(stdout, 0, _IONBF, 0); dup2(1, 2);
    app("nothing readable", 0);
    app("declares others", (const char *[]){"CFBundleIdentifier", "NSCalendarsUsageDescription", "NSContactsUsageDescription", 0});
    app("health, to read", (const char *[]){"CFBundleIdentifier", "NSHealthShareUsageDescription", 0});
    app("health, to read and to write", (const char *[]){"NSHealthUpdateUsageDescription", "NSHealthShareUsageDescription", 0});
    return 0;
}
"""
TELLS = "  asks 7 for dev.frostline.declared.com.apple.healthd.server\nlinux-ui-observer early-service name=com.apple.healthd.server\n"


class EarlyServices(unittest.TestCase):
    @unittest.skipUnless(CC, "needs a C compiler")
    def test_only_an_app_that_declares_it_tells_and_once(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            top = Path(folder)
            for name, text in (("CoreFoundation/CoreFoundation.h", CORE_FOUNDATION), ("mach/mach.h", MACH), ("run.c", "#include <unistd.h>\n" + PROGRAM)):
                (top / name).parent.mkdir(exist_ok=True)
                (top / name).write_text(text)
            shutil.copy(HEADER, top)
            subprocess.run([str(CC), "-Wall", "-Werror", "-I", folder, "-o", str(top / "run"), str(top / "run.c")], check=True)
            said = subprocess.run([str(top / "run")], capture_output=True, text=True, check=True).stdout
        self.assertEqual(said, "nothing readable\ndeclares others\nhealth, to read\n" + TELLS + "health, to read and to write\n" + TELLS)

    def test_the_app_tells_it_once_its_first_picture_is_up(self) -> None:
        observer = (RUNTIME / "app-runner/ui_observer.m").read_text()
        call = "fl_early_services(CFBundleGetInfoDictionary(CFBundleGetMainBundle()));"
        self.assertEqual(observer.count(call), 1)
        self.assertRegex(observer, r'fl_milestone\("ui-ready", ax \? full : detail\.UTF8String\);\n\s*' + "fl_early_services")

    def test_the_app_of_a_ui_test_which_runs_no_observer_tells_it_too(self) -> None:
        bar, launcher = (RUNTIME / "linux-ui-observer/status_bar.m").read_text(), (RUNTIME / "arm-display/launcher.c").read_text()
        switch = "LINUX_UI_OBSERVER_EARLY_SERVICES"
        self.assertRegex(launcher, r'if\(usb&&\(denv_set\(&e,"LINUX_UI_OBSERVER_STATUS_BAR","1"\)\|\|denv_set\(&e,"%s","1"\)\)\)' % switch)
        self.assertEqual(launcher.count(switch), 1)   # nobody else gets it: the observer tells it for the app that has one
        # and an app that has the observer does not tell it twice
        self.assertIn('getenv("%s");\n    return on && !strcmp(on, "1");' % switch, bar)
        info = "CFBundleGetInfoDictionary(CFBundleGetMainBundle())"
        self.assertRegex(bar, r"if \(fsb_install\(\)\) \{\n\s*if \(fsb_alone\(\)\) fl_early_services" + re.escape(f"({info});"))
        self.assertIn(f"if (fsb_alone()) fl_early_calendar({info});", bar)

    def test_the_word_is_the_one_the_display_host_hears(self) -> None:
        launcher, display = ((RUNTIME / "arm-display" / name).read_text() for name in ("launcher.c", "display.c"))
        self.assertIn('static const char word[]="dev.frostline.declared.";', launcher)
        self.assertIn('"dev.frostline.declared.%s"', HEADER.read_text())
        heard = display.index("told=linux_display_service_declared(")
        self.assertLess(heard, display.index("linux_display_service_take_in(request.name"))
        # neither asked for in the other registry nor said to be missing
        self.assertEqual(display.count("if(error==124&&!told&&decoded&&"), 2)


if __name__ == "__main__":
    unittest.main()
