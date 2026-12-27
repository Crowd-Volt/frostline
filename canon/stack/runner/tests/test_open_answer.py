"""The answer to "open this app" names a process that the caller can see too (listener.m arm_open_process_handle).

A job has its number as soon as it is started, and the process a task name only when its program has begun. FrontBoardServices asks the
handle in the caller whether it is valid; without the name it is not, and a UI test was told "The process did launch, but has since
exited or crashed" about an app that was starting. The wait is cut out of the listener and compiled, with a process that begins when
the test says so."""
import ctypes
import subprocess
import tempfile
import unittest
from pathlib import Path

LISTENER = Path(__file__).resolve().parents[4] / 'runtime/arm-uis-initialization/listener.m'
SHIM = '''#include <stdint.h>
#include <stdio.h>
#include <sys/types.h>
typedef void *id;
static int now_ms, begins_ms, ends_ms, handles;
static int kill(pid_t p, int s) { (void)p; (void)s; return now_ms >= ends_ms ? -1 : 0; }
static void usleep(unsigned us) { now_ms += (int)(us / 1000); }
/* a handle keeps what was known when it was made: the caller asks that one */
static id arm_open_handle(pid_t p) { handles++; return p > 0 ? (id)(intptr_t)(now_ms >= begins_ms && now_ms < ends_ms ? 2 : 1) : 0; }
static int arm_open_handle_valid(id h) { return (intptr_t)h == 2; }
'''
CALL = '''
/* 2: a handle the caller finds valid, 1: one it does not, 0: none */
int answer(int pid, int begins, int ends, int wait_ms, int *took) {
    now_ms = 0; handles = 0; begins_ms = begins; ends_ms = ends;
    int h = (int)(intptr_t)arm_open_process_handle(pid, wait_ms);
    *took = now_ms;
    return h;
}
int made(void) { return handles; }
'''
NEVER = 10 ** 6


class OpenAnswerTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.text = LISTENER.read_text()
        start = cls.text.index('enum { ARM_OPEN_STEP_MS')
        tmp = tempfile.TemporaryDirectory(prefix='open-answer-')
        cls.addClassCleanup(tmp.cleanup)
        (Path(tmp.name) / 't.c').write_text(SHIM + cls.text[start:cls.text.index('\n}\n', start) + 3] + CALL)
        lib = f'{tmp.name}/t.so'
        subprocess.run(['cc', '-O1', '-Wall', '-Wextra', '-Werror', '-shared', '-fPIC', '-o', lib, f'{tmp.name}/t.c'], check=True, capture_output=True, text=True)
        cls.c = ctypes.CDLL(lib)

    def answer(self, pid, begins, ends=NEVER, wait_ms=5000):
        took = ctypes.c_int()
        return self.c.answer(pid, begins, ends, wait_ms, ctypes.byref(took)), took.value

    def test_an_app_that_has_begun_is_answered_at_once(self):
        self.assertEqual(self.answer(7, 0), (2, 0))
        self.assertEqual(self.c.made(), 1)

    def test_an_app_that_begins_late_is_waited_for(self):
        for late in 5, 300, 2000:   # the moment of the fault: the number is there, the program is not
            kind, took = self.answer(7, late)
            self.assertEqual(kind, 2, late)
            self.assertTrue(late <= took <= late + 10, (late, took))

    def test_an_app_that_ended_is_told_at_once(self):
        kind, took = self.answer(7, NEVER, ends=40)
        self.assertEqual(kind, 1)   # and the caller says "has since exited or crashed", which is true
        self.assertLessEqual(took, 50)

    def test_the_wait_has_an_end(self):
        kind, took = self.answer(7, NEVER)
        self.assertEqual((kind, took), (1, 5000))
        self.assertEqual(self.answer(0, 0), (0, 0))   # no process at all

    def test_a_handle_without_a_task_name_is_not_valid(self):
        body = self.text[self.text.index('static int arm_open_handle_valid('):self.text.index('enum { ARM_OPEN_STEP_MS')]
        self.assertIn('id name=[handle taskNameRight];', body)
        self.assertIn('return name&&(', body)
        self.assertNotIn('isValid', body)   # on this side the number alone makes it valid, for the caller it does not (MEASURED)

    def test_both_ways_to_open_a_job_answer_with_it(self):
        self.assertEqual(self.text.count('id vproc=arm_open_process_handle((pid_t)vpid,5000);'), 2)
        for done in 'if(completion)completion(vproc,nil);\n}', 'if(completion)completion(vproc,nil); return; }':
            before = self.text[:self.text.index(done)]
            self.assertLess(before.rindex('vpid<=0' if done.endswith('\n}') else 'long vpid=0;'), before.rindex('arm_open_process_handle('))


if __name__ == '__main__':
    unittest.main()
