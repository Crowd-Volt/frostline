"""`device profile`, `device memory` and `device background-task`: what looks at the app from inside, or runs a part of it, when it is asked
(runtime/linux-ui-observer/cpu_profile.m, app_memory.m, background_tasks.m).

1. Reach: no socket, nothing written, no log; app_memory.m opens two lists of its own process, which Linux keeps, and nothing else.
2. Nobody asked: neither has a constructor, and only their command starts a thread or hooks the allocator.
3. While the app's threads stand still there is no allocation, no lock and no Objective-C: a stopped thread may hold any of them.
4. Wiring: run.py builds both into the observer; text_input.m sends them their commands off the main thread.
On a machine with Frostline: runtime/profile-try and runtime/memory-try, apps with known work and known losses."""

import re
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[4]
OBSERVER = REPO / 'runtime' / 'linux-ui-observer'
PROFILE, MEMORY, TASKS = ((OBSERVER / name).read_text() for name in ('cpu_profile.m', 'app_memory.m', 'background_tasks.m'))
LINE, VALUE = ((OBSERVER / name).read_text() for name in ('line_look.m', 'swift_value.m'))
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
        for source in (PROFILE, MEMORY):
            for call in (r'socket\(', r'connect\(', r'fopen\(', 'writeToFile', 'writeToURL', 'NSLog', r'f?printf\(', 'os_log', r'\bp?write\('):
                self.assertNotRegex(source, r'\b' + call, call)

    def test_memory_opens_two_lists_of_its_own_process(self):
        self.assertEqual(sorted(re.findall(r'\bopen\("([^"]*)", ([^)]*)\)', MEMORY)),
                         [(f'/Volumes/SystemRoot/proc/self/{name}', 'O_RDONLY | O_CLOEXEC') for name in ('maps', 'pagemap')])

    def test_nobody_asked(self):
        for source in (PROFILE, MEMORY):
            self.assertNotIn('constructor', source)
            self.assertNotRegex(source, r'\+\s*\(void\)\s*load\b')
        self.assertEqual(PROFILE.count('pthread_create('), 1)
        self.assertIn('pthread_create(', body(PROFILE, 'fl_profile_command'))
        self.assertIn('*hook = logger', body(MEMORY, 'startNoting'))
        self.assertEqual(MEMORY.count('startNoting()'), 1)
        self.assertIn('startNoting()', body(MEMORY, 'fl_memory_command'))


class BackgroundTasks(unittest.TestCase):
    def test_apples_scheduler_stays_as_it_is(self):
        """The app is refused a background task as in Apple's simulator: no method of Apple's is replaced, and one that is missing is added only for a run."""
        self.assertNotRegex(TASKS, r'method_(?:setImplementation|exchangeImplementations)|class_replaceMethod|constructor|\+\s*\(void\)\s*load\b')
        self.assertEqual(TASKS.count('class_addMethod('), 1)
        self.assertIn('class_addMethod(', body(TASKS, 'run'))
        for call in (r'socket\(', r'open\(', 'writeToFile', 'NSLog', r'printf\(', 'os_log'):
            self.assertNotRegex(TASKS, r'\b' + call, call)


class WhileTheThreadsStand(unittest.TestCase):
    def test_the_profiler_stops_a_thread_without_an_allocation(self):
        look = body(PROFILE, 'look_at')
        stands = look[look.index('thread_suspend') : look.index('thread_resume')]
        self.assertNotRegex(stands, ALLOCATES)
        self.assertNotRegex(stands.split('\n', 1)[1], r'\breturn\b')      # every way out lets the thread go

    def test_memory_follows_without_an_allocation(self):
        for name in ('record', 'sortBlocks', 'indexBlocks', 'blockAt', 'readWeak', 'follow', 'openOwners', 'goOwners', 'packed', 'fromWritten', 'fromMemory',
                     'findKept', 'fromWork', 'fromLinux', 'readRegions', 'fromPart', 'fromBetween', 'letGo', 'guard'):
            self.assertNotRegex(body(MEMORY, name), ALLOCATES, name)
        look = body(MEMORY, 'look')
        stands = look[look.index('thread_suspend') : look.index('letGo();\n    r.standMs')]
        self.assertNotRegex(stands, ALLOCATES)

    def test_all_stand_before_anything_is_read(self):
        look = body(MEMORY, 'look')
        stop = look[look.index('for (BOOL born') : look.index('r.threads = nt')]
        self.assertIn('task_threads(', stop)      # asked again after each stop: a thread that still ran may have made another
        self.assertIn('born = YES', stop)
        self.assertLess(look.index('readRegions()'), look.index('leaveClosed()'))      # memory that the app closed is known before a block is read
        self.assertLess(look.index('leaveClosed()'), look.index('blocks[i].at & objc_debug_isa_class_mask'))
        self.assertIn('HANDS_OFF_MS', body(MEMORY, 'guard'))      # who reads sees that it is over before the others go on

    def test_the_allocators_locks_are_given_back_before_the_long_part(self):
        look = body(MEMORY, 'look')
        self.assertLess(look.index('force_lock(q)'), look.index('thread_suspend'))      # a stopped thread would keep them
        self.assertLess(look.index('enumerator(mach_task_self()'), look.index('force_unlock(q)'))
        self.assertLess(look.index('force_unlock(q)'), look.index('follow()'))

    def test_the_app_goes_on_whatever_becomes_of_the_look(self):
        guard = body(MEMORY, 'guard')
        self.assertIn('LONGEST_MS', guard)
        self.assertIn('letGo()', guard)

    def test_the_time_is_linuxs_own(self):
        """`frame freeze` holds the app's clock and its sleeps: a guard that waits by them would never let the app go."""
        for source in (PROFILE, MEMORY):
            self.assertNotRegex(source, r'\b(?:u|nano)sleep\(|\bclock_gettime|\bgettimeofday|\bmach_\w*_time\(|\bsleep\(|CFAbsoluteTime|NSDate')
            self.assertIn('#include "linux_time.h"', source)

    def test_a_large_block_is_left_when_the_time_is_over(self):
        """Once the guard lets the app go it may give back what is being read; one block can take longer than HANDS_OFF_MS."""
        for name in ('readWeak', 'follow', 'from', 'openOwners', 'goOwners', 'packed', 'look'):
            self.assertRegex(body(MEMORY, name), r'\bover(?:At|Now)\(', name)

    def test_a_stop_without_rounds_does_not_stop_the_app(self):
        command = body(MEMORY, 'fl_memory_command')
        self.assertLess(command.index('if (o[@"rounds"] && !rounds)'), command.index('answer('))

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


