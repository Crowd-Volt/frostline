"""Which hosted job ends when DisplayHost replaces the app alone (launcher.c app_only_end_questions): tccd, which may still hold a
question of the app that is gone, and no other. The functions are compiled as they stand, with a real process as the job."""

import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

SOURCE = (Path(__file__).resolve().parents[1] / "launcher.c").read_text()
CC = shutil.which("cc") or shutil.which("clang")
PROGRAM = r"""
#include <signal.h>
#include <stdio.h>
#include <string.h>
#include <sys/wait.h>
#include <unistd.h>
#define DAEMON_DEMAND_PLACEHOLDER 2130706432L
struct daemon_spec { char tag[128]; int relaunch, terminating; unsigned long long instance; int live; };
static struct daemon_spec daemon_specs[4]; static long daemon_pids[4]; static int daemon_count;
static long gone;
int cv_system_alert_asker_gone(pid_t pid) { gone = pid; return 2; }
@@
static long job(int i, const char *tag, int relaunch, long pid) {
    if (!pid && !(pid = fork())) { pause(); _exit(0); }
    daemon_specs[i] = (struct daemon_spec){.relaunch = relaunch, .instance = 7, .live = pid < DAEMON_DEMAND_PLACEHOLDER};
    strcpy(daemon_specs[i].tag, tag); daemon_pids[i] = pid; daemon_count = i + 1; return pid;
}
static int alive(long pid) { usleep(50000); return waitpid((pid_t)pid, NULL, WNOHANG) == 0; }
int main(void) {
    long tccd = job(0, "tccd", 1, 0), other = job(1, "locationd", 1, 0);
    app_only_end_questions(3);
    printf("tccd alive %d terminating %d prompts of it dropped %d\n", alive(tccd), daemon_specs[0].terminating, gone == tccd);
    printf("another job alive %d terminating %d\n", alive(other), daemon_specs[1].terminating);
    gone = 0; job(0, "tccd", 1, DAEMON_DEMAND_PLACEHOLDER + 4); app_only_end_questions(4);
    printf("a tccd nobody asked yet: terminating %d told %ld\n", daemon_specs[0].terminating, gone);
    tccd = job(0, "tccd", 1, 0); daemon_specs[0].live = 0; app_only_end_questions(5);
    printf("a tccd that has just ended: its pid kept alive %d terminating %d told %ld\n", alive(tccd), daemon_specs[0].terminating, gone);
    kill((pid_t)tccd, SIGKILL); kill((pid_t)other, SIGKILL); return 0;
}
"""


@unittest.skipUnless(CC, "needs a C compiler")
class AppOnlyQuestions(unittest.TestCase):
    def test_tccd_ends_with_the_app_and_nothing_else_does(self) -> None:
        bodies = [
            re.search(
                rf"^static \w+ {name}\([^\n]*\{{\n.*?^\}}\n", SOURCE, re.M | re.S
            ).group(0)
            for name in ("daemon_end_to_demand", "app_only_end_questions")
        ]
        with tempfile.TemporaryDirectory() as tmp:
            program = Path(tmp) / "questions.c"
            program.write_text(PROGRAM.replace("@@", "\n".join(bodies)))
            subprocess.run(
                [CC, "-Wall", "-o", str(program.with_suffix("")), str(program)],
                check=True,
                capture_output=True,
            )
            said = subprocess.run(
                [str(program.with_suffix(""))],
                check=True,
                capture_output=True,
                text=True,
            )
        self.assertEqual(
            said.stdout.splitlines(),
            [
                "tccd alive 0 terminating 1 prompts of it dropped 1",
                "another job alive 1 terminating 0",
                "a tccd nobody asked yet: terminating 0 told 0",
                "a tccd that has just ended: its pid kept alive 1 terminating 0 told 0",
            ],
        )
        self.assertIn("app-only cycle=3 questions-ended tag=tccd", said.stderr)
        self.assertEqual(said.stderr.count("questions-ended"), 1)

    def test_the_new_app_starts_after_the_old_questions_ended(self) -> None:
        loop = SOURCE[SOURCE.index("static int app_child_wait_loop") :]
        self.assertLess(
            loop.index("app_only_end_questions(cycle);"),
            loop.index("linux_display_spawn_child("),
        )


if __name__ == "__main__":
    unittest.main()
