"""The app's HTTP calls and the fakes in their server's place (runtime/linux-ui-observer/net_calls.m): how the runner builds the piece and
hands its two files on.

1. Reach: the piece opens two files of the device's folder, neither through a link, writes one (how often each fake was met), opens no
   socket and logs no address.
2. Nobody asked: the constructor returns before it replaces a method, and so it does after `net clear`.
3. Wiring: run.py builds it into the observer; text_input.m sends it the net- commands off the main thread.
4. A relaunch carries the two files over; fakes from before the start come out of the launch's private payload.
5. Credit: NOTICE names the file whose failure kinds it follows.
On a machine with Frostline: runtime/net-try, an app that asks in 18 ways, against its own server."""

import ast
import contextlib
import json
import re
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[4]
PIECE = REPO / 'runtime' / 'linux-ui-observer' / 'net_calls.m'
TEXT_INPUT = REPO / 'runtime' / 'app-runner' / 'text_input.m'
RUN = REPO / 'runtime' / 'app-runner' / 'run.py'


def body(source, name):
    """The body of the C function name."""
    start = re.search(r'\n[^\n;]*\b' + re.escape(name) + r'\([^;{]*\)\s*\{', source)
    assert start, name
    depth, i = 0, start.end() - 1
    while True:
        depth += {'{': 1, '}': -1}.get(source[i], 0)
        i += 1
        if depth == 0:
            return source[start.end():i]


class Reach(unittest.TestCase):
    src = PIECE.read_text()

    def test_two_files_and_no_socket(self):
        for call in (r'socket\(', r'connect\(', r'bind\(', r'listen\(', r'fopen\(', 'writeToFile', 'writeToURL', 'NSLog', r'f?printf\(', 'os_log'):
            self.assertNotRegex(self.src, r'\b' + call, call)
        opens = re.findall(r'\bopen\(([^;]*)\);', self.src)
        self.assertEqual(len(opens), 2, opens)
        self.assertTrue(all('O_NOFOLLOW' in o for o in opens), opens)
        self.assertEqual(sorted(re.findall(r'"/frames/[^"]*"', self.src)), ['"/frames/frostline-net.hits"', '"/frames/frostline-net.json"'])
        self.assertEqual(len(re.findall(r'\bp?write\(', self.src)), 1)

    def test_nobody_asked(self):
        begin = body(self.src, 'fl_net_begin')
        self.assertLess(begin.index('access(NET_FILE, F_OK)'), begin.index('install()'))
        self.assertLess(begin.index('@"off"'), begin.index('install()'))


class TheAppsWord(unittest.TestCase):
    """What a request of the app is, is the app's to say. Tried on a phone (runtime/net-try); here the places where it was once wrong."""
    src = PIECE.read_text()

    def test_a_redirect_begins_when_the_app_let_it(self):
        redirected = body(self.src, 'our_redirected')
        asked = redirected.index('redirected(t, s, c, r, next, ^(NSURLRequest *real) {')
        for step in ('meet(', 'begun(', 'add('):   # not before the app's own delegate has answered, and with the request it made
            self.assertGreater(redirected.index(step), asked, step)
        self.assertIn('meet(real)', redirected)
        self.assertIn('add(m, real, k->n)', redirected)
        self.assertLess(redirected.index('if (!real || k->told)'), redirected.index('meet(real)'))   # refused: no call, and no fake was met
        self.assertIn('rule->delay > 0', redirected)   # a wait alone holds here too

    def test_a_wait_ends_with_the_apps_own_limit(self):
        limit = body(self.src, 'limit_of')
        self.assertIn('timeoutIntervalForRequest', limit)
        self.assertIn('timeoutIntervalForResource', limit)

    def test_a_fake_that_leads_to_itself_ends(self):
        hop = body(self.src, 'sync_hop')
        self.assertLess(hop.index('hop >= HOPS'), hop.index('sync_hop(cls, s, next, response, error, hop + 1)'))

    def test_the_newest_fake_wins(self):
        self.assertIn('in [o[@"fakes"] reverseObjectEnumerator])', body(self.src, 'load'))
        self.assertIn('break;', body(self.src, 'meet'))   # the first that fits is the one that is met, and the only one counted

    def test_a_pattern_that_is_not_taken_is_named(self):
        self.assertIn('[refused addObject:x[@"n"]]', body(self.src, 'load'))
        self.assertIn('result[@"refused"] = refused', body(self.src, 'fl_net_command'))

    def test_only_the_beginning_of_a_body_is_kept(self):
        self.assertNotIn('subdataWithRange', self.src)   # it keeps the whole body behind the part
        self.assertNotIn('dataWithContentsOfURL', self.src)   # an upload's file can be larger than the app's memory
        self.assertIn('getBytes:head.mutableBytes length:BODY', body(self.src, 'beginning'))