class ALineOfTheSource(unittest.TestCase):
    """`device at`: the app goes on as if nobody had looked"""

    def test_no_signal_takes_part(self):
        """each pass wrote `native-fault signal=5`, and autopsy called it the app's crash; a crash reporter started between two looks could call ours"""
        self.assertNotRegex(LINE, r'\bsigaction\b|\bSIG[A-Z]+\b|__builtin_trap|ucontext')

    def test_nothing_of_the_app_is_asked(self):
        """a `description` that took the lock held at that line hung the app for good, and one that read a value half changed ended it"""
        for source in (LINE, VALUE):
            code = re.sub(r'/\*.*?\*/|//[^\n]*', '', source, flags=re.DOTALL)
            self.assertNotRegex(code, r'ss4dump|_dump|dumpSnapshot|[dD]ebugDescription|customMirror|\bdescription\b')

    def test_the_branch_stays_while_others_read(self):
        """with four threads one pass was counted three times: while one read, another's step put the instruction back"""
        passed = body(LINE, 'fl_line_passed')
        self.assertNotIn('put(', passed)
        self.assertNotIn('takeOut(', passed)
        self.assertIn('taken += take;', passed)

    def test_every_read_asks_the_kernel_first(self):
        """a variable before its first value holds any number"""
        self.assertIn('vm_read_overwrite(', body(LINE, 'get'))
        self.assertIn('vm_read_overwrite(', body(VALUE, 'get'))

    def test_an_object_is_known_before_it_is_asked(self):
        """Foundation reads plainly. An object that was given back, or a number that only looks like one, ended the app"""
        asked = body(VALUE, 'foundations')
        for check in ('isClassHere(class)', 'malloc_size(', '__NSUnrecognizedTaggedPointer'):
            self.assertLess(asked.index(check), asked.index('CFGetTypeID('), check)

    def test_another_build_is_refused_before_anything_is_changed(self):
        arm = body(LINE, 'arm')
        self.assertLess(arm.index('return named ? @"other-build" : @"no-function"'), arm.index('stubAt('))
        self.assertLess(arm.index('offset / 4 >= [p[@"code"][@"words"]'), arm.index('stubAt('))
        self.assertIn('sameCode(', body(LINE, 'functionOf'))


class Wiring(unittest.TestCase):
    def test_a_truth_value_is_sent_as_one(self):
        """a comparison is an int in C, and the core refused the whole answer for the 0 that came out (the first try on a phone)"""
        for source in (PROFILE, MEMORY, LINE):
            self.assertNotRegex(source, r'@\([^@;?]*(?:[<>]=?|==|!=|&&|\|\|)[^@;?]*\)[,}]')

    def test_built_and_called(self):
        off_the_main_thread = next(line for line in TEXT_INPUT.splitlines() if 'hasPrefix:@"net-"] ||' in line)
        for name, command, prefix in (('cpu_profile.m', 'fl_profile_command', 'profile-'), ('app_memory.m', 'fl_memory_command', 'memory-'),
                                      ('background_tasks.m', 'fl_background_command', 'task-'), ('web_page.m', 'fl_web_command', 'web-'),
                                      ('haptics.m', 'fl_haptics_command', 'haptics-'), ('line_look.m', 'fl_line_command', 'line-')):
            self.assertEqual(RUN.count(f"'{name}')"), 1)
            self.assertIn(f'{command}(verb, argument, result)', TEXT_INPUT)
            self.assertIn(f'[verb hasPrefix:@"{prefix}"]', off_the_main_thread)


if __name__ == '__main__':
    unittest.main()
