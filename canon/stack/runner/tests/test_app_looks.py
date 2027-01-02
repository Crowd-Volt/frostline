"""`device profile`: the piece that looks at the app's threads from inside (runtime/linux-ui-observer/cpu_profile.m).

1. Reach: no socket, nothing written, no log.
2. Nobody asked: it has no constructor, and only its command starts a thread.
3. While a thread of the app stands still there is no allocation, no lock and no Objective-C: the stopped thread may hold any of them.
4. Wiring: run.py builds it into the observer; text_input.m sends it its commands off the main thread.
On a machine with Frostline: runtime/profile-try, an app with known work."""

import re
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[4]
OBSERVER = REPO / 'runtime' / 'linux-ui-observer'
PROFILE = (OBSERVER / 'cpu_profile.m').read_text()
TEXT_INPUT = (REPO / 'runtime' / 'app-runner' / 'text_input.m').read_text()
RUN = (REPO / 'runtime' / 'app-runner' / 'run.py').read_text()
ALLOCATES = re.compile(r'\b(malloc|calloc|realloc|free|strdup|printf|NSLog|dispatch_\w+|pthread_mutex_lock|os_unfair_lock_lock)\(|@"|@\[|@\{|\[[A-Za-z_]+ [a-z]')


def body(source: str, name: str) -> str:
    """The body of the C function name."""
    start = re.search(r'\n[^\n;]*\b' + re.escape(name) + r'\([^;{]*\)\s*\{', source)
    assert start, name
    depth, i = 0, start.end() - 1
    while True:
        depth += {'{': 1, '}': -1}.get(source[i], 0)
        i += 1
        if depth == 0:
            return source[start.end() : i]


class Reach(unittest.TestCase):
    def test_nothing_leaves_the_app(self):
        for call in (r'socket\(', r'connect\(', r'fopen\(', 'writeToFile', 'writeToURL', 'NSLog', r'f?printf\(', 'os_log', r'\bp?write\('):
            self.assertNotRegex(PROFILE, r'\b' + call, call)

    def test_nobody_asked(self):
        self.assertNotIn('constructor', PROFILE)
        self.assertNotRegex(PROFILE, r'\+\s*\(void\)\s*load\b')
        self.assertEqual(PROFILE.count('pthread_create('), 1)
        self.assertIn('pthread_create(', body(PROFILE, 'fl_profile_command'))


class WhileAThreadStands(unittest.TestCase):
    def test_no_allocation_no_lock_no_objective_c(self):
        look = body(PROFILE, 'look_at')
        stands = look[look.index('thread_suspend') : look.index('thread_resume')]
        self.assertNotRegex(stands, ALLOCATES)
        self.assertNotRegex(stands.split('\n', 1)[1], r'\breturn\b')      # every way out lets the thread go


    def test_no_pointer_of_its_stack_is_followed(self):
        """A thread that ends has given its stack back while Linux still says that it runs, and a frame pointer may hold any number: to follow one would
        end the app. Linux reads for us, and says when nothing is there."""
        look = body(PROFILE, 'look_at')
        self.assertNotRegex(look, r'uint(?:ptr|64)_t \*\)\s*\(?f\b')
        self.assertEqual(look.count('read_here('), 2)
        self.assertIn('get_sp(s)', look)      # what lies below the stack pointer is no caller


class WhoNobodyCameFor(unittest.TestCase):
    def test_its_marks_leave_the_run_loop(self):
        start = body(PROFILE, 'fl_profile_command')
        self.assertLess(start.index('unmark();'), start.index('marks[0] = mark('))


class Wiring(unittest.TestCase):
    def test_a_truth_value_is_sent_as_one(self):
        """a comparison is an int in C, and the core refused the whole answer for the 0 that came out (the first try on a phone)"""
        self.assertNotRegex(PROFILE, r'@\([^@;]*(?:[<>]=?|==|!=|&&|\|\|)[^@;]*\)[,}]')

    def test_built_and_called(self):
        self.assertEqual(RUN.count("'cpu_profile.m')"), 1)
        self.assertRegex(TEXT_INPUT, r'hasPrefix:@"net-"\] \|\| \[verb hasPrefix:@"profile-"\]')
        self.assertIn('fl_profile_command(verb, argument, result)', TEXT_INPUT)


if __name__ == '__main__':
    unittest.main()