class Wiring(unittest.TestCase):
    def test_built_and_asked_off_the_main_thread(self):
        self.assertIn("observer_o2('net-calls-compile', 'net_calls.m')", RUN.read_text())
        source = TEXT_INPUT.read_text()
        self.assertIn('hasPrefix:@"net-"', body(source, 'text_channel'))
        self.assertIn('fl_net_command(', body(source, 'run_net_command'))

    def test_credit(self):
        self.assertIn('host/simnet/simnet.m', (REPO / 'NOTICE').read_text())
        self.assertIn('host/simnet/simnet.m', PIECE.read_text()[:3000])


class Files(unittest.TestCase):
    """run.py's own functions, with plain files in place of its guarded ones (tests of those: test_guest_files)"""

    def setUp(self):
        names = {'net_carry', 'net_waiting', 'parse_launch_secrets'}
        tree = ast.parse(RUN.read_text())
        keep = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name in names or isinstance(n, ast.Assign) and 'NET_' in ast.unparse(n.targets[0])]
        self.ns = {'contextlib': contextlib, 'Path': Path, 'guest_root': Path,
                   'guest_read': lambda _root, path, limit: path.read_bytes()[:limit], 'guest_write': lambda _root, path, data: path.write_bytes(data)}
        exec(compile(ast.Module(keep, []), str(RUN), 'exec'), self.ns)   # noqa: S102 - the repository's own source
        self.dir = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def test_a_relaunch_carries_them(self):
        old, new = self.dir / 'frames.g1', self.dir / 'frames'
        old.mkdir()
        new.mkdir()
        self.ns['net_carry'](self.dir, old, new)
        self.assertEqual(list(new.iterdir()), [])   # nobody asked
        (old / 'frostline-net.json').write_bytes(b'{"fakes":[]}')
        (old / 'frostline-net.hits').write_bytes(b'\1\0\0\0')
        self.ns['net_carry'](self.dir, old, new)
        self.assertEqual({p.name: p.read_bytes() for p in new.iterdir()}, {'frostline-net.json': b'{"fakes":[]}', 'frostline-net.hits': b'\1\0\0\0'})

    def test_the_fakes_of_before_the_start(self):
        (self.dir / 'frames').mkdir()
        parse = self.ns['parse_launch_secrets']
        self.ns['net_waiting'](self.dir, parse({'env': {'A': 'v'}}))
        self.assertEqual(list((self.dir / 'frames').iterdir()), [])
        book = json.dumps({'fakes': [{'n': 1, 'status': 500}]})
        self.ns['net_waiting'](self.dir, parse({'net_fakes': book}))
        self.assertEqual((self.dir / 'frames' / 'frostline-net.json').read_text(), book)

    def test_the_runner_calls_them(self):
        source = RUN.read_text()
        seed = source.index("seeded = seed_frames(Path(prefix) / 'frames')")
        self.assertLess(seed, source.index('        net_waiting(prefix, launch_secrets)\n'))   # behind the seed, else each relaunch would bring them back
        self.assertIn("net_carry(groot, Path(prefix) / ('frames.g%d' % generation), frames_dir)", source)


if __name__ == '__main__':
    unittest.main()
