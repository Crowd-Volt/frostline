"""An app behind the home screen comes back when it is opened again (XCUIApplication.activate after XCUIDevice.press(.home))"""

import unittest

from test_system_sheets import RUNTIME, function, run_c

PROGRAM = r"""
#include <errno.h>
#include <stdatomic.h>
#include <stdio.h>
#define ARM_FRONTBOARD_PROVIDER 1
#define RTLD_DEFAULT ((void *)0)
typedef int (*cv_rb_set_foreground_fn)(long,int);
static _Atomic long scene_foreground_pid=7,uis_actual_child=7,host_home_pid;
static void *_Atomic scene_foreground_owner; static void *frontboard_provider_owner=&scene_foreground_pid;
static int refused; static int cv_provider_bridge_set_foreground(void *f,int on,const char *w){ (void)f; printf("%%s%%d ",w,on); return refused; }
static void *dlsym(void *h,const char *n){ (void)h;(void)n; return NULL; }
%s
%s
#define OPEN(pid) do { linux_display_host_return(pid,"open"); printf("| "); } while (0)
int main(void) { if(!freopen("/dev/null","w",stderr))return 1;
 OPEN(7);                                    /* in front: nothing */
 linux_display_host_home(0,"home"); OPEN(0); OPEN(8); /* another program, or none: nothing */
 OPEN(7); OPEN(7);                           /* it comes back, once */
 linux_display_host_home(0,"home"); linux_display_host_home(1,"cli"); OPEN(7); /* `device foreground` brought it back */
 refused=EAGAIN; linux_display_host_home(0,"home"); OPEN(7); /* it never went */
 return 0; }
"""


class ReturnFromHome(unittest.TestCase):
    def test_only_the_app_that_went_and_only_once(self) -> None:
        display = (RUNTIME / "arm-display/display.c").read_text()
        home = function(
            display, "int linux_display_host_home(int foreground,const char *why) {"
        ).replace(
            "if(!foreground&&!se&&cv_system_sheet_leave)cv_system_sheet_leave();", ""
        )
        back = function(
            display, "int linux_display_host_return(long pid,const char *why) {"
        )
        self.assertEqual(
            run_c(PROGRAM % (home, back)).split("|"),
            ["", " home0 ", " ", " open1 ", " ", " home0 cli1 ", " home0 ", " "],
        )

    def test_the_open_request_asks_for_it_before_a_url_goes_to_the_app(self) -> None:
        text = (RUNTIME / "arm-uis-initialization/listener.m").read_text()
        back = text.index('linux_display_host_return(vpid, "open-application")')
        self.assertLess(back, text.index("self.deliverToJob(vpid, url)"))


if __name__ == "__main__":
    unittest.main()
