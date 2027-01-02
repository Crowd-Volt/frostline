"""Wiring tests for the Bluetooth LE stand-in (steal-shims, a port of x86Sim's bluetoothsim.m): runtime/linux-bluetooth/
bluetooth_sim.m, built into /bin/FrostlineBluetooth by run.py and started by DisplayHost as a demand job under bluetoothd's
com.apple.server.bluetooth.le.att.xpc when an app's CBManager looks it up.

1. Gate: Apple's own apps (a check-in named com.apple.*, or none) always read .unsupported and are not counted; the radio starts
   with no peripherals and .unsupported, as the simulator has; a runtime with no message table is not served.
2. Reach: the job opens no socket and reads no file but the core's two requests in /frames, opened without following a link,
   regular files of bounded size; it writes only its status line, through a .new file it renames.
3. Wiring: run.py builds and installs /bin/FrostlineBluetooth as a demand job of that one service; launch.py asks for it with the
   other system demand jobs (off with nosysd); the export ships its source.
4. Credit: NOTICE names the file it is ported from; strings an app sees carry no other project's name.
On a lab only: an app's central manager scans and reads a peripheral `frostline device bluetooth set` made."""
import re
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[4]
SHIM = REPO / 'runtime' / 'linux-bluetooth' / 'bluetooth_sim.m'
RUN = REPO / 'runtime' / 'app-runner' / 'run.py'
LAUNCH = REPO / 'canon' / 'stack' / 'runner' / 'launch.py'
SERVICE = 'com.apple.server.bluetooth.le.att.xpc'


def body(source, name):
    """The body of the C function name (from its definition's opening brace to the matching close)."""
    start = re.search(r'\n[^\n;]*\b' + re.escape(name) + r'\([^;{]*\)\s*\{', source)
    assert start, name
    depth, i = 0, start.end() - 1
    while True:
        depth += {'{': 1, '}': -1}.get(source[i], 0)
        i += 1
        if depth == 0:
            return source[start.end():i]


class Gate(unittest.TestCase):
    src = SHIM.read_text()

    def test_apple_apps_read_unsupported_and_are_not_counted(self):
        self.assertIn('c.apple = [c.name hasPrefix:@"com.apple."] || [c.name isEqualToString:@"?"];', self.src)
        self.assertIn('return c.apple ? StateUnsupported : state;', body(self.src, 'stateFor'))
        # a state is sent at check-in through stateFor, and on a change to apps that are not Apple's only
        sends = re.findall(r'send\(c, M->stateUpdated, @\{ @"kCBMsgArgState": @\((.*?)\)[ ,]', self.src)
        self.assertEqual(sends, ['stateFor(c)', 'ns'])
        self.assertIn('if (c.ready && !c.apple)\n\t\t\tsend(c, M->stateUpdated, @{ @"kCBMsgArgState": @(ns) });',
                      body(self.src, 'setState'))
        status = body(self.src, 'writeStatus')
        self.assertIn('c.ready && !c.apple', status)
        self.assertIn('c.scanning && !c.apple', status)
        # the environment is not read: no switch turns the radio on
        self.assertNotIn('getenv(', self.src)

    def test_the_radio_starts_as_the_simulator_has_it(self):
        self.assertRegex(self.src, r'static int state = StateUnsupported;')
        self.assertIn('setState(StateUnsupported);\n\t\tsetPeripherals(@[]);', body(self.src, 'applyRadio'))

    def test_only_known_runtimes_are_served(self):
        main = body(self.src, 'main')
        self.assertIn('v.majorVersion == 26', main)
        self.assertIn('v.majorVersion == 27', main)
        refuse = main.index('no message table, not serving')
        self.assertLess(refuse, main.index('flbt_create_mach_service(SERVICE'))


    def test_a_request_wakes_the_job_and_the_timer_rests(self):
        """Without an app's manager only requests change anything: the folder wakes the job, and the timer looks every 2 s, not every 250 ms (the core waits 3 s)"""
        pace, main = body(self.src, 'pace'), body(self.src, 'main')
        self.assertIn('!folder || countClients(^BOOL(Client *c) { return c.ready && !c.apple; }) > 0', pace)   # no watch: as often as before
        self.assertIn('often ? 250 * NSEC_PER_MSEC : 2 * NSEC_PER_SEC', pace)
        self.assertRegex(main, r'open\("/frames", O_RDONLY \| O_DIRECTORY \| O_NOFOLLOW \| O_CLOEXEC\)')
        self.assertRegex(main, r'dispatch_source_create\(DISPATCH_SOURCE_TYPE_VNODE, \(uintptr_t\)frames, DISPATCH_VNODE_WRITE, q\)')
        self.assertEqual(main.count('_set_event_handler(timer, look)'), 1)
        self.assertEqual(len(re.findall(r'\bpace\(\);', self.src)), 3)   # at the start, at each look, and once an app has said who it is
        self.assertEqual(self.src.count('dispatch_source_set_timer(timer,'), 1)

    def test_a_burst_in_the_folder_is_one_look(self):
        """A device in use makes some forty changes a second in the folder: the watch rests from the first one until the look that sees them all"""
        main = re.sub(r'//[^\n]*', '', body(self.src, 'main'))
        handler = main[main.index('dispatch_source_set_event_handler(folder,'):]
        order = [handler.index(w) for w in ('dispatch_suspend(folder)', 'dispatch_after(dispatch_time(DISPATCH_TIME_NOW, BURST), q,', 'look();', 'dispatch_resume(folder);')]
        self.assertEqual(order, sorted(order))
        self.assertEqual(re.findall(r'#define BURST \(\(int64_t\)\((\d+) \* NSEC_PER_MSEC\)\)', self.src), ['100'])   # the core waits 3 s for the answer


class Reach(unittest.TestCase):
    src = SHIM.read_text()
    code = re.sub(r'//[^\n]*', '', src)

    def test_no_socket_and_only_its_files(self):
        for call in ('socket', 'connect', 'bind', 'listen', 'fopen', 'system', 'posix_spawn', 'dlopen', 'execv', 'execve'):
            self.assertNotRegex(self.code, r'\b' + call + r'\(', call)
        for name in ('dataWithContentsOf', 'contentsOfFile', 'NSTask', 'NSFileManager'):
            self.assertNotIn(name, self.code, name)
        opens = re.findall(r'\bopen\(([^,]*),\s*([^,)]*)', self.src)
        self.assertEqual(sorted(path for path, _ in opens), ['"/frames"', 'STATUS_PATH ".new"', 'f->path'])   # the folder to be woken by it only
        for _, flags in opens:
            self.assertIn('O_NOFOLLOW', flags)
        for name in ('RADIO_PATH', 'NOTIFY_PATH', 'STATUS_PATH'):
            self.assertRegex(self.src, r'#define ' + name + r' "/frames/bluetooth-[a-z]+"')
        self.assertEqual(re.findall(r'\.path = ([A-Z_]+)', self.src), ['RADIO_PATH', 'NOTIFY_PATH'])

    def test_a_request_is_a_bounded_regular_file(self):
        read = body(self.src, 'readRequest')
        self.assertLess(read.index('lstat(f->path, &st) != 0 || !S_ISREG(st.st_mode)'), read.index('open(f->path'))
        self.assertLess(read.index('open(f->path'), read.index('fstat(fd, &ost) != 0 || !S_ISREG(ost.st_mode)'))
        self.assertIn('got > REQUEST_MAX', read)
        self.assertIn('nl2 - nl1 - 1 > COMMAND_MAX', read)
        self.assertIn('#define REQUEST_MAX (64 * 1024)', self.src)

    def test_status_is_written_whole(self):
        status = body(self.src, 'writeStatus')
        self.assertLess(status.index('open(STATUS_PATH ".new"'), status.index('rename(STATUS_PATH ".new", STATUS_PATH)'))

    def test_counts_are_bounded(self):
        for limit in ('#define PERIPHERALS_MAX 16', '#define ATTRIBUTES_MAX 512', 'clients.count >= 64'):
            self.assertIn(limit, self.src)


class Wiring(unittest.TestCase):
    def test_run_builds_one_demand_job_of_the_service(self):
        run = RUN.read_text()
        block = run[run.index('if args.bluetooth_service:'):run.index("record['bluetooth_service']")]
        self.assertIn("SRC / 'linux-bluetooth/bluetooth_sim.m'", block)
        self.assertIn("install_provider('bluetooth_sim', bt_exe, bt_dest)", block)
        self.assertIn("'/%s|=" + SERVICE + "|frostlinebluetooth' % bt_dest", block)
        self.assertIn("['frostlinebluetooth']", block)
        self.assertEqual(run.count(SERVICE + '|'), 1)

    def test_launch_asks_for_it_with_the_system_demand_jobs(self):
        launch = LAUNCH.read_text()
        at = launch.index("flags += ['--bluetooth-service']")
        guard = launch.rindex("'--runtime-base-layer' in flags", 0, at)
        self.assertIn("'nosysd' not in tokens", launch[guard:at])
        self.assertIn('system_demand_jobs(tokens, runtime)', launch[guard:at])

    def test_the_export_ships_the_source(self):
        lines = (REPO / 'canon' / 'ci' / 'export' / 'WHITELIST').read_text().splitlines()
        self.assertIn('runtime/linux-bluetooth/', lines)


class Credit(unittest.TestCase):
    def test_notice_names_the_source(self):
        notice = (REPO / 'NOTICE').read_text()
        self.assertIn("x86sim's host/bluetoothsim/bluetoothsim.m", ' '.join(notice.split()))
        self.assertIn('runtime/linux-bluetooth/bluetooth_sim.m', notice)

    def test_no_other_name_in_what_apps_see(self):
        src = SHIM.read_text()
        for literal in re.findall(r'@?"((?:[^"\\\n]|\\.)*)"', re.sub(r'//[^\n]*', '', src)):
            self.assertNotRegex(literal.lower(), r'x86|simbox', literal)


if __name__ == '__main__':
    unittest.main()
